"""Small deterministic sensitivity audit. Inject into copies, never into the survey."""

import argparse
import json
import os
from unittest.mock import patch

from kepler import autonomy as a
from kepler import deep_review, vetting


def audit(sample):
    db = a.reader()
    rows = db.execute(
        """SELECT tic,sector,json_extract(result,'$.stellar_period')
        FROM auto_queue WHERE state='done' AND json_array_length(target,'$.known')=0
        GROUP BY tic HAVING count(*)=1 ORDER BY (tic*7919)%104729,tic LIMIT ?""",
        (sample,),
    ).fetchall()
    for i, (tic, n, rotation) in enumerate(rows):
        if a.pace()[1] or a.storage_limit():
            return
        t, y, meta, rec = vetting.curve(tic, n)
        p = 1.37 + 0.113 * (i % 7)
        mid = t[0] + 0.23 * p
        inside = abs((t - mid + p / 2) % p - p / 2) < 0.0325
        for depth in (0.0, 0.001, 0.003, 0.006):
            data = y * (1 - depth * inside)
            row = dict(tic=tic, sector=n, sha256=rec["sha256"], depth=depth, period=p)
            try:
                with patch.object(vetting, "curve", return_value=(t, data, meta, rec)):
                    result = vetting.split_search(tic, n, 1, 10)
                found = result["fit"]
                phase_error = abs((found["epoch_bjd_tdb"] - mid + p / 2) % p - p / 2)
                recovered = bool(
                    abs(found["period_d"] / p - 1) < 0.005 and phase_error < 0.0325
                )
                row.update(
                    recovered=recovered,
                    state=deep_review.classify(result, [rotation], same_sector=True),
                    cautions=result.get("cautions", []),
                )
            except ValueError as exc:
                row["error"] = str(exc)
            yield row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=int, default=12)
    args = parser.parse_args()
    if not 1 <= args.sample <= 100:
        parser.error("Choose 1 to 100 stars")
    os.nice(10)
    for r in audit(args.sample):
        print(json.dumps(r, allow_nan=False), flush=True)
