"""Live outer Solar System search and independent-night evidence."""

import sys

import numpy as np
import pyqtgraph as pg
from PySide6 import QtWidgets as W
from PySide6.QtCore import QProcess, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QImage, QPixmap

from . import autonomy as a
from . import distant_worker as worker
from . import sky_planner
from .desktop import btn, combo, hint, label, panel, plot, row
from .workspace import sheet


class OuterSky(W.QScrollArea):
    def __init__(self):
        super().__init__()
        self.setWidgetResizable(True)
        self.job = QProcess(self)
        self.job.finished.connect(self.finished)
        self.job.errorOccurred.connect(
            lambda *_: self.notice.setText("Worker failed to start")
        )
        self.summary = label("", "value")
        self.toggle = btn("Resume patrol", self.switch)
        self.run = btn("Scan next field", self.scan, True)
        self.notice = label("", "muted")
        self.notice.setWordWrap(True)
        self.map = plot()
        self.map.setLabel("bottom", "Right ascension", units="°")
        self.map.setLabel("left", "Declination", units="°")
        self.map.getViewBox().invertX(True)
        self.map.setMinimumHeight(190)
        self.map.setMaximumHeight(245)
        self.curve = plot()
        self.curve.setMinimumHeight(190)
        self.curve.setMaximumHeight(245)
        self.curve.setLabel("bottom", "Days from first image")
        self.curve.setLabel("left", "Offset", units="arcsec")
        self.fields = combo([])
        self.fields.currentIndexChanged.connect(self.select)
        self.fields.setMinimumWidth(260)
        self.info = label("", "value")
        self.info.setWordWrap(True)
        self.tracks = combo([])
        self.tracks.currentIndexChanged.connect(self.show_track)
        self.evidence = label("", "value")
        self.evidence.setWordWrap(True)
        self.strip = W.QWidget()
        self.tiles = W.QHBoxLayout(self.strip)
        self.tiles.setContentsMargins(0, 0, 0, 0)
        self.strip.hide()
        self.open = btn("Open evidence JSON", self.open_evidence)
        self.setWidget(
            panel(
                row(label("Outer sky", "title"), None, self.toggle, self.run),
                sheet(
                    row(
                        label("PLANET NINE   /   ZTF PATROL", "heading"),
                        None,
                        self.summary,
                    ),
                    self.notice,
                    row(
                        panel(
                            label("FIELD CENTRES    /    ICRS", "heading"),
                            self.map,
                            hint(
                                "Grey marks planned fields. Mint marks searched fields. Amber marks tracks for review."
                            ),
                        ),
                        panel(
                            label("PREDICTED MOTION    /    EAST & NORTH", "heading"),
                            self.curve,
                            hint(
                                "Blue shows east and mint shows north. Open circles mark the two withheld nights."
                            ),
                        ),
                    ),
                ),
                sheet(
                    row(
                        label("ARCHIVE EVIDENCE", "heading"),
                        None,
                        self.fields,
                        self.open,
                    ),
                    self.info,
                    self.tracks,
                    self.evidence,
                    self.strip,
                    hint(
                        "Trial distances describe paths tested. A track needs independent imaging, catalogue checks and an orbit fit. Recovery uses simulated sources added to copies of the field."
                    ),
                ),
                None,
                margin=20,
                gap=12,
            )
        )
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.entries = None

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh()
        self.timer.start(5000)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def switch(self):
        a.put(distant_enabled=not a.get("distant_enabled", False))
        self.refresh()

    def scan(self):
        if self.job.state() == QProcess.NotRunning:
            self.run.setEnabled(False)
            self.job.start(sys.executable, ["-m", "kepler.distant_worker", "tick"])

    def finished(self, *_):
        self.refresh()
        err = bytes(self.job.readAllStandardError()).decode(errors="replace")
        self.job.readAllStandardOutput()
        if self.job.exitCode() and err:
            self.notice.setText(err[-220:])

    def refresh(self):
        data = worker.status()
        self.toggle.setText("Pause patrol" if data["enabled"] else "Resume patrol")
        self.run.setEnabled(
            data["enabled"]
            and not data["running"]
            and self.job.state() == QProcess.NotRunning
        )
        self.summary.setText(
            f"Searched {data['completed']}   ·   Tracks {data['candidates']}   ·   200–1,000 AU"
        )
        progress = data["progress"]
        state = (
            "Running" if data["running"] else "Enabled" if data["enabled"] else "Paused"
        )
        self.notice.setText(
            f"{state}   ·   {data['planned']} planned arcs   ·   "
            + progress.get("job", "")
            + "   "
            + progress.get("message", "Ready")
        )
        if self.entries == data["fields"]:
            return
        self.entries = data["fields"]
        self.map.clear()
        coords = np.array(sky_planner.plan())
        self.map.plot(
            *coords.T,
            pen=None,
            symbol="o",
            symbolSize=7,
            symbolBrush="#425268",
            symbolPen=None,
        )
        selected = self.fields.currentData()
        self.fields.blockSignals(True)
        self.fields.clear()
        for item in sorted(
            self.entries, key=lambda r: (r["tracks"], r["created"]), reverse=True
        ):
            if item["nights"]:
                self.map.plot(
                    [item["ra"]],
                    [item["dec"]],
                    pen=None,
                    symbol="o",
                    symbolSize=10,
                    symbolBrush="#fabf60" if item["tracks"] else "#74d5bc",
                    symbolPen=None,
                )
            self.fields.addItem(
                f"{item['ra']:g}°, {item['dec']:+g}°   ·   arc {item['season'] + 1}   ·   {item['state']}",
                item["id"],
            )
        self.fields.setCurrentIndex(max(0, self.fields.findData(selected)))
        self.fields.blockSignals(False)
        self.select()

    def path(self):
        return worker.root() / (self.fields.currentData() + ".json")

    def open_evidence(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.path())))

    def select(self, *_):
        self.open.setEnabled(bool(self.fields.currentData()))
        doc = worker.read(self.path()) if self.fields.currentData() else {}
        self.doc = doc
        result = doc.get("result", {})
        self.strip.hide()
        self.tracks.clear()
        self.tracks.setVisible(bool(result.get("tracks") or result.get("rejected")))
        if not result:
            self.info.setText(doc.get("message", "Waiting for the first field."))
            self.curve.clear()
            self.evidence.clear()
            return
        from astropy.time import Time

        dates = Time(result["jd_utc"], format="jd").iso
        inj = result["injections"]
        self.info.setText(
            f"{dates[0][:10]} – {dates[-1][:10]} UTC    ·    {result['nights']} nights    ·    {result['forward']['trials']:,} paths    ·    {result['searchable_deg2'] * 3600:.2f} arcmin² of training start positions\n"
            f"{result['forward']['proposals']} training leads    ·    {result['forward']['passed']} passed both nights    ·    {result['reverse']['passed']} reverse controls passed    ·    {sum(i['recovered'] for i in inj)}/{len(inj)} injections recovered"
        )
        for i, t in enumerate(result["tracks"]):
            self.tracks.addItem(
                f"Track {i + 1}    ·    {t['trial_au']:.0f} AU trial    ·    {t['catalogue']['state']}"
            )
        for i, t in enumerate(result.get("rejected", [])):
            self.tracks.addItem(
                f"Rejected prediction {i + 1}    ·    {t['trial_au']:.0f} AU trial    ·    failed withheld nights"
            )
        self.show_track()

    def stamps(self, obs):
        while self.tiles.count():
            self.tiles.takeAt(0).widget().deleteLater()
        for index, item in enumerate(obs):
            stamp = np.asarray(item["stamp"])
            pixels = np.ascontiguousarray(
                np.flipud((stamp + 3) * 25).clip(0, 255), dtype=np.uint8
            )
            image = QImage(pixels.data, 9, 9, 9, QImage.Format_Grayscale8)
            box = label("")
            box.setPixmap(QPixmap.fromImage(image).scaled(63, 63))
            box.setToolTip(
                "Filtered residual at the predicted pixel. Black to white spans −3 to +7.2 noise units."
            )
            text = ("Test" if item["held"] else "Fit") + f" {index + 1}"
            self.tiles.addWidget(
                panel(label(text, "value" if item["held"] else "muted"), box)
            )
        self.strip.show()

    def show_track(self, *_):
        from astropy.coordinates import SkyCoord

        from .distant import ARCSEC, reflex

        self.curve.clear()
        result = self.doc.get("result", {})
        if not result:
            return
        jd = np.asarray(result["jd_utc"])
        i = self.tracks.currentIndex()
        if i < 0:
            origin = SkyCoord(self.doc["ra"], self.doc["dec"], unit="deg")
            offsets = reflex(origin, jd) * ARCSEC / 500
            self.evidence.setText(
                "No surviving track. Plot shows a 500 AU reference path with zero intrinsic drift."
            )
        else:
            t = (result["tracks"] + result.get("rejected", []))[i]
            obs = t["observations"]
            self.stamps(obs)
            sky = SkyCoord(
                [o["ra_deg"] for o in obs], [o["dec_deg"] for o in obs], unit="deg"
            )
            offsets = np.array([c.arcsec for c in sky[0].spherical_offsets_to(sky)]).T
            scores = "  /  ".join(
                "masked" if o["score"] is None else f"{o['score']:.1f}"
                for o in obs[-2:]
            )
            self.evidence.setText(
                f"Predicted start {sky[0].ra.deg:.6f}°, {sky[0].dec.deg:+.6f}°    ·    Training score {t['train_score']:.1f}    ·    Test nights {scores}    ·    {len(t.get('season_checks', []))} seasonal links"
            )
        for axis, color in zip(offsets.T, ["#91bdf9", "#74d5bc"]):
            self.curve.plot(jd - jd[0], axis, pen=pg.mkPen(color, width=2))
            for part, fill in [(slice(None, -2), color), (slice(-2, None), None)]:
                self.curve.plot(
                    (jd - jd[0])[part],
                    axis[part],
                    pen=None,
                    symbol="o",
                    symbolSize=8,
                    symbolPen=color,
                    symbolBrush=fill,
                )
