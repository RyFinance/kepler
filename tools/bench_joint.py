"""Counterbalanced paired three-sector replay from closed research cohorts."""

import json
import os
import sys
from pathlib import Path

from kepler import autonomy as a
from kepler import store
from kepler.joint_trial import replay, summarize

ROOT = Path("exports")
PLAN = ROOT / "joint-plan.json"


def sample(size=16, exclude=()):
    db = a.reader()
    rows = []
    for family in ("rapid", "slow"):
        group = []
        records = db.execute(
            """SELECT r.tic,group_concat(q.sector) FROM rd_star r
        JOIN rd_round USING(family,num) JOIN auto_queue q ON q.tic=r.tic
        WHERE family=? AND decision IS NOT NULL AND q.state='done'
        AND json_extract(q.result,'$.recycled') IS NULL AND json_array_length(q.target,'$.known')=0
        GROUP BY r.tic HAVING count(*)>=3 ORDER BY (r.tic*13007)%1000003,r.tic""",
            (family,),
        ).fetchall()
        for tic, nums in records:
            if tic in exclude:
                continue
            sectors = sorted(map(int, nums.split(",")))
            triple = next(
                (
                    sectors[i - 2 : i + 1]
                    for i in range(len(sectors) - 1, 1, -1)
                    if sectors[i] - sectors[i - 2] == 2
                ),
                None,
            )
            if not triple:
                continue
            records = [
                store.cached_dataset(f"tic-{tic}-s{n}", connection=db) for n in triple
            ]
            if not all(records):
                continue
            records = [record["files"][0] for record in records]
            if not all(store.present(r["sha256"]) for r in records):
                continue
            group.append(
                dict(
                    tic=tic,
                    family=family,
                    sectors=triple,
                    hashes=[r["sha256"] for r in records],
                )
            )
            if len(group) == size:
                break
        if len(group) != size:
            raise ValueError("Incomplete cohort")
        rows.append(group)
    return [row for pair in zip(*rows) for row in pair]


def main():
    os.nice(12)

    if not PLAN.exists():
        PLAN.write_text(store.dumps(sample()))
    stress = "--stress" in sys.argv
    manifest = ROOT / "joint-stress-plan.json" if stress else PLAN
    if stress and not manifest.exists():
        old = {r["tic"] for r in json.loads(PLAN.read_text())}
        manifest.write_text(store.dumps(sample(24, exclude=old)))
    plan = json.loads(manifest.read_text())
    path = ROOT / ("joint-stress.json" if stress else "joint-pilot.json")
    rows = json.loads(path.read_text()) if path.exists() else []
    for i, row in enumerate(plan):
        if i < len(rows):
            assert all(rows[i][k] == v for k, v in row.items())
            continue
        if a.pace()[1] or not a.get("enabled") or a.storage_limit():
            print("Resource pause", flush=True)
            return
        try:
            rows.append(replay(row, i, stress=stress))
        except (ValueError, OSError) as exc:
            rows.append(dict(**row, error=str(exc)))
        path.write_text(store.dumps(rows))
        if len(rows) % 4 == 0:
            print(len(rows), flush=True)
    summary = summarize(rows, stress)
    path.with_name(path.stem + "-summary.json").write_text(store.dumps(summary))
    print(summary["all"])


if __name__ == "__main__":
    main()
