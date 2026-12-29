"""Audit early-period coverage on the frozen noise sample after fitting."""

import json
from collections import Counter
from pathlib import Path

import numpy as np

from kepler import autonomy, calibration, deep_review, store, vetting


def replay(row):
    tic, sector = row["tic"], row["sector"]
    t, y, meta, rec = vetting.curve(tic, sector)
    if rec["sha256"] != row["sha256"]:
        raise ValueError("Changed input")
    truth = row["injected"]
    p, d, mid = truth["period"], truth["duration"], truth["epoch"]
    phase = abs((t - mid + p / 2) % p - p / 2)
    y = y * (1 - truth["depth"] * np.clip((d / 2 - phase) / (0.15 * d), 0, 1))
    result = vetting.split_fit(
        tic, sector, 1.0, 10.0, t, y, meta, rec, window="ranked97"
    )
    raw = (
        autonomy.reader()
        .execute("SELECT data FROM rd_star WHERE tic=?", (tic,))
        .fetchone()[0]
    )
    old = json.loads(raw)
    if old["sha256"] != row["sha256"] or old["injected"] != truth:
        raise ValueError("Archived comparison mismatch")
    state = deep_review.classify(result, [old["rotation"]], same_sector=True)
    if state != row["scores"]["ranked97"]["state"]:
        raise ValueError("Classification changed")
    row["scores"]["241"] = old["scores"]["241"]
    fit = result["fit"]
    if row["scores"]["ranked97"]["period"] != fit["period_d"]:
        raise ValueError("Replay mismatch")
    ranks = [i for i, v in enumerate(fit["alternatives"], 1) if abs(v / p - 1) < 0.005]
    return dict(
        tic=tic,
        sector=sector,
        first_matching_rank=min(ranks, default=None),
        chosen=fit["rank"],
        failure=row["scores"]["ranked97"]["failure"],
        warnings=result.get("cautions", []),
        depth_ppm=round(truth["depth"] * 1e6),
        baseline=old["scores"]["241"],
    )


def main():
    data = json.loads(Path("exports/noise-pilot.json").read_text())
    for family, group in data.items():
        path = Path(f"exports/shortlist-{family}.json")
        rows = [replay(row) for row in group["rows"]]
        print(
            family,
            calibration.totals(group["rows"], 241),
            calibration.paired(group["rows"], "noise97"),
            Counter(r["first_matching_rank"] for r in rows),
            Counter(
                w for r in rows if r["failure"] == "caution" for w in r["warnings"]
            ),
            flush=True,
        )
        path.write_text(store.dumps(rows))


if __name__ == "__main__":
    main()
