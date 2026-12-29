"""Replay frozen noise-pilot observations. Only the early segment chooses a band."""

import json
from pathlib import Path

from kepler import autonomy, calibration, research, store


def main():
    frozen = json.loads(Path("exports/noise-pilot.json").read_text())
    result = {}
    for family, group in frozen.items():
        rows = []
        for i, old in enumerate(group["rows"]):
            raw = (
                autonomy.reader()
                .execute("SELECT data FROM rd_star WHERE tic=?", (old["tic"],))
                .fetchone()[0]
            )
            rotation = json.loads(raw)["rotation"]
            arms = ["ranked97", "multiscale"][:: 1 if i % 2 else -1]
            row = calibration.run_trial(
                (old["tic"], old["sector"], rotation, old["run"]),
                arms,
                depths=[v / 1e6 for v in research.GROUPS[family][2]],
                diagnostics=True,
            )
            if old["sha256"] != row["sha256"] or row["injected"] != old["injected"]:
                raise ValueError("Input changed")
            if any(
                row["scores"]["ranked97"][k] != v
                for k, v in old["scores"]["ranked97"].items()
                if k != "cpu"
            ):
                raise ValueError("Reference changed")
            rows.append(row)
            if len(rows) % 16 == 0:
                print(family, len(rows), flush=True)
        summary = {}
        for arm in arms:
            summary[arm] = research.metrics(rows, arm)
            summary[arm]["coverage"] = sum(
                any(
                    abs(p / r["injected"]["period"] - 1) < 0.005
                    for p in r["scores"][arm]["alternatives"]
                )
                for r in rows
            )
        summary["paired"] = calibration.paired(rows, "multiscale", "ranked97")
        print(summary, flush=True)
        result[family] = dict(summary=summary, rows=rows)
        Path("exports/multiscale-pilot.json").write_text(store.dumps(result))


if __name__ == "__main__":
    main()
