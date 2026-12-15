"""Recheck exported package hashes, numerical tables, group RMS and mesh topology."""

import json
import sys
from pathlib import Path

import numpy as np
import trimesh
from astropy.table import Table

from kepler.store import sha


def verify(folder):
    for line in (folder / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split("  ", 1)
        assert sha(folder / name) == digest, name
    doc = json.loads((folder / "evidence.json").read_bytes())
    r = doc["result"]
    for ext, fmt in [
        ("csv", "ascii.csv"),
        ("ecsv", "ascii.ecsv"),
        ("fits", "fits"),
        ("xml", "votable"),
    ]:
        a = Table.read(folder / ("samples." + ext), format=fmt)
        for k, v in r.get("table", {}).items():
            np.testing.assert_allclose(a[k], v, rtol=1e-12, atol=1e-14)
    if "residual" in a.colnames:
        np.testing.assert_allclose(
            a["observed"] - a["predicted"], a["residual"], atol=1e-14
        )
    if doc["engine"] == "parallax":
        for flag, k in [(0, "train_rms"), (1, "held_rms")]:
            np.testing.assert_allclose(
                r[k], np.mean(a["residual"][a["held"] == flag] ** 2) ** 0.5, rtol=1e-12
            )
        for ext in ["glb", "obj", "stl", "ply"]:
            mesh = trimesh.load(folder / ("relative." + ext), force="mesh")
            assert mesh.is_volume and len(mesh.faces) == r["facets"]
        assert f"{r['period_h']:.6f}" in (folder / "report.md").read_text()
    print("Verified", doc["engine"], doc["name"], doc["id"])


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        verify(Path(arg))
