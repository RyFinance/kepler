"""Independent paired audit of survey detrending. No writes to survey tables."""

import json
import os
from pathlib import Path

from kepler import autonomy as a
from kepler import calibration as c
from kepler import instances

ROOT = Path("exports/filter-study")
N = 96


def cohort(db):
    used = {t for (t,) in db.execute("SELECT tic FROM calibration_trials")}
    rows = [r for r in c.target_rows(db) if r[0] not in used]
    rows.sort(key=lambda r: (r[0] * 1979 % 10000019, r[0]))
    if len(rows) < N:
        raise ValueError("Insufficient unused stars")
    return dict(
        rows=rows[:N],
        created=c.s.now(),
        windows=[241, 97],
        version=c.VERSION,
        primary="paired exact recovery",
        secondary="review, inverted, wrong timing",
        alpha=0.05,
    )


def run(biweight=False):
    os.nice(8)
    ROOT.mkdir(exist_ok=True, parents=True)
    path = ROOT / "cohort.json"
    if not path.exists():
        plan = cohort(a.reader())
        with path.open("x") as f:
            json.dump(plan, f, indent=2)
    plan = json.loads(path.read_text())
    if plan["version"] != c.VERSION:
        raise ValueError("Trial design has changed")
    print(plan["created"], len(plan["rows"]), flush=True)
    folder = ROOT / "biweight" if biweight else ROOT
    folder.mkdir(exist_ok=True)
    for i, row in enumerate(plan["rows"]):
        dest = folder / f"{row[0]}.json"
        if dest.exists():
            continue
        if not a.get("enabled") or a.pace()[1] or a.storage_limit():
            break
        with instances.lock(f"claims/tic-{row[0]}") as owned:
            if not owned:
                continue
            try:
                data = c.run_trial(row, ["biweight97"] if biweight else plan["windows"])
            except (OSError, ValueError) as exc:
                data = dict(tic=row[0], error=str(exc))
            tmp = dest.with_suffix(".tmp")
            tmp.write_text(c.s.dumps(data))
            tmp.replace(dest)
        if i % 10 == 0:
            print(i, flush=True)


def summary():
    plan = json.loads((ROOT / "cohort.json").read_text())
    joined = []
    failures = []
    for tic, n, rotation, run_id in plan["rows"]:
        paths = [d / f"{tic}.json" for d in (ROOT, ROOT / "biweight")]
        if not all(p.exists() for p in paths):
            raise ValueError(f"Missing paired result for {tic}")
        old, new = [json.loads(p.read_text()) for p in paths]
        if "error" in old or "error" in new:
            failures.append([tic, old.get("error"), new.get("error")])
            continue
        if any(
            old[key] != new[key]
            for key in ("tic", "sector", "run", "sha256", "injected")
        ) or (tic, n, run_id) != (old["tic"], old["sector"], old["run"]):
            raise ValueError("Unmatched observation or injection")
        old["scores"].update(new["scores"])
        joined.append(old)
    if len({x["tic"] for x in joined}) != len(joined):
        raise ValueError("Repeated star")
    history = [
        json.loads(raw)
        for (raw,) in a.reader().execute("""
        SELECT t.result FROM calibration_trials t JOIN calibration_rounds r ON r.id=t.cycle
        WHERE r.id<=49 AND r.version=1 AND r.incumbent=241 AND r.challenger=97
        AND r.stage IN ('kept','promoted') AND t.phase='validation' AND json_extract(r.decision,'$.n')=64""")
    ]
    if {r["tic"] for r in history}.intersection(r["tic"] for r in joined):
        raise ValueError("Overlap with historical validation")

    def scores(rows, windows):
        return dict(
            n=len(rows),
            totals={str(w): c.totals(rows, w) for w in windows},
            paired={str(w): c.paired(rows, w) for w in windows[1:]},
        )

    windows = [241, 97, "biweight97"]
    result = dict(
        history=scores(history, windows[:2]),
        fresh=scores(joined, windows),
        by_depth={
            str(ppm): scores(
                [r for r in joined if round(r["injected"]["depth"] * 1e6) == ppm],
                windows,
            )
            for ppm in (1500, 3000, 6000)
        },
        failures=failures,
    )
    (ROOT / "results.json").write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--biweight", action="store_true")
    parser.add_argument("--summary", action="store_true")
    args = parser.parse_args()
    if args.summary:
        summary()
    else:
        run(args.biweight)
