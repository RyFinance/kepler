"""Qt desktop client. Computation runs in a separate CLI process."""

import json
import sys

import numpy as np
import pyqtgraph as pg
from PySide6 import QtWidgets as W
from PySide6.QtCore import QProcess, QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QColor

from . import lab
from . import store as s
from .view import BLUE, GOLD, INK, MINT, View

STYLE = """
QMainWindow,QWidget {background:#12171e;color:#d6dfe8;font-size:13px}
QMainWindow::separator {background:#303843;width:1px;height:1px}
QDockWidget {font-size:12px;color:#adb9c6}
QDockWidget::title {background:#1a2029;padding:7px;border-bottom:1px solid #2a333d}
QPushButton,QComboBox,QLineEdit,QSpinBox {background:#1e2731;border:1px solid #37414c;padding:5px 9px}
QPushButton:hover,QComboBox:hover{background:#2c3947;border-color:#55687a}
QPushButton:checked {color:#78d8c6;border-color:#367469;background:#15302f}
QPushButton:disabled {color:#576370}
QPushButton#primary {color:#0a211f;background:#74d5bc;font-weight:bold;border-color:#74d5bc}
QPushButton#primary:hover {background:#a4eddb}
QListWidget,QPlainTextEdit,QTextBrowser,QTreeWidget {background:#10151b;border:0;outline:0}
QListWidget::item,QTreeWidget::item {padding:6px 5px}
QListWidget::item:selected,QTreeWidget::item:selected{background:#1d393c;color:#8de1d1}
QLabel#heading{font-size:11px;font-weight:600;letter-spacing:1.1px;color:#8c9ba9;padding:5px}
QLabel#value {font-family:Menlo;color:#91bdf9;font-size:12px}
QLabel#brand {font-size:16px;font-weight:bold;letter-spacing:3px;color:#eef4fa;padding:0 14px 0 4px}
QScrollArea {border:none}
QToolTip {background:#1b242e;color:#eee}
QTabWidget::pane{border:0}
QTabBar::tab {background:#171e27;padding:7px 10px;color:#93a5b5}
QTabBar::tab:selected{color:#75d5be;border-bottom:1px solid #75d5be}
QStatusBar {background:#171e26;color:#93acb9}
QSlider::groove:horizontal{height:3px;background:#364451}
QSlider::handle:horizontal{background:#71d4ba;width:9px;margin:-5px 0}
QToolBar {border:0;border-bottom:1px solid #313b47;spacing:6px;padding:5px;background:#141a21}
"""


def label(txt, kind=""):
    w = W.QLabel(txt)
    w.setObjectName(kind)
    w.setTextFormat(Qt.PlainText)
    return w


def btn(txt, func, primary=False):
    w = W.QPushButton(txt)
    w.clicked.connect(lambda _: func())
    if primary:
        w.setObjectName("primary")
    return w


def panel(*items, h=False, gap=5, margin=6):
    w = W.QWidget()
    layout = (W.QHBoxLayout if h else W.QVBoxLayout)(w)
    layout.setContentsMargins(margin, margin, margin, margin)
    layout.setSpacing(gap)
    for item in items:
        if item is None:
            layout.addStretch()
        else:
            layout.addWidget(item)
    return w


def row(*items):
    return panel(*items, h=True)


def combo(items):
    w = W.QComboBox()
    w.addItems(items)
    return w


def plot():
    g = pg.PlotWidget(background=INK)
    g.showGrid(x=True, y=True, alpha=0.15)
    g.setMenuEnabled(False)
    g.setMinimumSize(170, 84)
    g.hideButtons()
    g.getAxis("left").setWidth(70)
    for key in ("bottom", "left"):
        ax = g.getAxis(key)
        ax.setTextPen("#8a9dab")
        ax.setPen("#36424f")
        ax.enableAutoSIPrefix(False)
    return g


def item(w, title, id, tooltip=""):
    a = W.QListWidgetItem(title)
    a.setData(Qt.UserRole, id)
    a.setToolTip(tooltip or title)
    w.addItem(a)
    return a


def scroll(widget):
    w = W.QScrollArea()
    w.setWidget(widget)
    w.setWidgetResizable(True)
    return w


def clear(layout):
    while layout.count():
        w = layout.takeAt(0).widget()
        if w:
            w.deleteLater()


class Workstation(W.QMainWindow):
    def __init__(self):
        super().__init__()
        self.resize(1440, 940)
        self.setWindowTitle("Kepler   /   Research workstation")
        self.settings = QSettings("KeplerResearch", "Desktop")
        self.setDockOptions(
            W.QMainWindow.AllowNestedDocks
            | W.QMainWindow.AllowTabbedDocks
            | W.QMainWindow.AnimatedDocks
        )
        self.doc = None
        self.proc = None
        self.commands = {}
        self.docks = []
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.advance)
        self.menu = self.menuBar().addMenu("Workspace")
        self.target = label("Select a target")
        self.target.setStyleSheet("font-size:15px;font-weight:600")
        self.engine = combo(["Parallax", "Transit", "Track", "Anomaly"])
        self.engine.currentIndexChanged.connect(self.parameters)
        self.engine.activated.connect(lambda _: self.tabs.setCurrentIndex(1))
        self.runbtn = btn("▶   Run analysis", self.run, True)
        self.stop = btn("Stop", self.abort)
        self.stop.hide()
        bar = self.addToolBar("Research")
        bar.setObjectName("Research")
        bar.setMovable(False)
        space = W.QWidget()
        space.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Preferred)
        for w in [
            label("◉", "brand"),
            label("KEPLER", "brand"),
            self.engine,
            self.target,
            space,
            btn("Solar System", self.universe),
            btn("Discovery", self.discovery),
            btn("Import", self.import_data),
            btn("Export package", self.export),
            btn("⌘ K", self.palette),
            self.stop,
            self.runbtn,
        ]:
            bar.addWidget(w)
        self.msg = label("")
        self.statusBar().addPermanentWidget(self.msg)
        self.targets = W.QListWidget()
        self.targets.currentItemChanged.connect(self.select)
        self.find = W.QLineEdit()
        self.find.setPlaceholderText("Filter catalogue…")
        self.find.textChanged.connect(self.filter)
        self.history = W.QListWidget()
        self.history.itemClicked.connect(lambda a: self.open_run(a.data(Qt.UserRole)))
        self.console = W.QPlainTextEdit()
        self.console.setReadOnly(True)
        self.console.setMaximumHeight(107)
        left = panel(
            self.find,
            self.targets,
            row(btn("Retrieve", self.download), btn("Atlas", self.atlas)),
            label("EXPERIMENT HISTORY", "heading"),
            self.history,
            label("EXECUTION LOG", "heading"),
            self.console,
        )
        left.setMinimumWidth(204)
        self.dock("Catalogue", left, Qt.LeftDockWidgetArea)
        self.properties = panel()
        self.settingsbox = panel()
        self.notes = W.QPlainTextEdit()
        self.notes.setReadOnly(True)
        tabs = W.QTabWidget()
        tabs.addTab(scroll(self.properties), "Inspector")
        tabs.addTab(scroll(self.settingsbox), "Settings")
        tabs.addTab(self.notes, "Evidence")
        tabs.setMinimumWidth(272)
        self.tabs = tabs
        self.dock("Research record", tabs, Qt.RightDockWidgetArea)
        self.view = View()
        self.centralplot = plot()
        self.info = label("")
        self.info.setWordWrap(True)
        self.info.setAlignment(Qt.AlignCenter)
        self.info.setStyleSheet(
            "font-size:15px;line-height:160%;color:#c1d3e3;background:#0c1015;padding:40px"
        )
        self.stack = W.QStackedWidget()
        for v in [self.info, self.view, self.centralplot]:
            self.stack.addWidget(v)
        self.visual = label("MEASUREMENT VIEW", "heading")
        self.controls = row()
        self.slider = W.QSlider(Qt.Horizontal)
        self.slider.valueChanged.connect(self.point)
        self.clock = label("", "value")
        self.play = btn("▶", self.toggle)
        self.scrub = row(self.play, self.slider, self.clock)
        self.setCentralWidget(
            panel(
                row(self.visual, None, self.controls),
                self.stack,
                self.scrub,
                gap=0,
                margin=0,
            )
        )
        self.mainplot = plot()
        self.lower = plot()
        self.mainplot.scene().sigMouseClicked.connect(self.clicked)
        self.curves = W.QComboBox()
        self.curves.currentIndexChanged.connect(self.curve)
        self.key = label("")
        self.key.setStyleSheet("color:#b4c3cf")
        self.chartTitle = label("", "heading")
        sp = W.QSplitter(Qt.Vertical)
        sp.addWidget(self.mainplot)
        sp.addWidget(self.lower)
        sp.setSizes([158, 112])
        self.bottom = self.dock(
            "Observations",
            panel(row(self.chartTitle, None, self.key, self.curves), sp, margin=0),
            Qt.BottomDockWidgetArea,
        )
        for corner, area in [
            (Qt.BottomLeftCorner, Qt.LeftDockWidgetArea),
            (Qt.BottomRightCorner, Qt.RightDockWidgetArea),
        ]:
            self.setCorner(corner, area)
        self.resizeDocks(self.docks[:2], [220, 292], Qt.Horizontal)
        self.resizeDocks([self.bottom], [338], Qt.Vertical)
        self.action("Solar System and Milky Way", "Ctrl+U", self.universe)
        self.action("Command search", "Ctrl+K", self.palette)
        self.action("Run analysis", "Ctrl+Return", self.run)
        self.action("Play / pause", "Space", self.toggle)
        self.action("Observer perspective", "Ctrl+0", self.view.reset)
        self.action("Export evidence", "Ctrl+E", self.export)
        self.action("Import observations", "Ctrl+O", self.import_data)
        self.action("Campaigns", "Ctrl+D", self.discovery)
        self.action("Save layout", "Ctrl+Shift+S", lambda: self.layout_store(True))
        self.action("Restore layout", "Ctrl+Shift+R", lambda: self.layout_store(False))
        self.action("Compact density", "Ctrl+Shift+C", self.density)
        self.action("Research tutorials", "Ctrl+/", self.guide)
        self.action("Add DAMIT ID", "", self.add_damit)
        self.action("Atlas • JPL orbit", "Ctrl+J", self.orbit)
        self.catalogue()
        self.refresh()
        if self.settings.contains("layout"):
            self.restoreState(self.settings.value("layout"))
        self.log("Local store ready")

    def dock(self, title, w, side):
        d = W.QDockWidget(title, self)
        d.setObjectName(title)
        d.setWidget(w)
        self.addDockWidget(side, d)
        self.menu.addAction(d.toggleViewAction())
        self.docks.append(d)
        return d

    def action(self, name, shortcut, fn):
        a = QAction(name, self)
        a.setShortcut(shortcut)
        a.triggered.connect(lambda _: fn())
        self.menu.addAction(a)
        self.commands[name] = fn

    def layout_store(self, save):
        names = self.settings.value("names", []) or []
        name, ok = W.QInputDialog.getItem(self, "Workspace", "Layout", names, 0, save)
        if ok and name:
            if save:
                self.settings.setValue("names", list(set(names + [name])))
                self.settings.setValue("saved/" + name, self.saveState())
            else:
                self.restoreState(self.settings.value("saved/" + name))

    def density(self):
        self.setStyleSheet(
            "QWidget{font-size:11px} QPushButton,QComboBox{padding:3px}"
            if not self.styleSheet()
            else ""
        )

    def palette(self):
        name, ok = W.QInputDialog.getItem(
            self, "Commands", "Search", list(self.commands), 0, True
        )
        if ok and name in self.commands:
            self.commands[name]()

    def log(self, txt):
        self.console.appendPlainText(txt)
        self.statusBar().showMessage(txt, 10000)

    def filter(self, t):
        for j in range(self.targets.count()):
            a = self.targets.item(j)
            a.setHidden(t.lower() not in a.text().lower())

    def catalogue(self, selected=None):
        self.targets.blockSignals(True)
        self.targets.clear()
        data = {a["key"]: a for a in reversed(s.listing("dataset"))}
        for key, name in {**s.NAMES, **{k: a["name"] for k, a in data.items()}}.items():
            a = item(
                self.targets,
                ("●   " if key in data else "↓   ") + name,
                key,
                "Cached" if key in data else "Retrieve from public archive",
            )
            if key in data:
                a.setForeground(QColor("#c3d8e8"))
            else:
                a.setForeground(QColor("#8393a2"))
        self.targets.blockSignals(False)
        self.targets.setCurrentRow(
            next(
                (
                    i
                    for i in range(self.targets.count())
                    if self.targets.item(i).data(Qt.UserRole) == selected
                ),
                0,
            )
        )

    def refresh(self):
        self.history.clear()
        for m in s.listing("run"):
            title = m["summary"].get("model", m["engine"].title())
            item(
                self.history,
                m["name"] + "\n" + title + "  ·  " + m["started"][11:16],
                m["id"],
                m["id"] + " UTC",
            )

    def select(self, a):
        if not a:
            return
        self.timer.stop()
        self.doc = None
        self.scrub.hide()
        self.stack.setCurrentWidget(self.info)
        self.target.setText(a.text()[4:])
        self.play.setText("▶")
        self.k = a.data(Qt.UserRole)
        self.ds = next((i for i in s.listing("dataset") if i["key"] == self.k), None)
        role = (
            self.ds["files"][0]["role"]
            if self.ds
            else (
                "image"
                if self.k == "hecuba"
                else "lc"
                if self.k in s.STARS
                else "damit"
            )
        )
        self.engine.setCurrentText(
            {"image": "Track", "damit": "Parallax"}.get(role, "Transit")
        )
        self.parameters()
        for g in [self.mainplot, self.lower]:
            g.clear()
        self.curves.clear()
        self.key.clear()
        self.chartTitle.clear()
        self.notes.clear()
        clear(self.properties.layout())
        clear(self.controls.layout())
        self.visual.setText("RESEARCH GUIDE")
        self.info.setText(self.guide_text())
        self.fields(
            [
                (
                    "Archive",
                    {
                        "damit": "DAMIT",
                        "image": "FITS / WCS",
                        "lc": "FITS",
                        "csv": "CSV",
                    }[role],
                ),
                ("Local cache", "Ready" if self.ds else "Not retrieved"),
            ]
        )
        self.properties.layout().addStretch()
        self.msg.setText("LOCAL  /  " + ("Cached" if self.ds else "Acquisition needed"))
        prior = [
            m
            for m in s.listing("run")
            if self.ds and m["dataset"] == self.ds["id"] and m["engine"] != "period"
        ]
        if prior:
            self.open_run(prior[0]["id"])

    def guide_text(self):
        return "First observation   /   Known-object recovery\n\nChoose (15) Eunomia and run Parallax. Kepler retrieves the DAMIT light curves and fits a rotating ellipsoid. Enable convex refinement in Settings for an experimental second fit.\n\nSelect a measured point to change the viewing geometry. Drag the surface to orbit, scroll to zoom and press Space to follow the measurements.\n\nChoose TrES-2 b for a transit search or (108) Hecuba to blink five ZTF frames. Use Export package to save the numerical evidence."

    def guide(self):
        W.QMessageBox.information(self, "Getting started", self.guide_text())

    def parameters(self):
        layout = self.settingsbox.layout()
        clear(layout)
        self.knobs = {}
        eng = self.engine.currentText()
        layout.addWidget(label(eng.upper() + "  /  NEXT RUN", "heading"))
        for k, v, title in {
            "Parallax": [
                ("convex", False, "Convex refinement"),
                ("boot", 8, "Group resamples"),
                ("starts", 12, "Pole starts"),
                ("lambert", 0.1, "Lambert fraction"),
                ("reg", 0.08, "Regularization"),
                ("seed", 42, "Seed"),
                ("low", 2.0, "Min period (h)"),
                ("high", 24.0, "Max period (h)"),
            ],
            "Transit": [
                ("window", 1.2, "Median window (d)"),
                ("low", 0.5, "Min period (d)"),
                ("high", 12.0, "Max period (d)"),
            ],
            "Anomaly": [("window", 1.2, "Median window (d)")],
            "Track": [
                ("sigma", 6.0, "Threshold (σ)"),
                ("tolerance", 1.5, "Match radius (″)"),
            ],
        }[eng]:
            if isinstance(v, bool):
                w = W.QCheckBox(title)
                layout.addWidget(w)
            else:
                w = W.QLineEdit(str(v))
                w.setMaximumWidth(76)
                layout.addWidget(row(label(title), None, w))
            self.knobs[k] = w, type(v)
        self.question = W.QLineEdit()
        self.question.setPlaceholderText("Research question")
        layout.addWidget(self.question)
        layout.addStretch()

    def fields(self, entries):
        layout = self.properties.layout()
        for key, val in entries:
            if val is None:
                layout.addWidget(label(key, "heading"))
                continue
            value = label(str(val), "value")
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            layout.addWidget(row(label(key), None, value))

    def call(self, args, done):
        if self.proc:
            return self.log("An interactive task is running")
        self.log("Running  /  " + " ".join(args[:3]))
        proc = QProcess(self)
        self.proc = proc
        self.stop.show()
        self.runbtn.setEnabled(False)
        self.msg.setText("COMPUTING  /  " + args[0])

        def finish(code, _):
            self.proc = None
            self.stop.hide()
            self.runbtn.setEnabled(True)
            self.msg.setText("LOCAL")
            err = bytes(proc.readAllStandardError()).decode()
            if code:
                self.log(err[-450:] or "Stopped")
                return
            try:
                result = json.loads(bytes(proc.readAllStandardOutput()))
                self.log("Completed  /  " + args[0])
                done(result)
            except Exception as e:
                self.log(str(e))

        proc.finished.connect(finish)
        proc.start(sys.executable, ["-m", "kepler.cli", *args])

    def abort(self):
        if self.proc:
            self.proc.kill()

    def run(self):
        try:
            params = {
                k: (w.isChecked() if typ is bool else typ(w.text()))
                for k, (w, typ) in self.knobs.items()
            }
        except ValueError:
            return self.log("Check numerical settings")
        eng = self.engine.currentText().lower()

        def done(m):
            self.catalogue(m["key"])
            self.refresh()
            self.open_run(m["id"])

        self.call(
            [
                eng,
                dict(
                    parallax="reconstruct",
                    transit="search",
                    track="detect",
                    anomaly="scan",
                )[eng],
                self.ds["id"] if self.ds else self.k,
                "--params",
                json.dumps(params),
                "--question",
                self.question.text(),
            ],
            done,
        )

    def download(self):
        if self.ds and self.k.startswith("local-"):
            return self.log("Imported locally")
        self.call(
            ["data", "download", self.k, "--refresh"],
            lambda d: self.catalogue(d["key"]),
        )

    def add_damit(self):
        i, ok = W.QInputDialog.getInt(
            self, "DAMIT", "Internal asteroid ID (not MPC number)", 108, 1
        )
        if ok:
            self.call(
                ["data", "download", f"damit-{i}"], lambda d: self.catalogue(d["key"])
            )

    def import_data(self):
        role, ok = W.QInputDialog.getItem(
            self, "Import", "Format", ["damit", "lc", "csv", "image"], 0, False
        )
        if not ok:
            return
        paths, _ = W.QFileDialog.getOpenFileNames(self, "Choose observation files")
        if paths:
            self.call(
                ["data", "import", role, *paths], lambda d: self.catalogue(d["key"])
            )

    def universe(self):
        from .universe import Universe

        if not hasattr(self, "scale_explorer"):
            self.scale_explorer = Universe()
        self.scale_explorer.showNormal()
        self.scale_explorer.raise_()
        self.scale_explorer.activateWindow()

    def orbit(self):
        key, ok = W.QInputDialog.getText(
            self,
            "JPL Small-Body Database",
            "Name or designation",
            text={"eunomia": "15", "hecuba": "108", "juno": "3"}.get(self.k, ""),
        )
        if not ok or not key:
            return

        def show(data):
            obj = data["catalogue"]["object"]
            dialog = W.QDialog(self)
            dialog.setWindowTitle("Atlas   /   " + obj["fullname"])
            dialog.resize(880, 675)
            geo = data["geometry"]
            pos = geo["position_au"]
            pts = np.array(geo["path_au"])
            g = plot()
            self.draw(g, pts[:, 0], pts[:, 1], "Ecliptic X (au)", "Y (au)", BLUE)
            g.setAspectLocked()
            g.plot([0], [0], pen=None, symbol="o", symbolBrush=GOLD, symbolSize=10)
            g.plot(
                pos[:1], pos[1:2], pen=None, symbol="o", symbolBrush=MINT, symbolSize=10
            )
            details = W.QPlainTextEdit()
            details.setReadOnly(True)
            details.setPlainText(json.dumps(data["catalogue"], indent=2))
            details.setMaximumWidth(325)
            W.QVBoxLayout(dialog).addWidget(
                panel(
                    label(geo["frame"]),
                    label(
                        f"JD {geo['epoch_jd_tdb']:.4f} TDB     •     {obj['orbit_class']['name']}     •     gold Sun / mint object",
                        "value",
                    ),
                    row(g, details),
                )
            )
            dialog.exec()

        self.call(["atlas", "lookup", key], show)

    def atlas(self):
        if not self.ds:
            return self.log("Retrieve observations first")
        lines = [self.ds["name"], self.ds["created"]]
        for f in self.ds["files"]:
            lines.extend([f["role"], f["source"], f["sha256"]])
            if f["role"] in ("lc", "image"):
                from astropy.io import fits

                h = fits.getheader(s.blob(f))
                lines.append(
                    str(
                        {
                            k: h[k]
                            for k in [
                                "RA_OBJ",
                                "DEC_OBJ",
                                "TELESCOP",
                                "FILTER",
                                "OBSJD",
                                "EXPTIME",
                                "OBJECT",
                                "SECTOR",
                                "QUARTER",
                                "DATA_REL",
                            ]
                            if k in h
                        }
                    )
                )
        self.tabs.setCurrentIndex(2)
        self.notes.setPlainText("\n\n".join(lines))

    def export(self):
        if not self.doc:
            return self.log("Select a completed experiment")
        folder = W.QFileDialog.getExistingDirectory(self, "Save evidence package in")
        if folder:
            self.call(
                ["report", "export", self.doc["id"], "--out", folder],
                lambda r: self.log("Saved " + r["folder"]),
            )

    def open_run(self, rid):
        try:
            doc = lab.load(rid)
        except Exception as e:
            return self.log(str(e))
        eng = doc["engine"]
        if eng == "period":
            return self.log("Screening table available via CLI")
        self.lower.setXLink(None)
        self.lower.enableAutoRange()
        self.timer.stop()
        self.play.setText("▶")
        self.key.setStyleSheet("color:#b4c3cf")
        self.doc = doc
        r = doc["result"]
        self.k = doc["key"]
        self.ds = s.get(doc["dataset"])
        self.targets.blockSignals(True)
        for i in range(self.targets.count()):
            if self.targets.item(i).data(Qt.UserRole) == self.k:
                self.targets.setCurrentRow(i)
        self.targets.blockSignals(False)
        self.target.setText(doc["name"])
        self.engine.setCurrentText(eng.title())
        self.parameters()
        for key, val in doc["params"].items():
            if key in self.knobs:
                w, typ = self.knobs[key]
                if typ is bool:
                    w.setChecked(val)
                else:
                    w.setText(str(val))
        self.tabs.setCurrentIndex(0)
        self.msg.setText("LOCAL   /   " + rid + "   ·   " + f"{doc['seconds']:.1f} s")
        self.t = {k: np.asarray(v) for k, v in r["table"].items()}
        clear(self.properties.layout())
        clear(self.controls.layout())
        self.notes.setPlainText(
            r["limitations"]
            + "\n\n"
            + json.dumps(
                {
                    **{k: v for k, v in doc.items() if k != "result"},
                    **{k: v for k, v in r.items() if k not in ("table", "periodogram")},
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        self.curves.blockSignals(True)
        self.curves.clear()
        self.curves.setVisible(eng == "parallax")
        self.scrub.setVisible(eng in ("parallax", "track"))
        self.stack.setCurrentWidget(
            self.view if eng in ("parallax", "track") else self.centralplot
        )
        if eng in ("parallax", "track"):
            self.view.set_doc(doc)
            self.controls.layout().addWidget(btn("Reset view", self.view.reset))
        if eng == "parallax":
            self.visual.setText("SHAPE   /   " + r["model"].upper())
            for title, prop in [
                ("Facets", "facets"),
                ("Pole", "spin"),
                ("Draws", "spread"),
                ("Reference", "overlay"),
            ]:
                if prop == "spread" and not self.view.draws:
                    continue
                if prop == "overlay" and self.view.ref is None:
                    continue
                w = W.QPushButton(title)
                w.setCheckable(True)
                w.setChecked(getattr(self.view, prop))
                w.toggled.connect(
                    lambda checked, k=prop: (
                        setattr(self.view, k, checked),
                        self.view.update(),
                    )
                )
                self.controls.layout().addWidget(w)
            longitude, b = r["pole_deg"]
            self.fields(
                [
                    ("ROTATIONAL STATE", None),
                    ("Period", f"{r['period_h']:.6f} h"),
                    ("Pole  λ", f"{longitude:.2f}°"),
                    ("Pole  β", f"{b:+.2f}°"),
                    (
                        "a / b  ·  c / b",
                        f"{r['parameters'][0]:.3f}  ·  {r['parameters'][1]:.3f}",
                    ),
                    ("PHOTOMETRY", None),
                    ("Samples", f"{r['points']:,}"),
                    ("Dense curves", r["curves"]),
                    ("Training RMS", f"{r['train_rms']:.5f}"),
                    ("Held-out RMS", f"{r['held_rms']:.5f}"),
                    ("Constant RMS", f"{r['constant_held_rms']:.5f}"),
                ]
            )
            if r["bootstrap"]:
                z = np.array([q["parameters"] for q in r["bootstrap"]])
                self.fields(
                    [
                        ("LOCAL RESAMPLING", None),
                        ("Group draws", len(z)),
                        ("c / b range", f"{min(z[:, 1]):.2f} – {max(z[:, 1]):.2f}"),
                        ("Period span", f"{np.ptp(24 / z[:, 5]) * 3600:.4f} s"),
                    ]
                )
            if "comparison" in r:
                ref = r["comparison"]
                self.fields(
                    [
                        ("DAMIT 112  /  POST-FIT", None),
                        ("Pole offset", f"{ref['pole_error_deg']:.2f}°"),
                        ("Reference c / b", f"{ref['reference_ratios'][2]:.3f}"),
                    ]
                )
            self.fields([("Size", "Relative only")])
            for i in range(1, r["curves"] + 1):
                ids = self.t["group"] == i
                self.curves.addItem(
                    f"Curve {i:03}   ·   "
                    + ("held" if self.t["held"][ids][0] else "train")
                    + f"   ·   {ids.sum()} pts"
                )
            self.curves.blockSignals(False)
            idx = np.argmax(np.bincount(self.t["group"] * self.t["held"])[1:])
            self.curves.setCurrentIndex(int(idx))
            self.curve()
        elif eng == "track":
            self.visual.setText("ATLAS   /   REGISTERED FIELD")
            self.fields(
                [
                    ("MOVING SOURCES", None),
                    ("Frames", r["points"]),
                    ("Tracklets", len(r["tracks"])),
                ]
            )
            for a in r["tracks"][:6]:
                self.fields(
                    [
                        (a.get("match", "Unresolved"), None),
                        ("East (″/h)", f"{a['rate_arcsec_h'][0]:+.3f}"),
                        ("North (″/h)", f"{a['rate_arcsec_h'][1]:+.3f}"),
                        ("RMS (″)", f"{a['rms_arcsec']:.3f}"),
                    ]
                )
            self.chartTitle.setText("ASTROMETRY  /  ICRS")
            self.key.setText("Centroids only")
            self.mainplot.clear()
            self.lower.clear()
            if r["tracks"]:
                self.draw(
                    self.mainplot,
                    self.t["ra_deg"],
                    self.t["dec_deg"],
                    "RA (deg)",
                    "Dec (deg)",
                    MINT,
                    True,
                )
                self.draw(
                    self.lower,
                    self.t["frame"],
                    self.t["residual_arcsec"],
                    "Frame",
                    "Error (″)",
                    GOLD,
                    True,
                )
            self.slider.setRange(0, r["points"] - 1)
            self.slider.setValue(0)
            self.point(0)
        else:
            self.visual.setText(
                "PHASE FOLD   /   BOX MODEL"
                if eng == "transit"
                else "VARIABILITY   /   ROBUST DEVIATION"
            )
            self.fields(
                [
                    ("STELLAR PHOTOMETRY", None),
                    ("Target", r.get("OBJECT", "Local")),
                    ("Samples", r["points"]),
                    ("Excluded", r["rejected"]),
                    ("Period", f"{r['period_d']:.6f} d"),
                ]
            )
            if eng == "transit":
                self.fields(
                    [
                        ("BOX FIT", None),
                        ("S/N", f"{r['score']:.1f}"),
                        ("Depth", f"{100 * r['depth']:.3f} %"),
                        ("Duration", f"{r['duration_h']:.3f} h"),
                        ("Events", r["events_sampled"]),
                        ("Odd / even σ", str(r["odd_even_z"])[:6]),
                        ("Secondary σ", str(r["secondary_z"])[:6]),
                        ("Catalogue", r.get("match", "Unchecked")),
                    ]
                )
                for flag in r["flags"]:
                    a = label(flag)
                    a.setWordWrap(True)
                    a.setStyleSheet("color:" + GOLD)
                    self.properties.layout().addWidget(a)
                self.draw(
                    self.centralplot,
                    self.t["phase"],
                    self.t["observed"],
                    "Orbital phase (cycles)",
                    "Rel. flux",
                    BLUE,
                    True,
                )
                j = np.argsort(self.t["phase"])
                self.centralplot.plot(
                    self.t["phase"][j],
                    self.t["predicted"][j],
                    pen=pg.mkPen(GOLD, width=2),
                )
            else:
                self.fields(
                    [
                        ("EXCURSIONS", None),
                        ("Runs ≥ 5σ", len(r["events"])),
                        ("Peak |z|", f"{r['score']:.2f}"),
                        ("Class", "Unresolved"),
                    ]
                )
                zero = int(self.t["bjd_tdb"][0])
                self.draw(
                    self.centralplot,
                    self.t["bjd_tdb"] - zero,
                    self.t["robust_z"],
                    f"BJD TDB − {zero} (d)",
                    "Robust z",
                    GOLD,
                    True,
                )
            self.chartTitle.setText("PHOTOMETRY  /  NORMALIZED")
            self.key.setText("BLS likelihood" if eng == "transit" else "Lomb–Scargle")
            zero = int(self.t["bjd_tdb"][0])
            self.draw(
                self.mainplot,
                self.t["bjd_tdb"] - zero,
                self.t["observed"],
                f"BJD TDB − {zero} (d)",
                "Rel. flux",
                MINT,
                True,
            )
            self.draw(
                self.lower,
                r["periodogram"]["period"],
                r["periodogram"]["power"],
                "Period (d)",
                "Power",
                GOLD,
            )
        self.properties.layout().addStretch()

    def draw(self, g, x, y, xlabel, ylabel, color, dots=False):
        g.clear()
        g.setLabel("left", ylabel, color="#99aabc")
        g.setLabel("bottom", xlabel, color="#99aabc")
        g.enableAutoRange()
        g.plot(
            np.array(x),
            np.array(y),
            pen=None if dots else color,
            symbol="o" if dots else None,
            symbolSize=3.8,
            symbolPen=None,
            symbolBrush=color,
        )

    def curve(self):
        if (
            not self.doc
            or self.doc["engine"] != "parallax"
            or self.curves.currentIndex() < 0
        ):
            return
        t = self.t
        ids = np.where(t["group"] == self.curves.currentIndex() + 1)[0]
        self.ids = ids[np.argsort(t["jd"][ids])]
        ids = self.ids
        self.time = (t["jd"][ids] - t["jd"][ids[0]]) * 24
        self.chartTitle.setText("LIGHT CURVE  /  RELATIVE INTENSITY")
        self.key.setTextFormat(Qt.RichText)
        self.key.setText(
            '●  Measured &nbsp; &nbsp; <span style="color:#efb672">━  Model</span>'
        )
        self.key.setStyleSheet("color:" + BLUE)
        self.draw(self.mainplot, self.time, t["observed"][ids], "", "Flux", BLUE, True)
        self.mainplot.plot(self.time, t["predicted"][ids], pen=pg.mkPen(GOLD, width=2))
        self.draw(
            self.lower,
            self.time,
            t["residual"][ids],
            "Elapsed time (h)",
            "O − C",
            MINT,
            True,
        )
        self.lower.addLine(y=0, pen="#536371")
        self.lower.setXLink(self.mainplot)
        self.lines = [
            g.addLine(x=0, pen=pg.mkPen(MINT, width=1))
            for g in [self.mainplot, self.lower]
        ]
        self.slider.setRange(0, len(ids) - 1)
        self.slider.setValue(len(ids) // 3)
        self.point(self.slider.value())

    def clicked(self, event):
        if self.doc and self.doc["engine"] == "parallax":
            x = self.mainplot.getViewBox().mapSceneToView(event.scenePos()).x()
            self.slider.setValue(int(np.argmin(abs(self.time - x))))

    def point(self, i):
        if not self.doc:
            return
        if self.doc["engine"] == "parallax":
            self.view.index = self.ids[i]
            t = self.t
            k = self.ids[i]
            for cursor in self.lines:
                cursor.setValue(self.time[i])
            self.clock.setText(
                f"JD {t['jd'][k]:.6f}   O {t['observed'][k]:.4f}   C {t['predicted'][k]:.4f}   Δ {t['residual'][k]:+.4f}"
            )
        else:
            self.view.index = i
            self.clock.setText("Frame " + str(i + 1))
        self.view.update()

    def toggle(self):
        if not self.doc or not self.scrub.isVisible():
            return
        if self.timer.isActive():
            self.timer.stop()
            self.play.setText("▶")
        else:
            self.timer.start(55 if self.doc["engine"] == "parallax" else 480)
            self.play.setText("Ⅱ")

    def advance(self):
        self.slider.setValue((self.slider.value() + 1) % (self.slider.maximum() + 1))

    def discovery(self):
        d = W.QDialog(self)
        d.setWindowTitle("Discovery   /   Local campaigns")
        d.resize(655, 560)
        jobs = W.QComboBox()
        jobs.setMinimumWidth(250)
        lst = W.QListWidget()
        detail = W.QPlainTextEdit()
        detail.setReadOnly(True)
        states = combo(lab.REVIEWS)
        note = W.QLineEdit()
        note.setPlaceholderText("Review notes")

        def update():
            jobs.clear()
            with s.db() as c:
                for j, st in c.execute("select id,state from jobs order by rowid desc"):
                    jobs.addItem(j + "   /   " + st, j)
            show()

        def show():
            lst.clear()
            j = jobs.currentData()
            if not j:
                return
            state = lab.status(j)
            detail.setPlainText(json.dumps(state["tasks"], indent=2))
            for a in state["candidates"]:
                last = (a["reviews"] or [{"status": "Unreviewed"}])[0]
                item(
                    lst,
                    f"{a['name']}     {a['engine']}     {a['score']:.2f}     {last['status']}"
                    + ("\n" + " • ".join(a["flags"]) if a["flags"] else ""),
                    a["run"],
                )

        def create():
            cached = {a["key"]: a for a in reversed(s.listing("dataset"))}
            tasks = [
                dict(engine="transit", key=k)
                for k, v in cached.items()
                if v["files"][0]["role"] in ["csv", "lc"]
            ]
            if not tasks:
                return W.QMessageBox.information(
                    d, "No stellar data", "Retrieve a stellar light curve first."
                )
            if len(tasks) > 32:
                return W.QMessageBox.information(
                    d,
                    "Campaign too large",
                    "Select up to 32 inputs in a CLI configuration.",
                )
            j = lab.create(dict(tasks=tasks, threshold=7))
            lab.launch(j)
            update()

        def save():
            if lst.currentItem():
                lab.review(
                    lst.currentItem().data(Qt.UserRole),
                    states.currentText(),
                    note.text(),
                )
                show()

        def control(st):
            try:
                if jobs.currentData():
                    if st == "resume":
                        lab.launch(jobs.currentData())
                    else:
                        lab.control(jobs.currentData(), st)
                    update()
            except ValueError as e:
                detail.setPlainText(str(e))

        def inspect():
            if lst.currentItem():
                self.open_run(lst.currentItem().data(Qt.UserRole))
                d.accept()

        jobs.currentIndexChanged.connect(show)
        lst.itemDoubleClicked.connect(lambda _: inspect())
        content = panel(
            label(
                "TRANSIT CAMPAIGN   /   ALL CACHED STELLAR SERIES   /   BOX S/N > 7",
                "heading",
            ),
            row(btn("Start local scan", create, True), jobs, btn("Refresh", update)),
            row(
                btn("Pause after task", lambda: control("paused")),
                btn("Resume", lambda: control("resume")),
                btn("Cancel after task", lambda: control("cancelled")),
            ),
            detail,
            label("RANKED EVIDENCE   /   DOUBLE-CLICK TO INSPECT", "heading"),
            lst,
            row(states, note, btn("Record review", save)),
        )
        W.QVBoxLayout(d).addWidget(content)
        update()
        d.exec()

    def closeEvent(self, e):
        if self.proc:
            self.abort()
            self.proc.waitForFinished(1500) if self.proc else None
        self.settings.setValue("layout", self.saveState())
        super().closeEvent(e)


def app():
    a = W.QApplication.instance() or W.QApplication(sys.argv[:1])
    a.setApplicationName("Kepler")
    a.setStyle("Fusion")
    a.setStyleSheet(STYLE)
    pg.setConfigOptions(antialias=True)
    return a


def start():
    a = app()
    w = Workstation()
    w.show()
    return a.exec()
