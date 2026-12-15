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
from scipy.ndimage import map_coordinates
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


def disk_rgb(n=1440):
    """Illustrative barred exponential disk. A continuous field, no star positions."""
    # x points toward Galactic centre; y towards l=90 deg. Units of disk radius.
    ax = np.linspace(-1.13, 1.13, n, dtype="f")
    x, y = ax[None, :], -ax[:, None]
    r = np.hypot(x, y)
    phi = np.arctan2(y, x)
    angle = phi - 4.1 * np.log(0.1 + r)
    rng = np.random.default_rng(312)

    def field():
        total = 0
        for k, weight in [
            (18, 0.42),
            (50, 0.35),
            (140, 0.3),
            (400, 0.25),
            (1000, 0.21),
        ]:
            grid = rng.standard_normal((k, k), dtype="f")
            total = total + weight * map_coordinates(
                grid,
                [(y + 1.3 + x * 0.1) * k * 0.42, (x + 1.3 + y * 0.1) * k * 0.42],
                order=1,
                mode="wrap",
            )
        return total

    texture = field()
    phase = angle + 0.13 * texture + 0.075 * np.sin(7 * phi + 4 * r)
    arm = (0.5 + 0.5 * np.cos(4 * phase)) ** 4
    dust = (0.5 + 0.5 * np.cos(4 * phase - 0.74)) ** 9
    disk = np.clip((1.04 - r) * 6, 0, 1) ** 1.6 * np.exp(-1.75 * r)
    knots = np.exp(0.8 * texture + 0.24 * rng.standard_normal((n, n), dtype="f"))
    light = (
        disk
        * (0.4 + 0.38 * knots + arm * (1.15 + 1.9 * knots))
        * np.clip((r - 0.06) * 6, 0, 1)
    )
    light *= np.exp(-1.22 * dust * np.clip(1 + texture, 0, 3))
    u = x * 0.89 - y * 0.456
    v = x * 0.456 + y * 0.89
    core = (
        2.5 * np.exp(-np.hypot(u * 5, v * 13))
        + 1.2 * np.exp(-r * 9)
        + 4 * np.exp(-r * 46)
    )
    core *= 1 + 0.12 * texture
    rgb = np.stack(
        [
            0.49 * light + core * 1.64,
            0.68 * light + core * 1.03,
            0.9 * light + core * 0.58,
        ],
        axis=-1,
    )
    return np.ascontiguousarray(
        np.clip(255 * (1 - np.exp(-0.78 * rgb)), 0, 255).astype("uint8")
    )
