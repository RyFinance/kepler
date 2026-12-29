"""Diagnostic only. Supply injected times directly to the late recurrence test."""

import json
from collections import Counter
from pathlib import Path

import numpy as np

from kepler import recurrence, store, vetting


def check(row):
    t, y, _, rec = vetting.curve(row["tic"], row["sector"])
    if row["sha256"] != rec["sha256"]:
        raise ValueError("Changed input")
    truth = row["injected"]
    p, d, mid = truth["period"], truth["duration"], truth["epoch"]
    late = t >= t[0] + 0.55 * (t[-1] - t[0]) + 0.25
    t, y = t[late], y[late]
    phase = abs((t - mid + p / 2) % p - p / 2)
    injected = y * (1 - truth["depth"] * np.clip((d / 2 - phase) / (0.15 * d), 0, 1))
    fit = dict(period_d=p, duration_h=24 * d, epoch_bjd_tdb=mid, depth=truth["depth"])

    def repeat(data):
        return recurrence.check(t, data, fit)["state"] == "Repeat to inspect"

    return dict(
        tic=row["tic"],
        sector=row["sector"],
        sha256=row["sha256"],
        depth_ppm=round(truth["depth"] * 1e6),
        known=repeat(injected),
        original=repeat(y),
        recovered=row["scores"]["ranked97"]["recovered"],
    )


def main():
    result = {}
    for family, v in json.loads(Path("exports/noise-pilot.json").read_text()).items():
        ranks = {
            r["tic"]: r["first_matching_rank"]
            for r in json.loads(Path(f"exports/shortlist-{family}.json").read_text())
        }
        rows = [dict(check(r), listed=ranks[r["tic"]] is not None) for r in v["rows"]]
        print(
            family,
            Counter((r["listed"], r["known"], r["recovered"]) for r in rows),
            sum(r["original"] for r in rows),
        )
        result[family] = rows
    Path("exports/known-times.json").write_text(store.dumps(result))


if __name__ == "__main__":
    main()
