"""Fixed injection, independent sector, no timing refinement or outcome selection."""

import json
from collections import Counter
from pathlib import Path

import numpy as np

from kepler import autonomy, recurrence, store, vetting


def companion(row):
    tic = row["tic"]
    for (n,) in autonomy.reader().execute(
        """SELECT sector FROM auto_queue
        WHERE tic=? AND sector!=? AND state='done' AND json_extract(result,'$.recycled') IS NULL
        ORDER BY abs(sector-?),sector""",
        (tic, row["sector"], row["sector"]),
    ):
        ds = store.cached_dataset(f"tic-{tic}-s{n}")
        if ds and (store.ROOT / ds["files"][0]["sha256"]).is_file():
            return n, ds["files"][0]["sha256"]


def replay(row, pair, *, refine=None):
    n, digest = pair
    fit = row["injected"]
    p, d, mid = fit["period"], fit["duration"], fit["epoch"]

    def load(sector, sha):
        t, y, meta, rec = vetting.curve(row["tic"], sector)
        if rec["sha256"] != sha:
            raise ValueError("Input changed")
        phase = abs((t - mid + p / 2) % p - p / 2)
        injected = y * (1 - fit["depth"] * np.clip((d / 2 - phase) / (0.15 * d), 0, 1))
        return t, y, injected, meta, rec

    t, _, signal, meta, rec = load(row["sector"], row["sha256"])
    pred = vetting.split_fit(
        row["tic"], row["sector"], 1.0, 10.0, t, signal, meta, rec, window="ranked97"
    )["fit"]
    if pred["period_d"] != row["scores"]["ranked97"]["period"]:
        raise ValueError("Reference changed")
    correction = refine(t, signal, pred) if refine else None
    if correction:
        pred = {**pred, **correction}
    other, raw, inj, _, _ = load(n, digest)
    if not (other[-1] < t[0] or other[0] > t[-1]):
        raise ValueError("Overlapping sectors")
    exact = dict(period_d=p, duration_h=d * 24, epoch_bjd_tdb=mid, depth=fit["depth"])

    def repeat(y, model):
        return recurrence.check(other, y, model)["state"] == "Repeat to inspect"

    drift = (
        abs(
            (pred["period_d"] - p) * np.rint((np.median(other) - mid) / p)
            + (pred["epoch_bjd_tdb"] - mid + p / 2) % p
            - p / 2
        )
        / d
    )
    return dict(
        **(dict(correction=correction) if refine else {}),
        tic=row["tic"],
        source=row["sector"],
        sector=n,
        sha256=digest,
        separation_days=float(abs(np.median(other) - np.median(t))),
        known=repeat(inj, exact),
        original=repeat(raw, exact),
        predicted=repeat(inj, pred),
        predicted_original=repeat(raw, pred),
        drift_durations=float(drift),
        recovered=row["scores"]["ranked97"]["recovered"],
    )


def main():
    frozen = json.loads(Path("exports/noise-pilot.json").read_text())
    pairs = {r["tic"]: companion(r) for v in frozen.values() for r in v["rows"]}
    result = {}
    for f, v in frozen.items():
        rows = [replay(r, pairs[r["tic"]]) for r in v["rows"] if pairs[r["tic"]]]
        print(
            f,
            len(rows),
            Counter((r["recovered"], r["known"], r["predicted"]) for r in rows),
            flush=True,
        )
        result[f] = rows
    Path("exports/second-sector.json").write_text(store.dumps(result))


if __name__ == "__main__":
    main()
