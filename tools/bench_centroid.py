"""Exploratory phase-offset and position injection tests. Local data only."""

from collections import Counter
from pathlib import Path

from kepler import autonomy as a
from kepler import centroid as c
from kepler import store as s


def main():
    rows = []
    for tic, n, key, signature, digest, fit in list(c.pending(a.reader())):
        t, xy = c.observations(tic, n, digest)
        p = fit["period_d"]
        mid = fit["epoch_bjd_tdb"] + 0.31 * p
        offset = dict(fit, epoch_bjd_tdb=mid)
        inside = abs((t - mid + p / 2) % p - p / 2) < fit["duration_h"] / 48
        trials = {}
        for depth in (0.0, 0.001, 0.003):
            simulated = xy.copy()
            simulated[inside, 0] += depth
            trials[str(depth)] = c.measure(t, simulated, offset)
        rows.append(
            dict(
                tic=tic,
                sector=n,
                case=key,
                signature=signature,
                sha256=digest,
                fit=fit,
                observed=c.measure(t, xy, fit),
                trials=trials,
            )
        )
    for k in ("observed", "0.0", "0.001", "0.003"):
        print(
            k,
            Counter(
                (r[k] if k == "observed" else r["trials"][k])["state"] for r in rows
            ),
        )
    Path("exports/centroid-pilot.json").write_text(s.dumps(rows))


if __name__ == "__main__":
    main()
