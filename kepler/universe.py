"""Zoom continuously between geometric ephemerides, catalogue stars and a schematic disk."""

from time import monotonic

import numpy as np
from astropy.time import Time
from PySide6 import QtWidgets as W
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QImage,
    QKeySequence,
    QPainter,
    QPen,
    QPolygonF,
    QRadialGradient,
    QShortcut,
    QTransform,
)
from scipy.spatial.transform import Rotation

from . import cosmos as c
from .desktop import app, btn, combo, label, panel, row
from .view import BLUE, GOLD, MINT, line, text

PRESETS = [
    ("Inner planets", 2.05),
    ("Solar System", 36.0),
    ("Oort cloud", 125000.0),
    ("Nearby stars", 18 * c.LY),
    ("Milky Way", 63000 * c.LY),
]
MIN = -0.65
MAX = np.log10(145000 * c.LY)
BG = "#070b12"


def distance(au):
    if au >= 0.15 * c.LY:
        ly = au / c.LY
        return f"{ly:,.0f} ly" if ly >= 100 else f"{ly:.2f} ly"
    return f"{au:,.0f} au" if au >= 100 else f"{au:.3g} au"


def ball(q, spot, r, color, halo=False):
    p = QPointF(*spot)
    q.setPen(Qt.NoPen)
    if halo:
        grad = QRadialGradient(p, r * 4)
        hue = QColor(color)
        hue.setAlpha(92)
        grad.setColorAt(0, hue)
        hue.setAlpha(0)
        grad.setColorAt(1, hue)
        q.setBrush(grad)
        q.drawEllipse(p, r * 4, r * 4)
    grad = QRadialGradient(p, r, QPointF(spot[0] - r * 0.38, spot[1] - r * 0.45))
    grad.setColorAt(0, QColor(color).lighter(142))
    grad.setColorAt(0.62, QColor(color))
    grad.setColorAt(1, QColor(color).darker(155))
    q.setBrush(grad)
    q.drawEllipse(p, r, r)


class Space(W.QWidget):
    changed = Signal()
    selected = Signal(str)

    def __init__(self):
        super().__init__()
        self.setMinimumSize(650, 390)
        self.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.OpenHandCursor)
        self.zoom = self.target = np.log10(36.0)
        self.pan = np.zeros(2)
        self.tilt = 24.0
        self.turn = -16.0
        self.labels = self.paths = True
        self.playing = False
        self.touring = False
        self.speed = 8
        self.start = None
        self.selected_index = None
        self.hits = []
        self.star_data = c.stars()
        self.set_time(Time.now().tdb.jd)
        self.tick = QTimer(self)
        self.tick.setInterval(30)
        self.tick.timeout.connect(self.step)
        self.last = monotonic()
        self.disk = None

    def set_time(self, jd):
        self.jd = float(np.clip(jd, 2415021.0, 2488069.0))
        if self.jd != jd:
            self.playing = False
        self.pos, vel = c.positions(self.jd)
        self.orbits = c.conics(self.pos[1:], vel[1:])
        self.update()

    def motion(self):
        if not self.tick.isActive():
            self.last = monotonic()
            self.tick.start()

    def step(self):
        now = monotonic()
        dt = min(now - self.last, 0.12)
        self.last = now
        if self.touring:
            end = np.log10(PRESETS[-1][1])
            self.target = self.zoom = min(end, self.zoom + dt * 0.57)
            self.touring = self.zoom < end
            self.tilt = 24 * (1 - c.smooth((self.zoom - 2) / 2))
            self.turn = -16 * (1 - c.smooth((self.zoom - 2) / 2))
        diff = self.target - self.zoom
        self.zoom = (
            self.target
            if abs(diff) < 0.001
            else self.zoom + diff * (1 - np.exp(-dt * 9))
        )
        if self.playing:
            self.set_time(self.jd + dt * self.speed)
        if not self.touring and not self.playing and self.zoom == self.target:
            self.tick.stop()
        self.changed.emit()
        self.update()

    def tour(self):
        if self.touring:
            self.touring = False
        else:
            self.pan[:] = 0
            self.selected_index = None
            self.selected.emit("")
            if self.zoom >= np.log10(PRESETS[-1][1]) - 0.02:
                self.zoom = self.target = np.log10(PRESETS[0][1])
            self.touring = True
            self.motion()
        self.changed.emit()

    def jump(self, radius):
        self.pan[:] = 0
        self.selected_index = None
        self.selected.emit("")
        self.tilt = 24.0 if radius < 100 else 0.0
        self.turn = -16.0 if radius < 100 else 0.0
        self.zoom_to(np.log10(radius))

    def zoom_to(self, z, immediate=False):
        self.touring = False
        self.target = float(np.clip(z, MIN, MAX))
        if immediate:
            self.zoom = self.target
            self.changed.emit()
            self.update()
        else:
            self.motion()

    def wheelEvent(self, event):
        dy = (
            event.pixelDelta().y() / 260
            if event.pixelDelta().y()
            else event.angleDelta().y() / 650
        )
        self.zoom_to(self.target - dy)
        event.accept()

    def event(self, event):
        if (
            event.type() == QEvent.NativeGesture
            and event.gestureType() == Qt.ZoomNativeGesture
        ):
            self.zoom_to(self.target - 1.6 * event.value())
            return True
        return super().event(event)

    def mousePressEvent(self, event):
        self.start = self.prev = event.position()
        self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self.start is None:
            return
        dx, dy = (event.position() - self.prev).toTuple()
        self.prev = event.position()
        if event.buttons() & Qt.RightButton or event.modifiers() & Qt.ShiftModifier:
            self.pan += np.array([dx, dy])
        else:
            self.turn += dx * 0.35
            self.tilt = float(np.clip(self.tilt + dy * 0.25, -78, 78))
        self.update()

    def mouseReleaseEvent(self, event):
        self.setCursor(Qt.OpenHandCursor)
        if (
            self.start is not None
            and (event.position() - self.start).manhattanLength() < 5
        ):
            point = np.array(event.position().toTuple())
            if self.hits:
                d, name, info, idx = min(
                    (
                        (np.linalg.norm(point - p), name, info, idx)
                        for p, name, info, idx in self.hits
                    ),
                    key=lambda h: h[0],
                )
                self.selected_index = idx if d < 16 else None
                self.selected.emit(name + "   /   " + info if d < 16 else "")
                self.update()
        self.start = None

    def paintEvent(self, event):
        q = QPainter(self)
        try:
            self.render_scene(q)
        finally:
            q.end()

    def render_scene(self, q):
        q.fillRect(self.rect(), QColor(BG))
        q.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        radius = 10**self.zoom
        scale = min(w, h) * 0.5 / radius
        rot = Rotation.from_euler(
            "xz", [self.tilt, self.turn], degrees=True
        ).as_matrix()
        camera = rot @ c.plane(radius)
        proj = camera[:2] * np.array([[scale], [-scale]])
        gal = proj @ c.GAL.T
        focus = c.smooth((np.log10(radius / c.LY) - 3.8) / 0.95)
        center = np.array([w / 2, h / 2]) + self.pan
        sun = center - gal[:, 0] * c.CENTER * focus
        core = sun + gal[:, 0] * c.CENTER
        self.hits = []
        self.boxes = []

        def here(xy, margin=0):
            return -margin <= xy[0] <= w + margin and -margin <= xy[1] <= h + margin

        def tag(xy, name, color, offset=12):
            if not self.labels:
                return
            for dx, dy in [
                (offset, -offset),
                (offset, offset + 10),
                (-offset - 7 * len(name), -offset),
                (-offset - 7 * len(name), offset + 10),
                (offset, offset + 27),
            ]:
                x, y = xy + [dx, dy]
                rect = QRectF(x - 2, y - 12, len(name) * 7.5 + 6, 17)
                if (
                    x < 5
                    or rect.right() > w - 5
                    or y < 36
                    or y > h - 35
                    or any(rect.intersects(b) for b in self.boxes)
                ):
                    continue
                self.boxes.append(rect)
                q.fillRect(rect, QColor(5, 9, 14, 162))
                text(q, x, y, name, color, 12)
                break

        if radius > 300 * c.LY:
            if self.disk is None:
                arr = c.disk_rgb()
                self.disk = QImage(
                    arr.data,
                    arr.shape[1],
                    arr.shape[0],
                    arr.strides[0],
                    QImage.Format_RGB888,
                ).copy()
            alpha = c.smooth((self.zoom - np.log10(300 * c.LY)) / 1.8)
            size = self.disk.width()
            a, b = (gal[:, 0] * 2.26 * c.DISK / size, -gal[:, 1] * 2.26 * c.DISK / size)
            q.save()
            q.setOpacity(alpha)
            q.setCompositionMode(QPainter.CompositionMode_Plus)
            q.setWorldTransform(QTransform(a[0], a[1], b[0], b[1], core[0], core[1]))
            q.drawImage(QPointF(-size / 2, -size / 2), self.disk)
            q.restore()
            if here(core):
                tag(core, "Galactic centre", "#ffe3be", 20)
                self.hits.append(
                    (core, "Galactic centre", "8 kpc from Sun • schematic", None)
                )
        if 90 < radius < 6 * c.LY and self.paths:
            # Boundaries are indicative distances, not observed cloud surfaces.
            for inner, outer in [(2000, 5000), (10000, 100000)]:
                if inner * scale > max(w, h) * 1.5:
                    continue
                band = QRadialGradient(QPointF(*sun), outer * scale)
                band.setColorAt(0, QColor(60, 110, 154, 0))
                band.setColorAt(inner / outer - 0.001, QColor(60, 110, 154, 0))
                band.setColorAt(inner / outer, QColor(60, 110, 154, 39))
                band.setColorAt(1, QColor(60, 110, 154, 12))
                q.setPen(Qt.NoPen)
                q.setBrush(band)
                q.drawEllipse(QPointF(*sun), outer * scale, outer * scale)
            for au, name in [
                (2000, "2,000 au"),
                (5000, "5,000 au"),
                (10000, "10,000 au"),
                (100000, "100,000 au"),
            ]:
                pixels = au * scale
                if 18 < pixels < min(w, h) * 0.7:
                    q.setBrush(Qt.NoBrush)
                    q.setPen(QPen(QColor("#47586b"), 1, Qt.DashLine))
                    q.drawEllipse(QPointF(*sun), pixels, pixels)
                    tag(sun + [pixels, 0], name, BLUE, 5)
        if 155 < radius < 2300 and self.paths:
            for days in (1, 3, 7):
                pixels = days * c.LY / 365.25 * scale
                if 34 < pixels < min(w, h) * 0.53:
                    q.setBrush(Qt.NoBrush)
                    q.setPen(QPen(QColor("#445567"), 1, Qt.DotLine))
                    q.drawEllipse(QPointF(*sun), pixels, pixels)
                    tag(
                        sun + [pixels, 0],
                        f"{days} light-day" + ("s" if days > 1 else ""),
                        BLUE,
                        6,
                    )
        if 120 < radius < 2800:
            # Indicate the edge of interplanetary space while the outer orbits shrink.
            text(q, 22, 86, "Oort cloud inner edge estimated at 2,000–5,000 au", GOLD)
        if 170 < radius < 5 * c.LY:
            text(
                q,
                22,
                111 if radius < 2800 else 86,
                "INNER EDGE    2,000–5,000 au",
                BLUE,
            )
            text(
                q,
                22,
                132 if radius < 2800 else 107,
                "OUTER EDGE   10,000–100,000 au",
                BLUE,
            )
        if 1.5 * c.LY < radius < 22000 * c.LY:
            pos, dist, mag, ci, names, proper = self.star_data
            ids = np.where(dist <= radius * 1.85)[0]
            xy = pos[ids] @ proj.T + sun
            mask = (xy[:, 0] >= 0) & (xy[:, 0] < w) & (xy[:, 1] >= 0) & (xy[:, 1] < h)
            xy = xy[mask]
            ids = ids[mask]
            visible = len(ids)
            if visible:
                q.save()
                q.setOpacity(1 - c.smooth((np.log10(radius / c.LY) - 3.1) / 1.23))
                # Catalogue magnitude bins determine marker size. Colour indices are approximate.
                size = np.digitize(mag[ids], (1.0, 3.0, 5.5))
                tint = np.digitize(ci[ids], (0.35, 1.1))
                for group, diam in enumerate([5.0, 3.3, 2.1, 1.35]):
                    for j, colour in enumerate(["#b4ceff", "#f5e7ce", "#ffb687"]):
                        pts = xy[(size == group) & (tint == j)]
                        if not len(pts):
                            continue
                        col = QColor(colour)
                        col.setAlpha(230 - group * 32)
                        q.setPen(
                            QPen(
                                col,
                                diam if visible > 100 else max(4.0, diam),
                                Qt.SolidLine,
                                Qt.RoundCap,
                            )
                        )
                        q.drawPoints(QPolygonF([QPointF(*pt) for pt in pts]))
                for k in np.argsort(mag[ids] if visible > 100 else dist[ids])[
                    : min(visible, 250)
                ]:
                    i = ids[k]
                    pt = xy[k]
                    if (
                        proper[i]
                        and len(self.boxes) < 20
                        and np.linalg.norm(pt - sun) > 34
                    ):
                        tag(pt, names[i], "#bacada", 7)
                    self.hits.append(
                        (
                            pt,
                            names[i],
                            distance(dist[i]) + " • HYG v4 catalogue distance",
                            None,
                        )
                    )
                self.visible = visible
                q.restore()
        if radius < 2400:
            for i, path in enumerate(self.orbits, 1):
                orbit = path @ proj.T + sun
                if not self.paths or np.ptp(orbit[:, 0]) < 8:
                    continue
                col = QColor(c.COLORS[i])
                col.setAlpha(105 if self.selected_index != i else 235)
                q.setPen(QPen(col, 1.1 if self.selected_index != i else 1.8))
                q.setBrush(Qt.NoBrush)
                q.drawPolyline(QPolygonF([QPointF(*xy) for xy in orbit]))
            points = self.pos @ proj.T + sun
            for i in range(8, 0, -1):
                spot = points[i]
                if not here(spot, 12) or np.linalg.norm(spot - sun) < 9:
                    continue
                r = min(c.SIZES[i], max(2, np.linalg.norm(spot - sun) / 7))
                ball(q, spot, r, c.COLORS[i])
                if i == 6:
                    q.save()
                    q.translate(*spot)
                    q.rotate(-21)
                    q.setPen(QPen(QColor("#d9c49e"), 1.6))
                    q.setBrush(Qt.NoBrush)
                    q.drawEllipse(QPointF(0, 0), r * 1.75, r * 0.45)
                    q.restore()
                if self.selected_index == i:
                    q.setPen(QPen(QColor(MINT), 1))
                    q.setBrush(Qt.NoBrush)
                    q.drawEllipse(QPointF(*spot), r + 6, r + 6)
                if np.linalg.norm(spot - sun) > 25:
                    tag(spot, c.NAMES[i], c.COLORS[i], r + 5)
                self.hits.append(
                    (
                        spot,
                        c.NAMES[i],
                        distance(np.linalg.norm(self.pos[i])) + " from Sun",
                        i,
                    )
                )
        if here(sun, 30):
            radius_px = np.clip(10 - 0.95 * self.zoom, 4.5, 12)
            ball(q, sun, radius_px, c.COLORS[0], True)
            if radius > 200 * c.LY:
                q.setPen(QPen(QColor(MINT), 1.6))
                q.setBrush(Qt.NoBrush)
                q.drawEllipse(QPointF(*sun), 10, 10)
            tag(sun, "Solar System" if radius > 120 else "Sun", GOLD, 14)
            self.hits.append((sun, "Sun", "Origin of heliocentric distances", 0))
        if 14 < radius < 110 and w > 925 and h > 495:
            # At planetary-system scale the four inner orbits collapse into a few pixels.
            # Keep them readable in an explicitly magnified second projection.
            half = min(148.0, h * 0.19, w * 0.115)
            corner = np.array([w - half - 28.0, half + 55.0])
            rect = QRectF(w - 2 * half - 36, 17, 2 * half + 16, 2 * half + 58)
            q.setBrush(QColor(9, 16, 25, 236))
            q.setPen(QPen(QColor("#243242"), 1))
            q.drawRect(rect)
            text(q, rect.left() + 12, 40, "INNER SYSTEM   /   2 au radius", MINT, 11)
            inset = proj / scale * (half / 2)
            ball(q, corner, 6.0, c.COLORS[0], True)
            for i in range(1, 5):
                if self.paths:
                    q.setPen(QPen(QColor(c.COLORS[i]).darker(240), 1))
                    q.setBrush(Qt.NoBrush)
                    q.drawPolyline(
                        QPolygonF(
                            [
                                QPointF(*pt)
                                for pt in self.orbits[i - 1] @ inset.T + corner
                            ]
                        )
                    )
                spot = corner + inset @ self.pos[i]
                ball(q, spot, 4.0, c.COLORS[i])
                tag(spot, c.NAMES[i], c.COLORS[i], 7)
                self.hits.append(
                    (
                        spot,
                        c.NAMES[i],
                        distance(np.linalg.norm(self.pos[i])) + " from Sun",
                        i,
                    )
                )
        if radius < 150:
            title = "INNER PLANETS" if radius < 5 else "SOLAR SYSTEM"
            note = "Astropy positions   /   osculating paths   /   markers enlarged"
        elif radius < 2.4 * c.LY:
            title = "OUTER SOLAR SYSTEM"
            note = "Oort cloud   /   estimated boundary ranges"
        elif radius < 300 * c.LY:
            title = "SOLAR NEIGHBOURHOOD"
            note = "HYG v4   /   selected catalogue stars   /   static coordinates"
        else:
            title = "MILKY WAY"
            note = "Schematic spiral density   /   Sun at 8 kpc   /   arm positions illustrative"
        q.fillRect(
            QRectF(12, 9, min(w - 24, max(310, len(note) * 6.8)), 57),
            QColor(7, 11, 18, 185),
        )
        text(q, 22, 32, title, MINT, 15)
        text(q, 22, 53, note)
        if self.selected_index and radius < 2400:
            i = self.selected_index
            text(
                q,
                22,
                h - 48,
                f"{c.NAMES[i]}   /   {np.linalg.norm(self.pos[i]):.4f} au from Sun",
                c.COLORS[i],
                13,
            )
        # The bar measures projected length in the viewing plane.
        raw = 145 / scale
        unit = c.LY if raw > 0.1 * c.LY else 1.0
        base = 10 ** np.floor(np.log10(raw / unit))
        length = (
            max(a for a in [1, 2, 5] if a <= raw / unit / base + 1e-9) * base * unit
        )
        x0 = w - 24 - length * scale
        line(q, (x0, h - 23), (w - 24, h - 23), BLUE, 1.2)
        for x in [x0, w - 24]:
            line(q, (x, h - 27), (x, h - 19), BLUE)
        text(q, x0 - 5, h - 34, distance(length), BLUE)
        text(
            q,
            22,
            h - 20,
            "Drag to rotate    ·    Shift-drag to pan    ·    Scroll or pinch to zoom",
        )


class Universe(W.QMainWindow):
    def __init__(self):
        super().__init__()
        self.resize(1400, 890)
        self.setWindowTitle("Kepler   /   Scale explorer")
        self.space = Space()
        self.steps = []
        for i, (name, radius) in enumerate(PRESETS):
            b = btn(name, lambda value=radius: self.space.jump(value))
            b.setCheckable(True)
            self.steps.append(b)
            QShortcut(QKeySequence(str(i + 1)), self, activated=b.click)

        def option(name, attr):
            b = W.QPushButton(name)
            b.setCheckable(True)
            b.setChecked(True)
            b.toggled.connect(
                lambda on: (setattr(self.space, attr, on), self.space.update())
            )
            return b

        self.slider = W.QSlider(Qt.Horizontal)
        self.slider.setRange(0, 4000)
        self.slider.setMinimumWidth(300)
        self.slider.valueChanged.connect(self.zoom)
        self.timestamp = label("", "value")
        self.scale = label("", "value")
        self.scale.setMinimumWidth(155)
        self.play = btn("▶  Play", self.toggle, True)
        self.tour = btn("Zoom out tour", self.space.tour)
        self.speed = combo(["−30 d/s", "−1 d/s", "1 d/s", "8 d/s", "30 d/s", "90 d/s"])
        self.speed.setCurrentIndex(3)
        self.speed.currentIndexChanged.connect(self.change_speed)
        self.description = label("")
        self.space.selected.connect(self.description.setText)
        self.space.changed.connect(self.refresh)
        self.setCentralWidget(
            panel(
                row(
                    label("KEPLER", "brand"),
                    label("ATLAS", "heading"),
                    None,
                    *self.steps,
                    None,
                    option("Orbits", "paths"),
                    option("Labels", "labels"),
                    btn("Reset", self.home),
                ),
                self.space,
                row(
                    self.play,
                    self.speed,
                    btn("Now", self.now),
                    self.timestamp,
                    self.tour,
                    None,
                    self.description,
                ),
                row(
                    label("VIEW RADIUS", "heading"),
                    self.scale,
                    btn("−", lambda: self.space.zoom_to(self.space.target + 0.32)),
                    self.slider,
                    btn("+", lambda: self.space.zoom_to(self.space.target - 0.32)),
                ),
                margin=0,
                gap=0,
            )
        )
        for key, fn in [
            ("Space", self.toggle),
            ("Home", self.home),
            ("Ctrl+0", self.home),
            ("-", lambda: self.space.zoom_to(self.space.target + 0.32)),
            ("=", lambda: self.space.zoom_to(self.space.target - 0.32)),
        ]:
            QShortcut(QKeySequence(key), self, activated=fn)
        self.refresh()

    def zoom(self, val):
        self.space.zoom_to(MAX - (MAX - MIN) * val / 4000, True)

    def now(self):
        self.space.set_time(Time.now().tdb.jd)
        self.refresh()

    def change_speed(self, idx):
        self.space.speed = [-30, -1, 1, 8, 30, 90][idx]

    def toggle(self):
        self.space.playing = not self.space.playing
        self.space.motion()
        self.refresh()

    def home(self):
        self.space.jump(36)

    def refresh(self):
        view = self.space
        self.play.setText("Ⅱ  Pause" if view.playing else "▶  Play")
        self.tour.setText("Stop tour" if view.touring else "Zoom out tour")
        if view.selected_index:
            self.description.setText(
                c.NAMES[view.selected_index]
                + "   /   "
                + distance(np.linalg.norm(view.pos[view.selected_index]))
                + " from Sun"
            )
        self.timestamp.setText(
            Time(view.jd, format="jd", scale="tdb").isot[:16].replace("T", "  ")
            + " TDB"
        )
        self.scale.setText(distance(10**view.zoom))
        self.slider.blockSignals(True)
        self.slider.setValue(round(4000 * (MAX - view.zoom) / (MAX - MIN)))
        self.slider.blockSignals(False)
        for b, (_, r) in zip(self.steps, PRESETS):
            b.setChecked(bool(abs(view.zoom - np.log10(r)) < 0.01))

    def closeEvent(self, e):
        self.space.tick.stop()
        self.space.touring = False
        self.space.playing = False
        self.refresh()
        super().closeEvent(e)


def start():
    a = app()
    win = Universe()
    win.show()
    return a.exec()
