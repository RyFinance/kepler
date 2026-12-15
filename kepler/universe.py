"""Zoom continuously between geometric ephemerides, catalogue stars and a schematic disk."""

from time import monotonic

import numpy as np
from astropy.time import Time
from PySide6 import QtWidgets as W
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QKeySequence,
    QPainter,
    QPen,
    QShortcut,
)

from . import cosmos as c
from . import scene
from .desktop import btn, combo, label, panel, row
from .view import BLUE, MINT, line, text

PRESETS = [
    ("Inner planets", 2.05),
    ("Solar System", 36.0),
    ("Oort cloud", 125000.0),
    ("Nearby stars", 18 * c.LY),
    ("Milky Way", 63000 * c.LY),
]
MIN = -2.0
MAX = np.log10(145000 * c.LY)
BG = "#070b12"


def distance(au):
    if au < 0.01:
        return f"{au * 149597870.7:,.0f} km"
    if au >= 0.15 * c.LY:
        ly = au / c.LY
        return f"{ly:,.0f} ly" if ly >= 100 else f"{ly:.2f} ly"
    return f"{au:,.0f} au" if au >= 100 else f"{au:.3g} au"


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
        self.tilt = 54.0
        self.turn = -35.0
        self.labels = self.paths = True
        self.playing = False
        self.touring = False
        self.speed = 8
        self.start = None
        self.selected_index = None
        self.hits = []
        self.small_body = None
        self.star_data = c.stars()
        self.set_time(Time.now().tdb.jd)
        self.tick = QTimer(self)
        self.tick.setInterval(30)
        self.tick.timeout.connect(self.step)
        self.last = monotonic()
        self.follow = None

    def set_time(self, jd):
        self.jd = float(np.clip(jd, 2415021.0, 2488069.0))
        if self.jd != jd:
            self.playing = False
        if self.small_body:
            from .atlas import orbit

            geo = orbit(self.small_body["catalogue"], self.jd)
            self.body_pos = c.ECL.T @ geo["position_au"]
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
            start, azimuth, tilt = self.departure
            self.tilt = tilt + (32 - tilt) * c.smooth((self.zoom - max(start, 7)) / 2)
            self.turn = azimuth + 14 * (self.zoom - start)
            if self.follow is not None and 10**self.zoom > 2 * max(
                scene.ORBIT_RADII[self.follow], 0.01
            ):
                self.follow = None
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
                self.follow = None
                self.zoom = self.target = np.log10(PRESETS[0][1])
                self.turn, self.tilt = -35.0, 54.0
            self.departure = (self.zoom, self.turn, self.tilt)
            self.touring = True
            self.motion()
        self.changed.emit()

    def jump(self, radius):
        self.follow = None
        self.pan[:] = 0
        self.selected_index = None
        self.selected.emit("")
        self.tilt = 54.0 if radius < 100 else 32.0
        self.turn = -35.0 if radius < 100 else 19.0
        self.zoom_to(np.log10(radius))

    def zoom_to(self, z, immediate=False):
        self.touring = False
        minimum = (
            MIN if self.follow is None else np.log10(1.12 * scene.RADII[self.follow])
        )
        self.target = float(np.clip(z, minimum, MAX))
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
        if self.touring:
            self.touring = False
            self.changed.emit()
        dx, dy = (event.position() - self.prev).toTuple()
        self.prev = event.position()
        if event.buttons() & Qt.RightButton or event.modifiers() & Qt.ShiftModifier:
            self.pan += np.array([dx, dy])
        else:
            self.turn += dx * 0.35
            self.tilt = float(np.clip(self.tilt + dy * 0.32, -180, 180))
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
        self.update()

    def paintEvent(self, event):
        q = QPainter(self)
        try:
            self.render_scene(q)
        finally:
            q.end()

    def focus(self, index):
        """Track a moving planet, down to a few true radii."""
        self.follow = index
        self.pan[:] = 0
        self.touring = False
        self.selected_index = index
        self.selected.emit("")
        if index:
            direction = -(c.ECL @ self.pos[index])
            self.turn = np.degrees(np.arctan2(direction[0], direction[1])) + 32
            self.tilt = 48.0
        else:
            self.turn, self.tilt = 0.0, 40.0
        self.zoom_to(
            np.log10(scene.RADII[index] * (3.45 if index == 6 else 1.84)), True
        )

    def mouseDoubleClickEvent(self, event):
        if self.hits:
            p = np.array(event.position().toTuple())
            spot, name, info, index = min(
                self.hits, key=lambda hit: np.linalg.norm(hit[0] - p)
            )
            if index is not None and np.linalg.norm(spot - p) < 40:
                self.start = None
                if index == 0 and self.zoom > 2:
                    self.jump(36.0)
                else:
                    self.focus(index)

    def render_scene(self, q):
        q.fillRect(self.rect(), QColor(BG))
        q.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        radius = 10**self.zoom
        focus = c.smooth((np.log10(radius / c.LY) - 3.8) / 0.95)
        target = c.GAL[0] * (c.CENTER * focus)
        if self.follow is not None:
            orbit = scene.ORBIT_RADII[self.follow]
            t = c.smooth((radius / max(orbit, 0.01) - 0.32) / 1.6)
            target = target + self.pos[self.follow] * (1 - t)
        cam = scene.Camera(w, h, radius, self.turn, self.tilt, target, self.pan)
        self.hits = []
        self.boxes = []

        def tag(xy, name, color, offset=11):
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
                    or y < 35
                    or y > h - 35
                    or any(rect.intersects(b) for b in self.boxes)
                ):
                    continue
                self.boxes.append(rect)
                q.fillRect(rect, QColor(5, 9, 14, 180))
                text(q, x, y, name, color, 12)
                break

        clouds, stars = scene.catalogue(cam, self.star_data)
        lines, bodies, labels = scene.solar(cam, self, self.paths)
        asteroid = None
        if self.small_body and 0.04 < self.body_extent / radius < 8:
            if self.paths:
                lines.append(scene.paths(cam.camera(self.body_path), [88, 218, 179]))
            pos = cam.camera(self.body_pos)
            if cam.visible(pos):
                asteroid = cam.pixel(pos)
                clouds.append(np.array([np.r_[pos, 116, 255, 210, 5.0]]))
        rings = []
        core = None
        if radius > 500 * c.LY:
            volume, core = scene.volume(cam, self.start is not None)
            clouds.append(volume)
        if 145 < radius < 6 * c.LY and self.paths:
            for au, title in [
                (c.LY / 365.25, "1 light-day"),
                (7 * c.LY / 365.25, "7 light-days"),
                (2000, "2,000 au"),
                (5000, "5,000 au"),
                (10000, "10,000 au"),
                (100000, "100,000 au"),
            ]:
                if 0.04 < au / radius < 1.28:
                    grid = cam.camera((scene.shells() @ c.GAL) * au)
                    col = [36, 61, 84] if au < 2000 else [45, 84, 107]
                    lines.append(scene.paths(grid, col))
                    points = cam.pixel(grid).reshape(-1, 2)
                    rings.append((points[np.argmax(points[:, 0])], title))
        q.drawImage(0, 0, scene.render(cam, clouds, lines, bodies))
        if core is not None and cam.visible(core):
            pt = cam.pixel(core)
            tag(pt, "Galactic centre", "#ffe3be", 21)
            self.hits.append(
                (pt, "Galactic centre", "8 kpc from Sun • schematic", None)
            )
        for pt, title in rings:
            tag(pt, title, BLUE, 5)

        def identify(entries, offset):
            for point, size, i, depth in sorted(entries, key=lambda entry: entry[-1]):
                spot = offset + point
                name = c.NAMES[i]
                info = (
                    distance(np.linalg.norm(self.pos[i])) + " from Sun"
                    if i
                    else "Heliocentric origin"
                )
                self.hits.append((spot, name, info, i))
                if i == 0 and radius > 200 * c.LY:
                    q.setBrush(Qt.NoBrush)
                    q.setPen(QPen(QColor(MINT), 1.6))
                    q.drawEllipse(QPointF(*spot), 11, 11)
                if size < 65 and (i == 0 or size > 2):
                    tag(
                        spot,
                        "Solar System" if i == 0 and radius > 120 else name,
                        c.COLORS[i],
                        max(11, size + 6),
                    )

        if asteroid is not None:
            name = self.small_body["catalogue"]["object"]["fullname"].strip()
            tag(asteroid, name, MINT, 14)
            self.hits.append(
                (
                    asteroid,
                    name,
                    distance(np.linalg.norm(self.body_pos)) + " from Sun",
                    None,
                )
            )
        identify(labels, np.zeros(2))
        for pt, name, dist in stars:
            if len(self.boxes) < 22 and np.linalg.norm(pt - cam.center) > 30:
                tag(pt, name, "#bacada", 7)
            self.hits.append((pt, name, distance(dist) + " • HYG v4", None))
        if 14 < radius < 110 and w > 925 and h > 495:
            side = int(min(300, h * 0.38, w * 0.236))
            anchor = np.array([w - side - 22.0, 49.0])
            rect = QRectF(anchor[0] - 1, 14, side + 2, side + 36)
            q.setBrush(QColor(9, 16, 25))
            q.setPen(QPen(QColor("#243242"), 1))
            q.drawRect(rect)
            text(q, anchor[0] + 10, 36, "INNER SYSTEM   /   2 au radius", MINT, 11)
            small = scene.Camera(
                side, side, 2.0, self.turn, self.tilt, np.zeros(3), np.zeros(2)
            )
            paths, objects, names = scene.solar(small, self, self.paths, True)
            q.drawImage(QPointF(*anchor), scene.render(small, [], paths, objects))
            identify(names, anchor)
        if radius < 150:
            title = "INNER PLANETS" if radius < 5 else "SOLAR SYSTEM"
            note = "Astropy ephemeris   /   enlarged bodies   /   schematic surfaces"
            if self.follow is not None and radius < max(
                0.01, scene.ORBIT_RADII[self.follow] * 0.32
            ):
                title = c.NAMES[self.follow].upper() + "   /   TRACKING"
                note = "Illustrative surface   /   drag to orbit"
        elif radius < 2.4 * c.LY:
            title = "OUTER SOLAR SYSTEM"
            note = "Oort cloud   /   estimated radial bounds"
            text(q, 22, 85, "Inner edge    2,000–5,000 au", BLUE)
            text(q, 22, 104, "Outer edge   10,000–100,000 au", BLUE)
        elif radius < 500 * c.LY:
            title = "SOLAR NEIGHBOURHOOD"
            note = "HYG v4   /   3D catalogue positions   /   static stars"
        else:
            title = "MILKY WAY"
            note = "Illustrative 3D density   /   Solar System at 8 kpc"
        q.fillRect(
            QRectF(12, 9, min(w - 24, max(310, len(note) * 6.8)), 57),
            QColor(7, 11, 18, 185),
        )
        text(q, 22, 32, title + "   ·   3D", MINT, 15)
        text(q, 22, 53, note)
        text(
            q,
            22,
            h - 49,
            f"Azimuth  {self.turn % 360:05.1f}°     Tilt  {self.tilt:+05.1f}°",
            BLUE,
        )
        text(
            q,
            22,
            h - 21,
            "Drag to orbit    ·    Shift-drag to pan    ·    Scroll to zoom    ·    Double-click a planet to follow",
        )
        raw = 140 * radius * scene.DIST / cam.focal
        unit = c.LY if raw > 0.1 * c.LY else 1.0
        base = 10 ** np.floor(np.log10(raw / unit))
        length = (
            max(a for a in [1, 2, 5] if a <= raw / unit / base + 1e-9) * base * unit
        )
        x0 = w - 24 - length * cam.focal / (radius * scene.DIST)
        line(q, (x0, h - 23), (w - 24, h - 23), BLUE, 1.2)
        for x in [x0, w - 24]:
            line(q, (x, h - 27), (x, h - 19), BLUE)
        text(q, x0 - 5, h - 34, distance(length), BLUE)


class Universe(W.QWidget):
    def __init__(self, host=None):
        super().__init__()
        self.host = host
        self.resize(1400, 890)
        self.setWindowTitle("Kepler   /   3D Atlas")
        self.space = Space()
        self.steps = []
        for i, (name, radius) in enumerate(PRESETS):
            b = btn(name, lambda value=radius: self.space.jump(value))
            b.setCheckable(True)
            self.steps.append(b)
            QShortcut(
                QKeySequence(str(i + 1)),
                self,
                activated=b.click,
                context=Qt.WidgetWithChildrenShortcut,
            )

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
        self.tour.setMinimumWidth(self.tour.sizeHint().width())
        self.speed = combo(["−30 d/s", "−1 d/s", "1 d/s", "8 d/s", "30 d/s", "90 d/s"])
        self.speed.setCurrentIndex(3)
        self.speed.currentIndexChanged.connect(self.change_speed)
        self.follow_box = combo(["Focus body…"] + c.NAMES)
        self.follow_box.activated.connect(
            lambda n: self.space.focus(n - 1) if n else self.home()
        )
        self.description = label("")
        self.description.setMinimumWidth(140)
        self.description.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Preferred)
        self.description.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.space.selected.connect(self.description.setText)
        self.space.changed.connect(self.refresh)
        self.paths = option("Orbits", "paths")
        self.labels = option("Labels", "labels")
        self.body_info = label("", "value")
        self.body_info.setWordWrap(True)
        self.body_info.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Preferred)
        self.body_tools = row(
            self.body_info,
            btn("At epoch", lambda: self.overlay(self.space.small_body)),
            btn(
                "Orbit details", lambda: self.host.orbit_details(self.space.small_body)
            ),
            btn("Remove", self.remove_body),
        )
        self.body_tools.hide()
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(
            panel(
                row(
                    *self.steps,
                    None,
                    *([btn("JPL orbit…", host.orbit)] if host else []),
                    self.paths,
                    self.labels,
                    btn("Reset", self.home),
                ),
                self.body_tools,
                self.space,
                row(
                    self.play,
                    self.speed,
                    btn("Now", self.now),
                    self.timestamp,
                    self.tour,
                    self.follow_box,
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
            QShortcut(
                QKeySequence(key),
                self,
                activated=fn,
                context=Qt.WidgetWithChildrenShortcut,
            )
        self.apply_preferences()
        self.refresh()

    def apply_preferences(self):
        if self.host:
            pref = self.host.settings
            self.labels.setChecked(pref.value("atlasLabels", True, type=bool))
            self.paths.setChecked(pref.value("atlasPaths", True, type=bool))
            self.speed.setCurrentIndex(pref.value("speed", 3, type=int))

    def overlay(self, data):
        v = self.space
        v.small_body = data
        geo = data["geometry"]
        v.body_path = np.asarray(geo["path_au"]) @ c.ECL
        v.body_extent = np.linalg.norm(v.body_path, axis=1).max()
        v.playing = False
        epoch = geo["epoch_jd_tdb"]
        v.set_time(epoch)
        radius = max(2.2, 1.32 * v.body_extent)
        v.jump(radius)
        v.zoom_to(np.log10(radius), True)
        self.paths.setChecked(True)
        self.body_tools.show()
        name = data["catalogue"]["object"]["fullname"].strip()
        self.body_info.setText(
            f"{name}   /   JPL  ·  two-body approximation   /   elements at JD {epoch:.2f} TDB"
            + ("   ·   display time clipped" if v.jd != epoch else "")
        )
        self.refresh()

    def remove_body(self):
        self.space.small_body = None
        self.body_tools.hide()
        self.description.clear()
        self.space.update()

    def hideEvent(self, event):
        self.space.tick.stop()
        self.space.touring = False
        self.space.playing = False
        self.space.target = self.space.zoom
        self.refresh()
        super().hideEvent(event)

    def zoom(self, val):
        self.space.zoom_to(MAX - (MAX - self.minimum()) * val / 4000, True)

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

    def minimum(self):
        return (
            MIN
            if self.space.follow is None
            else np.log10(1.12 * scene.RADII[self.space.follow])
        )

    def refresh(self):
        self.follow_box.setCurrentIndex(
            0 if self.space.follow is None else self.space.follow + 1
        )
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
        self.slider.setValue(round(4000 * (MAX - view.zoom) / (MAX - self.minimum())))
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
    from .desktop import start as launch

    return launch("3D Atlas")
