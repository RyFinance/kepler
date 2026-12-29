"""Paired exploratory replay, using only stars from closed rounds."""

import json
from pathlib import Path

from kepler import autonomy as a
from kepler import calibration as c
from kepler import research as r
from kepler import store as s


def main():
    results = {}
    for family in ("rapid", "slow"):
        with a.db() as db:
            records = db.execute(
                """SELECT data FROM rd_star JOIN rd_round USING(family,num)
                WHERE family=? AND decision IS NOT NULL
                ORDER BY num,(tic*7919)%1000003,tic""",
                (family,),
            ).fetchall()
        sample = []
        arms = [97, "ranked97", "noise97"]
        for (raw,) in records:
            old = json.loads(raw)
            if old.get("sha256") and (s.ROOT / old["sha256"]).is_file():
                sample.append(old)
            if len(sample) == 64:
                break
        if len(sample) != 64:
            raise ValueError(f"{family}: only {len(sample)} cached stars")
        rows = []
        for i, old in enumerate(sample):
            row = c.run_trial(
                tuple(old[k] for k in ("tic", "sector", "rotation", "run")),
                arms[i % 3 :] + arms[: i % 3],
                depths=[x / 1e6 for x in r.GROUPS[family][2]],
                diagnostics=True,
            )
            if row["sha256"] != old["sha256"] or row["injected"] != old["injected"]:
                raise ValueError("Input changed")
            rows.append(row)
            if len(rows) % 16 == 0:
                print(family, len(rows), flush=True)
        summary = {str(w): r.metrics(rows, str(w)) for w in arms}
        summary["vs97"] = c.paired(rows, "noise97", 97)
        summary["vsRanked"] = c.paired(rows, "noise97", "ranked97")
        print(summary, flush=True)
        results[family] = dict(summary=summary, rows=rows)
        Path("exports/noise-pilot.json").write_text(s.dumps(results))


if __name__ == "__main__":
    main()
