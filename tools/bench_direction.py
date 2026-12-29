"""Test whether a single event drives the apparent sky direction in the pilot."""

import json
from pathlib import Path

import numpy as np

from kepler import centroid as c


def main():
    results = []
    for row in json.loads(Path("exports/centroid-pilot.json").read_text()):
        if row["observed"]["state"] != "inspect shift":
            continue
        tic, sector, fit = row["tic"], row["sector"], row["fit"]
        t, xy, matrix = c.observations(tic, sector, row["sha256"], include_matrix=True)
        if matrix is None:
            raise ValueError("Missing orientation")
        p, epoch = fit["period_d"], fit["epoch_bjd_tdb"]
        cycles = np.rint((t - epoch) / p)

        def angle(metrics):
            east, north = matrix @ metrics["xy_pixels"]
            return float(np.degrees(np.arctan2(east, north)) % 360)

        base = c.measure(t, xy, fit)
        if base != row["observed"]:
            raise ValueError("Pilot did not reproduce")
        trials = []
        for cycle in np.unique(cycles):
            keep = cycles != cycle
            sample = c.measure(t[keep], xy[keep], fit)
            if sample.get("events") == base["events"]:
                continue
            delta = (
                abs((angle(sample) - angle(base) + 180) % 360 - 180)
                if sample.get("shift_pixels", 0) > 0
                else None
            )
            trials.append(
                dict(cycle=int(cycle), state=sample["state"], change_deg=delta)
            )
        if len(trials) != base["events"]:
            raise ValueError("Event count changed")
        changes = [x["change_deg"] for x in trials if x["change_deg"] is not None]
        print(
            tic,
            sector,
            len(trials),
            len(changes),
            sum(x["state"] == "inspect shift" for x in trials),
            round(max(changes), 2) if changes else None,
            flush=True,
        )
        results.append(
            dict(
                tic=tic,
                sector=sector,
                sha256=row["sha256"],
                angle_deg=angle(base),
                trials=trials,
            )
        )
    Path("exports/centroid-direction.json").write_text(
        json.dumps(results, indent=2, allow_nan=False)
    )


if __name__ == "__main__":
    main()
