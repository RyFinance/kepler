"""Camera-space geometry for the 3D Atlas. All input positions are heliocentric AU."""

import gzip
import json
from functools import lru_cache
from pathlib import Path

import numpy as np
from astropy import units as u
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPolygonF
from scipy.spatial.transform import Rotation

from . import _scene
from . import cosmos as c

# JPL NAIF pck00011. Use J2000 pole constants and only linear terms in W.
# Columns: pole RA, Dec, prime-meridian constant, degrees/day, equatorial km.
PCK = np.array(
    [
        [286.13, 63.87, 84.176, 14.1844, 695700],
        [281.0103, 61.4155, 329.5988, 6.1385108, 2440.53],
        [272.76, 67.16, 160.20, -1.4813688, 6051.8],
        [0, 90, 190.147, 360.9856235, 6378.1366],
        [317.269202, 54.432516, 176.049863, 350.891982443297, 3396.19],
        [268.056595, 64.495303, 284.95, 870.536, 71492],
        [40.589, 83.537, 38.90, 810.7939024, 60268],
        [257.311, -15.175, 203.81, -501.1600928, 25559],
        [299.36, 43.46, 249.978, 541.1397757, 24764],
    ]
)
RADII = PCK[:, 4] * u.km.to(u.au)
COLORS = np.array([QColor(color).getRgb()[:3] for color in c.COLORS], float)
ORBIT_RADII = np.array([0, 0.387, 0.723, 1, 1.524, 5.2, 9.54, 19.2, 30.1])
DIST = 2.4


def attitude(jd):
    ra, dec, w, rate, _ = PCK.T
    angles = np.column_stack((ra + 90, 90 - dec, (w + rate * (jd - 2451545.0)) % 360))
    return Rotation.from_euler("ZXZ", angles, degrees=True).as_matrix()


@lru_cache
def land_mask():
    """Rasterize geographic polygons once for equirectangular sphere lookup."""
    image = QImage(1024, 512, QImage.Format_Grayscale8)
    image.fill(0)
    with gzip.open(Path(__file__).with_name("land.geojson.gz"), "rt") as f:
        features = json.load(f)["features"]
    painter = QPainter(image)
    try:
        painter.setPen(Qt.NoPen)
        for feature in features:
            for i, ring in enumerate(feature["geometry"]["coordinates"]):
                painter.setBrush(Qt.black if i else Qt.white)
                painter.drawPolygon(
                    QPolygonF(
                        [
                            QPointF((x + 180) * 1024 / 360, (90 - y) * 512 / 180)
                            for x, y in ring
                        ]
                    )
                )
    finally:
        painter.end()
    return bytes(image.constBits())


@lru_cache
def galaxy():
    """Deterministic samples of an illustrative 3D luminosity density, not stars."""
    rng = np.random.default_rng(312)
    n = 115000
    r = np.sqrt(rng.random(n))
    mix = rng.random(n)
    # A diffuse disk interleaved with four logarithmic arms of varying widths.
    theta = rng.integers(0, 4, n) * np.pi / 2 + 4.1 * np.log(0.1 + r)
    theta += 0.13 * np.sin(19 * r + theta * 0.4) + rng.normal(0, 0.10, n)
    diffuse = mix < 0.34
    theta[diffuse] = rng.uniform(0, 2 * np.pi, diffuse.sum())
    z = rng.normal(0, 0.014 + 0.011 * r + 0.024 * diffuse)
    xy = np.column_stack((r * np.cos(theta), r * np.sin(theta), z))
    intensity = (
        np.exp(-1.8 * r) * np.clip((1 - r) * 7, 0, 1) * np.clip((r - 0.04) * 9, 0, 1)
    )
    intensity *= rng.lognormal(-0.22, 0.65, n)
    rgb = intensity[:, None] * np.where(diffuse[:, None], [45, 50, 65], [31, 52, 88])
    # Triaxial inner bar and a rounder bulge.
    bar = rng.normal(size=(24000, 3)) * [0.177, 0.062, 0.05]
    bar = Rotation.from_euler("z", -27, degrees=True).apply(bar)
    bulge = rng.normal(size=(10000, 3)) * [0.093, 0.093, 0.095]
    pts = np.vstack((xy, bar, bulge))
    rgb = np.vstack(
        (rgb, rng.uniform(0.2, 1, (len(bar) + len(bulge), 1)) * [28, 15, 6])
    )
    return pts, rgb


@lru_cache
def shells():
    # Graticules describe distance bounds, not individual comet orbits.
    t = np.linspace(0, 2 * np.pi, 145)
    circles = []
    for lon in np.arange(0, np.pi, np.pi / 8):
        circles.append(
            np.c_[np.cos(t) * np.cos(lon), np.cos(t) * np.sin(lon), np.sin(t)]
        )
    for lat in np.radians(np.arange(-75, 90, 15)):
        circles.append(
            np.c_[
                np.cos(t) * np.cos(lat),
                np.sin(t) * np.cos(lat),
                np.full_like(t, np.sin(lat)),
            ]
        )
    return np.array(circles)


class Camera:
    def __init__(self, w, h, radius, turn, tilt, target, pan):
        self.width = w
        self.height = h
        self.radius = radius
        self.focal = min(w, h) * 0.5 * DIST
        self.center = np.array([w / 2, h / 2])
        orbit = Rotation.from_euler("zx", [turn, tilt], degrees=True).as_matrix()
        self.rotation = np.diag([1.0, 1.0, -1.0]) @ orbit @ c.plane(radius)
        self.offset = np.array(
            [pan[0] * DIST / self.focal, -pan[1] * DIST / self.focal, DIST]
        )
        self.target = target

    def camera(self, xyz):
        return ((xyz - self.target) / self.radius) @ self.rotation.T + self.offset

    def pixel(self, points):
        return self.center + points[..., :2] * [self.focal, -self.focal] / np.maximum(
            points[..., 2:], 0.025
        )

    def visible(self, points, margin=0):
        xy = self.pixel(points)
        return (points[..., 2] > 0.025) & np.all(
            (xy >= -margin) & (xy <= 2 * self.center + margin), axis=-1
        )


def paths(points, color):
    a = points[..., :-1, :].reshape(-1, 3)
    b = points[..., 1:, :].reshape(-1, 3)
    return np.column_stack((a, b, np.broadcast_to(color, a.shape)))


def pack(arrays):
    if not arrays:
        return b""
    return np.ascontiguousarray(
        arrays[0] if len(arrays) == 1 else np.vstack(arrays), dtype="d"
    )


def solar(cam, view, draw_paths=True, inset=False):
    """Build true spherical geometry, with enlarged navigation markers at wide scales."""
    bodies = []
    lines = []
    labels = []
    rotation = cam.rotation
    attitude_cam = rotation @ attitude(view.jd)
    n = 5 if inset else 9
    xyz = cam.camera(view.pos[:n])
    px = cam.pixel(xyz)
    for i in range(n - 1, -1, -1):
        if i and draw_paths and 0.001 < ORBIT_RADII[i] / cam.radius < 10:
            points = cam.camera(view.orbits[i - 1])
            lines.append(
                paths(points, COLORS[i] * (0.9 if i == view.selected_index else 0.53))
            )
        if not cam.visible(xyz[i], 100):
            continue
        marker = c.SIZES[i] * (0.75 if inset else 1.75)
        if i:
            marker = min(marker, 0.17 * ORBIT_RADII[i] / cam.radius * cam.focal / DIST)
        else:
            marker = min(marker, max(5.0, 0.10 * cam.focal / (cam.radius * DIST)))
        radius = max(RADII[i] / cam.radius, marker * DIST / cam.focal)
        size = radius * cam.focal / xyz[i, 2]
        if size < 1.1 or xyz[i, 2] <= radius + 0.025:
            continue
        light = -(rotation @ view.pos[i]) / max(np.linalg.norm(view.pos[i]), 1e-12)
        pole, east, prime = attitude_cam[i].T[[2, 1, 0]]
        bodies.append(np.r_[xyz[i], radius, i, COLORS[i], light, pole, east, prime])
        labels.append((px[i], size, i, xyz[i, 2]))
    return lines, bodies, labels


def catalogue(cam, data):
    pos, dist, mag, ci, names, proper = data
    if cam.radius > 17000 * c.LY:
        return [], []
    points = cam.camera(pos)
    ids = np.flatnonzero(cam.visible(points))
    if not len(ids):
        return [], []
    # Retain the real distant sky at solar scales. Nearby stars grow with approach.
    close = np.clip(2.3 - dist[ids] / cam.radius, 0, 1)
    k = np.clip((7.5 - mag[ids]) * 0.13, 0.05, 1)
    # The local sample collapses into a bright knot at large distances.
    # Reduce the size boost before blending the whole catalogue into the disk.
    scale = np.log10(cam.radius / c.LY)
    close *= 1 - c.smooth((scale - 1.5) / 1.35)
    fade = 1 - c.smooth((scale - 2.25) / 1.6)
    size = 0.96 + 1.23 * k + close * np.clip(4.8 / points[ids, 2], 0.2, 3.0)
    shade = np.array([[180, 206, 255], [255, 238, 205], [255, 181, 130]])[
        np.digitize(ci[ids], [0.35, 1.1])
    ]
    rgb = shade * ((0.20 + 0.76 * k + close * 0.83) * fade)[:, None]
    cloud = np.column_stack((points[ids], rgb, size))
    label_ids = ids[(close > 0.04) & (proper[ids] > 0)]
    order = np.argsort(dist[label_ids] if cam.radius < 40 * c.LY else mag[label_ids])
    labels = [(cam.pixel(points[i]), names[i], dist[i]) for i in label_ids[order[:40]]]
    return [cloud], labels


def volume(cam, dragging=False):
    pts, col = galaxy()
    # Keep a stable subset of each component during a drag, then refine on release.
    if dragging:
        pts, col = pts[::3], col[::3]
    basis = cam.rotation @ c.GAL.T
    core = cam.camera(c.GAL[0] * c.CENTER)
    coords = pts @ (basis.T * (c.DISK / cam.radius)) + core
    x, y, z = coords.T
    keep = (
        (z > 0.025)
        & (abs(x) < z * ((cam.width / 2 + 8) / cam.focal))
        & (abs(y) < z * ((cam.height / 2 + 8) / cam.focal))
    )
    points = coords[keep]
    # Emissive volume samples broaden at close range and compress in the distance.
    fade = c.smooth((np.log10(cam.radius / c.LY) - 2.7) / 1.38)
    sizes = np.clip(
        0.0088 * cam.focal * c.DISK / cam.radius / np.maximum(0.1, points[:, 2]),
        1.45,
        4.2,
    )
    return np.column_stack(
        (points, col[keep] * (fade * (7.95 if dragging else 2.65)), sizes)
    ), core


def render(cam, clouds, lines, bodies):
    data = _scene.render(
        cam.width,
        cam.height,
        cam.focal,
        pack(clouds),
        pack(lines),
        pack(bodies),
        land_mask(),
    )
    return QImage(data, cam.width, cam.height, QImage.Format_RGBA8888).copy()
