"""Exploratory replay of completed study observations. Never enroll live subjects."""

import json
from pathlib import Path

from kepler import autonomy as a
from kepler import calibration as c
from kepler import research as r
from kepler import store as s


def main():
    with a.db() as db:
        candidates = db.execute("""SELECT data FROM rd_star WHERE family='slow' AND num=1 AND EXISTS
          (SELECT 1 FROM rd_round WHERE family='slow' AND num=1 AND decision IS NOT NULL)
          ORDER BY (tic*7919)%1000003,tic""").fetchall()
    sample = []
    for (raw,) in candidates:
        row = json.loads(raw)
        if "sha256" in row and (s.ROOT / row["sha256"]).is_file():
            sample.append(row)
        if len(sample) == 128:
            break
    assert len(sample) == 128
    rows = []
    for old in sample:
        row = c.run_trial(
            (old["tic"], old["sector"], old["rotation"], old["run"]),
            [241, "masked145"],
            depths=[0.00025, 0.0005, 0.001],
            diagnostics=True,
        )
        if row["sha256"] != old["sha256"] or row["injected"] != old["injected"]:
            raise ValueError("Input changed")
        rows.append(row)
    result = {w: r.metrics(rows, w) for w in ("241", "masked145")}
    result["paired"] = c.paired(rows, "masked145")
    print(result)
    Path("exports/kepler02-masked.json").write_text(
        s.dumps(dict(summary=result, rows=rows))
    )


if __name__ == "__main__":
    main()
