"""Numerical geometry for the scale explorer. Coordinates in AU, ICRS axes."""

import csv
import gzip
from functools import lru_cache
from pathlib import Path

import numpy as np
from astropy import units as u
from astropy.constants import GM_sun
from astropy.coordinates import (
    ICRS,
    BarycentricMeanEcliptic,
    CartesianRepresentation,
    Galactic,
    get_body_barycentric_posvel,
)
from astropy.time import Time
from scipy.spatial.transform import Rotation, Slerp

LY = u.lyr.to(u.au)
PC = u.pc.to(u.au)
CENTER = 8000 * PC
DISK = 50000 * LY
NAMES = [
    "Sun",
    "Mercury",
    "Venus",
    "Earth",
    "Mars",
    "Jupiter",
    "Saturn",
    "Uranus",
    "Neptune",
]
COLORS = [
    "#ffcf70",
    "#b6ab9b",
    "#f2c895",
    "#6fb5ff",
    "#e47b4f",
    "#dfb480",
    "#dbc390",
    "#83d6d5",
    "#719aff",
]
SIZES = [12, 4, 5, 5.5, 4.5, 9.5, 8.5, 6.5, 6.5]
GM = GM_sun.to_value(u.au**3 / u.day**2)


def rotation(frame):
    xyz = CartesianRepresentation(np.eye(3) * u.pc)
    return ICRS(xyz).transform_to(frame).cartesian.xyz.value


ECL = rotation(BarycentricMeanEcliptic(equinox=Time("J2000")))
GAL = rotation(Galactic())
FRAMES = Slerp([0, 1], Rotation.from_matrix(np.stack([ECL, GAL])))


def smooth(x):
    x = max(0, min(1, x))
    return x * x * (3 - 2 * x)


def plane(radius):
    return FRAMES(smooth((np.log10(radius) - 2) / 2)).as_matrix()


def positions(jd):
    time = Time(jd, format="jd", scale="tdb")
    states = [
        get_body_barycentric_posvel(body.lower(), time, ephemeris="builtin")
        for body in NAMES
    ]
    x = np.array([a.xyz.to_value(u.au) for a, b in states])
    v = np.array([b.xyz.to_value(u.au / u.day) for a, b in states])
    return x - x[0], v - v[0]


def conics(x, v):
    """Osculating, Sun-only paths for display, never used to step the planets."""
    h = np.cross(x, v)

    def length(a):
        return np.linalg.norm(a, axis=1, keepdims=True)

    ecc = np.cross(v, h) / GM - x / length(x)
    e = length(ecc)
    major = ecc / np.maximum(e, 1e-13)
    major = np.where(e < 1e-13, x / length(x), major)
    minor = np.cross(h / length(h), major)
    a = length(h) ** 2 / GM / (1 - e**2)
    phi = np.linspace(0, 2 * np.pi, 361)[:, None]
    return a[:, None, :] * (
        (np.cos(phi) - e[:, None, :]) * major[:, None, :]
        + (np.sqrt(1 - e**2) * minor)[:, None, :] * np.sin(phi)
    )


@lru_cache
def stars():
    with gzip.open(Path(__file__).with_name("hyg40.csv.gz"), "rt") as f:
        data = list(csv.DictReader(f))
    pos = np.array([[r["x"], r["y"], r["z"]] for r in data], float) * PC
    mag = np.array([float(r["mag"]) for r in data])
    color = np.array([float(r["ci"] or 0.65) for r in data])
    return (
        pos,
        np.linalg.norm(pos, axis=1),
        mag,
        color,
        [r["name"] for r in data],
        np.array([int(r["proper"]) for r in data]),
    )
