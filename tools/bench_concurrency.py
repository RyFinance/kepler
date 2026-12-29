"""Bounded live comparison. Caps expire even if this observer exits."""

import json
import time
from pathlib import Path
from statistics import median

from kepler import autonomy as a
from kepler import instances


def summarize(db, plan, samples):
    blocks = []
    for i, cap in enumerate(plan["caps"]):
        stop = plan["start"] + (i + 1) * plan["seconds"]
        start = stop - plan["seconds"] + 30
        if stop > time.time():
            break
        rows = db.execute(
            """SELECT state,data FROM scan_timings WHERE updated>=? AND updated<?""",
            (start, stop),
        ).fetchall()
        data = [json.loads(raw) for state, raw in rows if state == "done"]
        points = [r for r in samples if start <= r["at"] < stop]

        def med(values):
            return round(median(values), 2) if values else None

        blocks.append(
            dict(
                cap=cap,
                seconds=stop - start,
                done=len(data),
                other=len(rows) - len(data),
                running=med([r["running"] for r in points]),
                constrained=sum(r["disk_limit"] is not None for r in points),
                samples=len(points),
                **{
                    k: med([row[k] for row in data if k in row])
                    for k in ["total", "transfer", "body", "headers", "transit"]
                },
                streamed=sum("body" in r for r in data),
            )
        )
    return blocks


def main():
    db = a.reader()
    with instances.lock("scan-trial") as held:
        if (
            not held
            or not a.get("enabled")
            or a.get("scan_trial")
            or a.admission() is not None
        ):
            raise RuntimeError("Survey unavailable or constrained")
        plan = dict(start=int(time.time()) + 5, seconds=90, caps=[None, 12, 12, None])
        path = Path(f"exports/concurrency-{plan['start']}.json")
        samples = []
        a.put(scan_trial=plan)
        try:
            end = plan["start"] + plan["seconds"] * len(plan["caps"])
            while True:
                now = time.time()
                if not a.get("enabled") or a.get("scan_trial") != plan or a.pace()[1]:
                    break
                state = a.storage_status()
                samples.append(
                    dict(
                        at=now,
                        running=db.execute(
                            "SELECT count(*) FROM auto_queue WHERE state='running'"
                        ).fetchone()[0],
                        disk_limit=a.scan_limit(state, a.get("cleanup_stats", {})),
                        margin=state["disk_headroom_gib"],
                    )
                )
                blocks = summarize(db, plan, samples)
                path.write_text(
                    json.dumps(
                        dict(plan=plan, samples=samples, blocks=blocks), indent=2
                    )
                )
                if len(samples) % 6 == 1 or now >= end:
                    print(path, samples[-1], blocks[-1:] if blocks else [], flush=True)
                if now >= end:
                    break
                time.sleep(min(5, end - now))
        finally:
            if a.get("scan_trial") == plan:
                a.put(scan_trial=None)


if __name__ == "__main__":
    main()
