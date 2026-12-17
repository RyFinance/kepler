"""Desktop control and evidence browser for the local survey."""

import json
import sys
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6 import QtWidgets as W
from PySide6.QtCore import QProcess, QTimer

from . import autonomy, local_models
from .desktop import btn, combo, hint, label, panel, plot, row, scroll
from .workspace import sheet


class Models(W.QDialog):
    def __init__(self, host, rid):
        super().__init__(host)
        self.setWindowTitle("Local models")
        self.resize(620, 420)
        self.role = combo(["Reasoning", "Vision"])
        self.port = W.QSpinBox()
        self.port.setRange(1, 65535)
        self.name = combo([])
        self.name.setEditable(True)
        self.name.setMinimumWidth(200)
        self.rid = rid
        self.output = W.QPlainTextEdit()
        self.output.setReadOnly(True)
        self.proc = QProcess(self)
        self.proc.finished.connect(self.finished)
        self.role.currentIndexChanged.connect(self.load)
        self.load()
        self.check = btn("List models", lambda: self.ask(False))
        self.review = btn("Review selected transit", lambda: self.ask(True), True)
        self.review.setEnabled(bool(rid))
        layout = W.QVBoxLayout(self)
        layout.addWidget(label("Local model connections", "title"))
        layout.addWidget(
            hint(
                "Use a local OpenAI-compatible server. The scanner runs without AI. Only Review sends measurements to the selected service. Vision also receives a folded plot. Advice cannot change the search."
            )
        )
        layout.addWidget(row(self.role, label("127.0.0.1"), self.port, self.check))
        layout.addWidget(
            row(label("Model ID"), self.name, btn("Save profile", self.save))
        )
        layout.addWidget(self.output)
        layout.addWidget(row(self.review, None, btn("Close", self.accept)))

    def load(self):
        conf = local_models.profile(self.role.currentText().lower())
        self.port.setValue(conf["port"])
        self.name.clear()
        self.name.setEditText(conf["model"])
        self.output.setPlainText("Choose a local model or leave the profile empty.")

    def save(self):
        local_models.configure(
            self.role.currentText().lower(), self.port.value(), self.name.currentText()
        )
        self.output.setPlainText("Saved locally.")

    def ask(self, review):
        self.save()
        self.output.setPlainText("Waiting for localhost…")
        for w in [self.role, self.name, self.port, self.review, self.check]:
            w.setEnabled(False)
        self.proc.start(
            sys.executable,
            ["-m", "kepler.cli", "local", self.role.currentText().lower()]
            + ([self.rid] if review else []),
        )

    def finished(self, code, *_):
        for w in [self.role, self.name, self.port, self.review, self.check]:
            w.setEnabled(True)
        self.review.setEnabled(bool(self.rid))
        if code:
            self.output.setPlainText(
                "Local service unavailable or incompatible. Check the port and model ID.\n"
                + bytes(self.proc.readAllStandardError()).decode()[:360]
            )
            return
        result = json.loads(bytes(self.proc.readAllStandardOutput()))
        if "models" in result:
            self.name.clear()
            self.name.addItems(result["models"])
            self.output.setPlainText(
                f"{len(result['models'])} models available. Choose one and save the profile."
            )
        else:
            self.output.setPlainText(
                "Model suggestion · " + result["model"] + "\n\n" + result["advice"]
            )


class Observatory(W.QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.items = []
        self.summary = label("", "value")
        self.message = label("", "muted")
        self.progress = W.QProgressBar()
        self.progress.setTextVisible(False)
        self.go = btn("Resume", lambda: self.control("start"), True)
        self.stop = btn("Pause", lambda: self.control("pause"))
        self.retry = btn("Retry errors", lambda: self.control("retry"))
        self.mode = combo(
            [
                "All targets",
                "Planet review",
                "Unmatched peaks",
                "Stellar bursts",
                "Errors",
            ]
        )
        self.find = W.QLineEdit()
        self.find.setPlaceholderText("Find TIC…")
        self.table = W.QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["Sector", "TIC", "pc", "State", "Period (d)", "S/N", "Screen"]
        )
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(W.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(W.QAbstractItemView.SingleSelection)
        for i, w in enumerate([66, 109, 68, 80, 95, 61, 120]):
            self.table.setColumnWidth(i, w)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self.detail)
        self.find.textChanged.connect(self.filter)
        self.mode.currentIndexChanged.connect(self.filter)
        self.title = label("", "title")
        self.explain = hint("")
        self.stats = hint("")
        self.image = plot()
        self.image.hideAxis("left")
        self.image.hideAxis("bottom")
        self.image.setAspectLocked()
        self.image.setFixedHeight(196)
        self.image.setMouseEnabled(x=False, y=False)
        self.transit = btn("Inspect transit", lambda: self.open("transit"), True)
        self.stellar = btn("Flares", lambda: self.open("stellar"))
        self.second = btn("Second fit", lambda: self.open("followup"))
        self.pixels = hint("")
        box = sheet(
            label("TARGET EVIDENCE", "heading"),
            self.title,
            self.stats,
            self.explain,
            row(self.transit, self.stellar, self.second),
            self.image,
            self.pixels,
            None,
        )
        box.setMinimumWidth(324)
        split = W.QSplitter()
        split.addWidget(
            panel(
                row(
                    label("NEAREST FIRST   /   EACH SECTOR", "heading"),
                    None,
                    self.find,
                    self.mode,
                ),
                self.table,
            )
        )
        split.addWidget(scroll(box))
        split.setSizes([870, 410])
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 14)
        layout.addWidget(
            row(
                label("Nearby search", "title"),
                self.summary,
                None,
                btn("Local models", self.models),
                self.retry,
                self.stop,
                self.go,
            )
        )
        layout.addWidget(self.progress)
        layout.addWidget(self.message)
        self.fields = label("", "value")
        layout.addWidget(self.fields)
        self.notice = label("", "value")
        layout.addWidget(self.notice)
        layout.addWidget(split, 1)
        scheduled = (
            Path.home() / "Library/LaunchAgents/org.keplerresearch.survey.plist"
        ).exists()
        layout.addWidget(
            hint(
                ("Automatic restart  ·  " if scheduled else "Manual restart  ·  ")
                + "Continuous  ·  Background search  ·  Rests at 25% battery  ·  TESS G09004  ·  All target fields  ·  Unknown distances last"
            )
        )
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.refresh)
        self.poll.start(3000)
        self.refresh(True)

    def control(self, action):
        autonomy.command(action)
        self.refresh(True)

    def selected(self):
        idx = self.table.currentRow()
        return self.visible[idx] if 0 <= idx < len(self.visible) else {}

    def models(self):
        d = Models(self, self.selected().get("result", {}).get("transit"))
        d.exec()
        if d.proc.state() != QProcess.NotRunning:
            d.proc.kill()
            d.proc.waitForFinished(1000)
        d.deleteLater()

    def open(self, key):
        target = self.selected()
        self.host.navigate("Research")
        self.host.find.clear()
        self.host.catalogue(f"tic-{target['tic']}-s{target['sector']}")
        self.host.open_run(target["result"][key])

    def showEvent(self, e):
        super().showEvent(e)
        self.refresh(True)

    def refresh(self, force=False):
        if not force and not self.isVisible():
            return
        st = autonomy.status(True)
        busy = st["active"]
        enabled = st["enabled"]
        state = (
            ("Scanning" if busy else "Enabled")
            if enabled
            else ("Pausing" if busy else "Paused")
        )
        total = len(st["entries"])
        done = st["counts"].get("done", 0)
        self.summary.setText(
            f"{state}   ·   {done} / {total} complete   ·   {st['review']} for planet review"
        )
        self.progress.setRange(0, max(1, total))
        self.progress.setValue(done)
        self.go.setEnabled(not busy)
        self.go.setText("Scan now" if enabled else "Resume")
        self.stop.setEnabled(enabled)
        self.retry.setVisible(bool(st["counts"].get("error")))
        self.message.setText(st["message"][:140])
        count = sum("image" in x["result"] for x in st["entries"])
        misses = sum(x["result"].get("unmatched", 0) for x in st["entries"])
        self.fields.setText(
            f"Star fields   {count} / {total}   ·   {misses} unmatched   ·   "
            + autonomy.get("field_status", "Waiting for pixel worker")
        )
        latest = autonomy.get("latest-alert", "")
        self.notice.setVisible(bool(latest))
        self.notice.setText("Latest lead   ·   " + latest)
        if force or st["entries"] != self.items:
            self.items = st["entries"]
            self.filter()

    def filter(self):
        seq = self.selected().get("seq") if hasattr(self, "visible") else None
        self.visible = []
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        for t in self.items:
            r = t["result"]
            if (
                self.find.text().strip() not in str(t["tic"])
                or not [
                    True,
                    r.get("review"),
                    r.get("unmatched"),
                    r.get("bursts"),
                    t["error"],
                ][self.mode.currentIndex()]
            ):
                continue
            idx = len(self.visible)
            self.visible.append(t)
            self.table.insertRow(idx)
            stage = (
                "Review"
                if r.get("review")
                else "Catalog"
                if r.get("matches")
                else "Filtered"
                if r.get("reasons")
                else "—"
            )
            if r.get("unmatched"):
                stage += " • field"
            for j, v in enumerate(
                [
                    t["sector"],
                    t["tic"],
                    f"{t['pc']:.2f}" if t["pc"] else "—",
                    t["state"].title(),
                    f"{r['period']:.5f}" if "period" in r else "—",
                    f"{r['score']:.1f}" if "score" in r else "—",
                    stage,
                ]
            ):
                item = W.QTableWidgetItem(str(v))
                if r.get("review") or r.get("unmatched"):
                    item.setForeground(pg.mkColor("#74d5bc"))
                self.table.setItem(idx, j, item)
        self.table.blockSignals(False)
        if self.visible:
            self.table.selectRow(
                next((i for i, t in enumerate(self.visible) if t["seq"] == seq), 0)
            )
        self.detail()

    def detail(self):
        t = self.selected()
        r = t.get("result", {})
        self.title.setText(f"TIC {t['tic']}" if t else "No matching targets")
        self.stats.setText(
            (
                f"Depth {r['depth'] * 100:.3f}%   ·   {r['dips']} supported dips\n"
                if "period" in r
                else ""
            )
            + ("Flares to check   " + str(r["bursts"]) if "bursts" in r else "")
        )
        info = []
        if t:
            if t["error"]:
                info.append(t["error"])
            if "review" in r:
                info.append(
                    "Passed both fits. Needs independent verification."
                    if r["review"]
                    else "Screened out • " + " · ".join(r["reasons"])
                )
            info.append(
                "NASA archive at queue creation\n"
                + (
                    ", ".join(name for name, p in t["known"])
                    or "No TIC match in planet or TOI tables. Novelty unverified."
                )
            )
        self.explain.setText("\n\n".join(info))
        for btn_, k in [
            (self.transit, "transit"),
            (self.stellar, "stellar"),
            (self.second, "followup"),
        ]:
            btn_.setEnabled(k in r)
        self.image.clear()
        self.image.setVisible("image" in r)
        if "image" in r:
            field = r["image"]
            a = np.asarray(field["stack"])
            im = pg.ImageItem(
                np.arcsinh(a.T / max(np.median(abs(a)), 0.01)), axisOrder="col-major"
            )
            im.setColorMap(pg.colormap.get("viridis"))
            self.image.addItem(im)
            lines = []
            for p in field["peaks"]:
                self.image.plot(
                    [p["x"] + 0.5],
                    [p["y"] + 0.5],
                    pen=None,
                    symbol="o",
                    symbolSize=14,
                    symbolBrush=None,
                    symbolPen="#ff8161" if p["unmatched"] else "w",
                )
                lines.append(
                    f"{p['ra']:.5f}°, {p['dec']:+.5f}°   ·   {p['offset']:.2f} px"
                )
            self.image.autoRange()
            self.pixels.setText(
                f"Gaia DR3   ·   {len(lines)} persistent peaks   ·   {r['unmatched']} unmatched\n"
                + "\n".join(lines)
                + "\nOffsets to nearest catalogue source. Red circles need follow-up. Blends and artifacts remain possible."
            )
        else:
            self.pixels.setText(
                (
                    "Pixel comparison queued."
                    if not r.get("pixel_error")
                    else "Field check interrupted · " + r["pixel_error"]
                )
                if t
                else ""
            )
