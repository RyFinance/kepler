"""Read-only triage of every review-flagged survey row (independent agent copy).

Uses the repo's own vetting.screen (discovery-sector triage) plus fixed-ephemeris
recurrence on the TIC's other cached sectors. Saves agent-ms/review_triage.json.
"""

import json
import sqlite3
import time
from pathlib import Path

from kepler import lab, recurrence, vetting
from kepler import store as s

HERE = Path(__file__).resolve().parent
DB = Path.home() / "Library/Application Support/Kepler/index.sqlite3"


def cached(tic):
    out = []
    for rec in s.listing("dataset"):
        key = rec["key"]
        if key.startswith(f"tic-{tic}-s") and key[len(f"tic-{tic}-s") :].isdigit():
            out.append(int(key[len(f"tic-{tic}-s") :]))
    return sorted(out)


def main():
    with sqlite3.connect(DB) as db:
        rows = db.execute(
            """SELECT sector,tic,result,target FROM auto_queue
               WHERE state='done' AND json_extract(result,'$.review')=1
               ORDER BY sector,tic"""
        ).fetchall()
    sectors = {tic: cached(tic) for _, tic, _, _ in rows}
    out = []
    t0 = time.time()
    for n, (sector, tic, res, target) in enumerate(rows):
        r = json.loads(res)
        fit = lab.load(r["transit"])["result"]
        tgt = json.loads(target or "{}")
        item = dict(
            tic=tic,
            sector=sector,
            score=r.get("score"),
            period=r.get("period"),
            depth=r.get("depth"),
            dips=r.get("dips"),
            stellar_period=r.get("stellar_period"),
            reasons=r.get("reasons"),
            matches=r.get("matches"),
            fit={
                k: fit.get(k)
                for k in (
                    "period_d",
                    "duration_h",
                    "epoch_bjd_tdb",
                    "depth",
                    "score",
                    "secondary_z",
                    "flags",
                )
            },
            cached=sectors[tic],
            known=tgt.get("known"),
            pc=tgt.get("pc"),
            screen=None,
            screen_error=None,
            cross=[],
        )
        try:
            item["screen"] = vetting.screen(tic, sector, fit, r.get("stellar_period"))
        except Exception as exc:
            item["screen_error"] = str(exc)[:160]
        for other in sectors[tic]:
            if other == sector:
                continue
            try:
                t, y, _, _ = vetting.curve(tic, other)
                c = recurrence.check(t, y, fit)
                ev = [e for e in c["events"] if e.get("depth") is not None]
                item["cross"].append(
                    dict(
                        sector=other,
                        state=c["state"],
                        depth=c["depth"],
                        covered=c["covered"],
                        expected=c["expected"],
                        higher=c["higher"],
                        controls=c["controls"],
                        npos=sum(1 for e in ev if e["depth"] >= 0.4 * fit["depth"]),
                        events=[round(float(e["depth"] * 1e6)) for e in ev],
                    )
                )
            except Exception as exc:
                item["cross"].append(dict(sector=other, error=str(exc)[:120]))
        out.append(item)
        if (n + 1) % 8 == 0:
            print(f"  {n + 1}/{len(rows)} elapsed={time.time() - t0:.0f}s", flush=True)
    (HERE / "review_triage.json").write_text(
        json.dumps(
            dict(
                count=len(rows),
                at=time.strftime("%Y-%m-%d %H:%M:%S"),
                rows=out,
            ),
            indent=1,
            default=str,
        )
    )
    print(f"DONE {len(rows)} rows -> {HERE / 'review_triage.json'}", flush=True)
    for x in out:
        sc = x["screen"] or {}
        flags = sc.get("warnings", [])
        cross = [c for c in x["cross"] if c.get("state") == "Repeat to inspect"]
        print(
            f"TIC {x['tic']:>10} S{x['sector']:<3} P={x['period']:.4f} dep={x['depth'] * 100:.3f}% score={x['score']:.1f} dips={x['dips']} "
            f"sp={x['stellar_period'] and round(x['stellar_period'], 3)} screen={flags} cross_repeat={[(c['sector'], c.get('depth') and round(c['depth'] * 1e6)) for c in cross]}",
            flush=True,
        )


if __name__ == "__main__":
    main()
