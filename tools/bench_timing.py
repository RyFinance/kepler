"""Compare projected timing against a frozen replay of the identical pairs."""

import json
from pathlib import Path
from time import process_time

import numpy as np
from bench_second_sector import replay

from kepler import store, timing


def main():
    src = {
        r["tic"]: r
        for v in json.loads(Path("exports/noise-pilot.json").read_text()).values()
        for r in v["rows"]
    }
    frozen = json.loads(Path("exports/second-sector.json").read_text())
    rows = []
    cpu = []

    def timed(*args):
        start = process_time()
        correction = timing.refine(*args)
        cpu.append(process_time() - start)
        return correction

    for group in frozen.values():
        for old in group:
            row = src[old["tic"]]
            pair = old["sector"], old["sha256"]
            if replay(row, pair) != old:
                raise ValueError("Previous result changed")
            new = replay(row, pair, refine=timed)
            rows.append(dict(before=old, after=new))
        print(len(rows), flush=True)
    for key in ("before", "after"):
        good = [r[key] for r in rows if r[key]["recovered"]]
        print(
            key,
            len(good),
            sum(r["predicted"] for r in good),
            np.percentile([r["drift_durations"] for r in good], [50, 90, 100]),
            sum(r[key]["predicted_original"] for r in rows),
        )
    print("CPU", sum(cpu))
    Path("exports/timing-pilot.json").write_text(store.dumps(rows))


if __name__ == "__main__":
    main()
