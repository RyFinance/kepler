"""Orthographic, CPU-rendered scientific viewport. All vertices come from the solver."""

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QWidget
from scipy.spatial.transform import Rotation

from . import lab, track
from . import parallax as p
from . import store as s

MINT = "#65d2bb"
GOLD = "#efb672"
BLUE = "#91bdf9"
INK = "#0c1015"


def line(q, a, b, c, width=1):
    q.setPen(QPen(QColor(c), width))
    q.drawLine(QPointF(*a), QPointF(*b))


def text(q, x, y, value, c="#a4b4c2", size=11):
    q.setPen(QColor(c))
    font = QFont("Menlo")
    font.setPixelSize(size)
    q.setFont(font)
    q.drawText(QPointF(x, y), value)


def camera(eye):
    up = np.array([0.0, 0.0, 1.0])
    if abs(eye[2]) > 0.999:
        up = np.array([0.0, 1.0, 0.0])
    right = p.unit(np.cross(up, eye))
    return np.stack([right, np.cross(eye, right), eye])


class View(QWidget):
    def __init__(self):
        super().__init__()
        self.setMinimumSize(360, 245)
        self.r = None
        self.facets = True
        self.overlay = False
        self.spread = False
        self.zoom = 1.0
        self.spin = True
        self.setCursor(Qt.OpenHandCursor)

    def reset(self):
        self.zoom = 1
        self.rot = np.eye(3)
        self.update()

    def set_doc(self, doc):
        self.doc = doc
        self.r = doc["result"]
        self.index = 0
        self.reset()
        self.ref = None
        self.overlay = False
        self.spread = False
        if doc["engine"] == "parallax":
            self.x = self.r["parameters"]
            self.mesh = p.surface(self.x)
            self.draws = [
                (draw["parameters"], p.surface(draw["parameters"]).vertices)
                for draw in self.r["bootstrap"][:24]
            ]
            if "comparison" in self.r:
                ref = lab.reference(
                    s.blob(
                        next(
                            f for f in doc["manifest"] if f["role"] == "reference_shape"
                        )
                    )
                )

                # Principal-frame comparison, normalized by longest extent.
                def canonical(m):
                    return (m.vertices - m.center_mass) @ m.principal_inertia_vectors.T

                u = canonical(ref)
                v = canonical(self.mesh)
                self.ref = (
                    u * np.ptp(v[:, 0]) / np.ptp(u[:, 0])
                ) @ self.mesh.principal_inertia_vectors
        elif doc["engine"] == "track":
            self.frames = track.frames(
                [s.blob(f) for f in doc["manifest"] if f["role"] == "image"]
            )
            self.images = []
            for a in track.aligned(self.frames):
                lo, hi = np.nanpercentile(a, [25, 99.9])
                pixels = np.ascontiguousarray(
                    (
                        255
                        * np.arcsinh(
                            20 * np.nan_to_num((a - lo) / (hi - lo)).clip(0, 1)
                        )
                        / np.arcsinh(20)
                    ).astype("uint8")
                )
                self.images.append(
                    QImage(
                        pixels.data,
                        pixels.shape[1],
                        pixels.shape[0],
                        pixels.strides[0],
                        QImage.Format_Grayscale8,
                    ).copy()
                )

    def mousePressEvent(self, e):
        self.last = e.position()

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            delta = e.position() - self.last
            self.last = e.position()
            self.rot = (
                Rotation.from_euler(
                    "xy", [delta.y() * 0.009, delta.x() * 0.009]
                ).as_matrix()
                @ self.rot
            )
            self.update()

    def wheelEvent(self, e):
        self.zoom = np.clip(self.zoom * np.exp(e.angleDelta().y() * 0.001), 0.4, 3)
        self.update()

    def paintEvent(self, event):
        q = QPainter(self)
        q.fillRect(self.rect(), QColor(INK))
        try:
            if not self.r:
                return
            if self.doc["engine"] == "track":
                self.sky(q)
            elif self.doc["engine"] == "parallax":
                self.shape(q)
        finally:
            q.end()

    def sky(self, q):
        t, _, _, h = self.frames[self.index]
        im = self.images[self.index]
        size = min(self.width(), self.height()) * self.zoom
        a = (self.width() - size) / 2
        b = (self.height() - size) / 2
        q.drawImage(QRectF(a, b, size, size), im)
        for candidate in self.r["tracks"]:
            tab = candidate["table"]
            x, y = self.frames[0][2].world_to_pixel_values(
                tab["ra_deg"], tab["dec_deg"]
            )
            last = None
            for i, j, k in zip(x, y, tab["frame"]):
                point = [
                    a + size * (i + 0.5) / im.width(),
                    b + size * (j + 0.5) / im.height(),
                ]
                if last:
                    line(q, last, point, MINT)
                last = point
                if k == self.index + 1:
                    q.setPen(QPen(QColor(GOLD), 2))
                    q.drawEllipse(QPointF(*point), 10, 10)
        text(
            q,
            15,
            25,
            f"FRAME {self.index + 1:02}   {h.get('FILTER', '')}   JD {t:.6f} UTC",
            MINT,
        )
        text(
            q,
            15,
            self.height() - 14,
            "ICRS  /  WCS registered to first frame  /  asinh",
        )

    def shape(self, q):
        t = self.r["table"]
        i = self.index
        eye = np.array([t["earth_" + k][i] for k in "xyz"])
        sun = np.array([t["sun_" + k][i] for k in "xyz"])
        angle = np.degrees(np.arccos(np.clip(sun @ eye, -1, 1)))
        orient = (
            p.basis(*self.x[2:4])
            @ Rotation.from_euler("z", p.TAU * t["phase"][i]).as_matrix()
        )
        cam = self.rot @ camera(eye)
        r = cam @ orient
        w, h = self.width(), self.height()
        center = np.array([w / 2, h / 2])
        scale = min(h * 0.34, w * 0.28) * self.zoom / self.x[0] * 1.22

        def screen(v):
            return center + v[..., :2] * [scale, -scale]

        for j in range(-12, 13):
            a, b = center + j * scale * 0.5
            c = "#1c2630" if j == 0 else "#121920"
            line(q, (a, 0), (a, h), c)
            line(q, (0, b), (w, b), c)
        q.setRenderHint(QPainter.Antialiasing)
        axis = r[:, 2]
        pole = axis * 1.52
        if self.spin:
            line(q, screen(-pole), screen(pole), MINT, 1.3)
        m = self.mesh
        pts = screen(m.vertices @ r.T)
        normal = m.face_normals @ r.T
        light = normal @ (cam @ sun)
        for k in np.argsort(normal[:, 2]):
            if normal[k, 2] <= 0:
                continue
            tri = QPolygonF([QPointF(*xy) for xy in pts[m.faces[k]]])
            intensity = max(0.0, light[k]) ** 0.78
            color = QColor(
                *[
                    int(z)
                    for z in np.array([30, 37, 46])
                    + intensity * np.array([194, 193, 188])
                ]
            )
            q.setPen(QPen(QColor(14, 23, 32, 92) if self.facets else color, 0.78))
            q.setBrush(color)
            q.drawPolygon(tri)
        if self.spread:
            from scipy.spatial import ConvexHull

            q.setBrush(Qt.NoBrush)
            q.setPen(QPen(QColor(94, 230, 210, 120), 1))
            for x, v in self.draws:
                phi = x[4] + p.TAU * x[5] * (t["jd"][i] - self.r["epoch_jd"])
                mat = cam @ p.basis(*x[2:4]) @ Rotation.from_euler("z", phi).as_matrix()
                outline = screen(v @ mat.T)
                q.drawPolygon(
                    QPolygonF(
                        [QPointF(*u) for u in outline[ConvexHull(outline).vertices]]
                    )
                )
            text(q, 15, 83, f"LOCAL DRAWS  {len(self.draws)}", MINT)
        if self.overlay and self.ref is not None:
            from scipy.spatial import ConvexHull

            pts = screen(self.ref @ r.T)
            q.setPen(QPen(QColor(GOLD), 1.6))
            q.setBrush(Qt.NoBrush)
            q.drawPolygon(
                QPolygonF([QPointF(*pt) for pt in pts[ConvexHull(pts).vertices]])
            )
            text(q, 15, 64, "DAMIT 112  /  aligned outline", GOLD)
        if self.spin:
            sign = 1 if axis[2] > 0 else -1
            line(q, screen(sign * pole), screen(sign * axis * self.x[1]), MINT, 1.3)
            text(q, *(screen(pole) + [5, -3]), "+Z", MINT)
        for j, (c, key) in enumerate([(GOLD, "X"), (BLUE, "Y"), (MINT, "Z")]):
            end = np.array([51, h - 50]) + r[:2, j] * [28, -28]
            line(q, [51, h - 50], end, c, 1.6)
            text(q, *(end + [-3, -4]), key, c)
        text(
            q,
            15,
            22,
            "OBSERVER  /  ECLIPTIC J2000"
            if np.allclose(self.rot, np.eye(3))
            else "FREE VIEW  /  ECLIPTIC J2000",
        )
        text(q, 15, 41, f"PHASE  {t['phase'][i]:.4f} cyc", MINT)
        text(q, w - 146, 22, f"α  {angle:.2f}°", GOLD)
        for j, (v, c, label) in enumerate([(sun, GOLD, "Sun"), (eye, BLUE, "Earth")]):
            origin = np.array([w - 125 + j * 69, h - 48])
            line(q, origin, origin + (cam @ v)[:2] * [28, -28], c, 2)
            text(q, origin[0] - 10, h - 14, label, c)
        text(q, 15, h - 91, "GRID  0.5 b", size=10)
