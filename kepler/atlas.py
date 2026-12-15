"""Cached SBDB snapshots and osculating, two-body geometry at the solution epoch."""

import json

import numpy as np
from scipy.optimize import brentq
from scipy.spatial.transform import Rotation

from . import store as s


def orbit(record, jd=None):
    data = record["orbit"]
    el = {
        a["name"]: float(a["value"])
        for a in data["elements"]
        if a.get("value") is not None
    }
    e, a = el["e"], el["a"]
    if not 0 <= e < 1 or a <= 0 or data["equinox"] != "J2000":
        raise ValueError("Only bound J2000 orbits are supported")
    r = Rotation.from_euler("ZXZ", [el["om"], el["i"], el["w"]], degrees=True)

    def xyz(E):
        return r.apply(
            a
            * np.column_stack(
                [np.cos(E) - e, np.sqrt(1 - e**2) * np.sin(E), np.zeros_like(E)]
            )
        )

    mean = np.deg2rad(el["ma"]) % (2 * np.pi)
    epoch = float(data["epoch"])
    if jd is not None:
        from .cosmos import GM

        mean = (mean + np.sqrt(GM / a**3) * (jd - epoch)) % (2 * np.pi)
    ecc = brentq(lambda u: u - e * np.sin(u) - mean, 0, 2 * np.pi)
    return dict(
        epoch_jd_tdb=epoch,
        position_jd_tdb=epoch if jd is None else jd,
        position_au=xyz(ecc)[0],
        path_au=xyz(np.linspace(0, 2 * np.pi, 361)),
        frame="Heliocentric ecliptic J2000 • osculating ellipse, no perturbations",
    )


def lookup(key, refresh=False):
    if not key or len(key) > 100:
        raise ValueError("Provide a designation or name")
    prior = next((m for m in s.listing("sbdb") if m["key"] == key), None)
    if not prior or refresh:
        url = s.query(
            "https://ssd-api.jpl.nasa.gov/sbdb.api",
            sstr=key,
            **{"phys-par": 1, "full-prec": 1},
        )
        rec = s.acquire("sbdb", url)
        data = json.loads(s.blob(rec).read_bytes())
        if "orbit" not in data:
            raise ValueError(data.get("message", "No unique orbit"))
        prior = s.save(s.uid(), "sbdb", dict(key=key, source=rec))
    data = json.loads(s.blob(prior["source"]).read_bytes())
    return dict(**prior, catalogue=data, geometry=orbit(data))
