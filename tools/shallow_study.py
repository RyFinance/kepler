"""Frozen shallow-injection pilot on slower variables, independent of live calibration."""

import json
import os
from pathlib import Path

from kepler import autonomy as a
from kepler import calibration as c
from kepler import deep_review, instances, vetting
from kepler import store as s

ROOT = Path("exports/shallow-study")
WINDOWS = (241, 97, "biweight97")
DEPTHS = (250, 500, 1000)


def freeze():
    ROOT.mkdir(parents=True, exist_ok=True)
    path = ROOT / "plan.json"
    if not path.exists():
        excluded = {
            x[0]
            for x in json.loads(Path("exports/filter-study/cohort.json").read_text())[
                "rows"
            ]
        }
        with a.db() as db:
            rows = db.execute("""WITH t AS (SELECT tic,sector,json_extract(result,'$.stellar_period') AS rotation,
             json_extract(result,'$.transit') run,row_number() over(partition by tic order by sector desc) rn
             FROM auto_queue WHERE state='done' AND json_extract(result,'$.recycled') IS NULL
             AND json_array_length(target,'$.known')=0 AND json_extract(result,'$.stellar_period') BETWEEN 3.1 AND 10
             AND tic NOT IN (SELECT tic FROM calibration_trials))
             SELECT tic,sector,rotation,run FROM t WHERE rn=1 AND run IS NOT NULL ORDER BY (tic*32452843)%1000000007,tic LIMIT 256""").fetchall()
        rows = [row for row in rows if row[0] not in excluded][:96]
        if len(rows) != 96:
            raise ValueError("Insufficient stars")
        with path.open("x") as out:
            json.dump(
                dict(
                    rows=rows,
                    created=s.now(),
                    depths=DEPTHS,
                    windows=WINDOWS,
                    version=c.VERSION,
                ),
                out,
                indent=2,
            )
    return json.loads(path.read_text())


def measure(job):
    i, row = job
    tic, n, rotation, _ = row
    dest = ROOT / f"{tic}.json"
    if dest.exists() or not a.get("enabled") or a.pace()[1] or a.storage_limit():
        return
    with instances.lock(f"claims/tic-{tic}") as owned:
        if not owned:
            return
        try:
            result = c.run_trial(row, WINDOWS, depths=[DEPTHS[i % 3] / 1e6])
            args = vetting.curve(tic, n)
            if args[-1]["sha256"] != result["sha256"]:
                raise ValueError("Changed observation")
            for window in WINDOWS:
                original = vetting.split_fit(tic, n, 1.0, 10.0, *args, window=window)
                result["scores"][str(window)]["unmodified"] = (
                    deep_review.classify(original, [rotation], same_sector=True)
                    == "recheck"
                )
        except (OSError, ValueError) as exc:
            result = dict(tic=tic, error=str(exc))
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(s.dumps(result))
        tmp.replace(dest)


def audit():
    from concurrent.futures import ProcessPoolExecutor

    os.nice(8)
    plan = freeze()
    if (plan["version"], plan["windows"], plan["depths"]) != (
        c.VERSION,
        list(WINDOWS),
        list(DEPTHS),
    ):
        raise ValueError("Changed design")
    with ProcessPoolExecutor(2) as pool:
        list(pool.map(measure, enumerate(plan["rows"])))
    results = [json.loads((ROOT / f"{r[0]}.json").read_text()) for r in plan["rows"]]
    trials = [r for r in results if "scores" in r]

    def stats(sample):
        return {
            str(w): dict(
                **c.totals(sample, w),
                unmodified=sum(r["scores"][str(w)]["unmodified"] for r in sample),
                paired=c.paired(sample, w),
            )
            for w in WINDOWS
        }

    data = dict(
        total=len(trials),
        scores=stats(trials),
        failures=[r for r in results if "error" in r],
        depth={
            d: stats([r for r in trials if round(r["injected"]["depth"] * 1e6) == d])
            for d in DEPTHS
        },
    )
    (ROOT / "results.json").write_text(json.dumps(data, indent=2))
    print(data)


if __name__ == "__main__":
    audit()
