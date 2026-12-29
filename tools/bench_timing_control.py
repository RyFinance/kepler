"""Full source-sector local box fit with fixed duration as an equal-data control."""

import json
from pathlib import Path

import numpy as np
from astropy.timeseries import BoxLeastSquares
from bench_second_sector import replay

from kepler import store, vetting


def box(t, y, fit):
    p = fit["period_d"]
    d = fit["duration_h"] / 24
    x, f, e = vetting.prepare(t, y, window=97)
    half = 1.2 * d * p / np.ptp(t)
    grid = np.linspace(p - half, p + half, 121)
    fine = BoxLeastSquares(x, f, e).power(grid, [d], oversample=40, objective="snr")
    k = int(np.argmax(fine.power))
    period = float(grid[k])
    epoch = float(fine.transit_time[k])
    epoch += round((fit["epoch_bjd_tdb"] - epoch) / period) * period
    if any(
        abs(
            epoch
            - fit["epoch_bjd_tdb"]
            + round((edge - fit["epoch_bjd_tdb"]) / p) * (period - p)
        )
        > 0.6 * d
        for edge in [t[0], t[-1]]
    ):
        return None
    return dict(period_d=period, epoch_bjd_tdb=epoch)


def main():
    src = {
        r["tic"]: r
        for v in json.loads(Path("exports/noise-pilot.json").read_text()).values()
        for r in v["rows"]
    }
    pairs = json.loads(Path("exports/second-sector.json").read_text())
    rows = [
        replay(src[r["tic"]], (r["sector"], r["sha256"]), refine=box)
        for group in pairs.values()
        for r in group
    ]
    good = [r for r in rows if r["recovered"]]
    print(
        len(good),
        sum(r["predicted"] for r in good),
        np.percentile([r["drift_durations"] for r in good], [50, 90, 100]),
        sum(r["predicted_original"] for r in rows),
    )
    Path("exports/timing-control.json").write_text(store.dumps(rows))


if __name__ == "__main__":
    main()
