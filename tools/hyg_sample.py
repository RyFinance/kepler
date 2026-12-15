"""Recreate compact HYG v4 sample. Source attribution and CC BY-SA in NOTICE.md."""

import csv
import gzip
import hashlib
import io
import sys
from pathlib import Path

source = Path(sys.argv[1])
if (
    hashlib.sha256(source.read_bytes()).hexdigest()
    != "8e3ff9e67445e558a759b117910850cff1b1d4d492f45f715c2ee2db3d869bac"
):
    raise ValueError("Expected hygdata_v40.csv.gz")
dest = Path(__file__).resolve().parents[1] / "kepler/hyg40.csv.gz"
out = io.StringIO()
writer = csv.writer(out, lineterminator="\n")
writer.writerow(["id", "name", "x", "y", "z", "mag", "ci", "proper"])
with gzip.open(source, "rt") as file:
    for r in csv.DictReader(file):
        if not 0 < float(r["dist"]) < 100000:
            continue
        if (
            r["proper"]
            or float(r["dist"]) < 20
            or float(r["mag"]) < 6
            or int(r["id"]) % 20 == 0
        ):
            writer.writerow(
                [
                    r["id"],
                    r["proper"] or r["gl"] or "HYG " + r["id"],
                    r["x"],
                    r["y"],
                    r["z"],
                    r["mag"],
                    r["ci"],
                    int(bool(r["proper"])),
                ]
            )
dest.write_bytes(gzip.compress(out.getvalue().encode(), mtime=0))
