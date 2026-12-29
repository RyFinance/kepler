"""Qt desktop client. Computation runs in a separate CLI process."""

import json
import re
import sys
import time

import numpy as np
import pyqtgraph as pg
from PySide6 import QtWidgets as W
from PySide6.QtCore import QProcess, QSettings, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QKeySequence, QShortcut

from . import lab
from . import store as s
from .view import BLUE, GOLD, INK, MINT, View

STYLE = """
QMainWindow,QWidget {background:#12171e;color:#d6dfe8;font-size:13px}
QMainWindow::separator {background:#303843;width:1px;height:1px}
QDockWidget {font-size:12px;color:#adb9c6}
QDockWidget::title {background:#1a2029;padding:7px;border-bottom:1px solid #2a333d}
QPushButton,QComboBox,QLineEdit,QSpinBox,QDoubleSpinBox {background:#1e2731;border:1px solid #37414c;padding:5px 9px}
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
QPushButton#nav {border:0;background:transparent;color:#b9c9d9;padding:9px 10px;font-weight:600}
QPushButton#nav:hover {background:#212e3b}
QPushButton#nav:checked {color:#89efcf;background:#193430;border-bottom:2px solid #78d8bd}
QLabel#title {font-size:21px;font-weight:600;color:#eff5fc}
QLabel#muted {color:#a8bbca}
QFrame#sheet {background:#161e28;border:1px solid #303d4b;border-radius:6px}
QFrame#sheet QLabel {background:transparent}
QHeaderView::section {background:#1c2734;color:#acbfce;border:none;padding:8px;text-align:left}
QTableWidget {background:#0f161f;alternate-background-color:#141e29;border:0;selection-background-color:#22423f;selection-color:#c4fff1}
QProgressBar {border:none;background:#283744;height:5px}
QProgressBar::chunk {background:#74d5bc}
QPushButton#primary:disabled {color:#718698;background:#283440;border-color:#283440}
QPushButton:focus,QLineEdit:focus,QComboBox:focus {border-color:#7bc8eb}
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


PARAMETERS = {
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
    "Flare": [
        ("window", 0.35, "Median window (d)"),
        ("peak", 8.0, "Peak threshold"),
        ("minimum", 3, "Minimum samples"),
    ],
    "Anomaly": [("window", 1.2, "Median window (d)")],
    "Track": [
        ("sigma", 6.0, "Threshold (σ)"),
        ("tolerance", 1.5, "Match radius (″)"),
    ],
    "Period": [("low", 2.0, "Min period (h)"), ("high", 24.0, "Max period (h)")],
}
DESCRIPTIONS = {
    "Transit": "Find repeating dips with a box model. Period bounds and the baseline filter are in days. A window of 0 uses a constant baseline.",
    "Flare": "Find fast, positive brightenings with a resolved decay. Compare with the same search on inverted flux. Inspect pixel data to check the source.",
    "Anomaly": "Group consecutive excursions beyond five robust standard deviations. A zero window keeps long-term variability.",
    "Track": "Link detections across dated FITS frames. The threshold selects peaks. Match radius controls positional agreement.",
    "Period": "Screen frequencies and harmonic assignments before fitting a shape. Daily aliases can mimic a spin period.",
    "Parallax": "Fit brightness as the object spins. More pole starts explore more orientations. Resamples measure local sensitivity. Convex refinement adds shape freedom.",
}


def hint(text):
    w = label(text, "muted")
    w.setWordWrap(True)
    w.setMinimumWidth(150)
    return w


def methods(role):
    return {
        "damit": ["Parallax", "Period"],
        "image": ["Track"],
        "lc": ["Transit", "Anomaly", "Flare"],
        "csv": ["Transit", "Anomaly", "Flare"],
    }[role]


class Workstation(W.QMainWindow):
    def __init__(self, page=None, settings=None):
        super().__init__()
        self.resize(1440, 940)
        self.setWindowTitle("Kepler   /   Research workstation")
        self.settings = settings or QSettings("KeplerResearch", "Desktop")
        self.research = W.QMainWindow()
        self.pages = W.QStackedWidget()
        self.setCentralWidget(self.pages)
        self.pages.addWidget(self.research)
        self.sections = {"Research": self.research}
        self.nav = {}
        self.top = self.addToolBar("Kepler")
        self.top.setMovable(False)
        self.top.setObjectName("Kepler")
        self.top.addWidget(label("KEPLER", "brand"))
        for name, shortcut in [
            ("Research", "⌘1"),
            ("3D Atlas", "⌘2"),
            ("Discovery", "⌘3"),
            ("Autonomy", "⌘4"),
            ("Reports", "⌘5"),
            ("Instances", "⌘6"),
            ("Solar System", "⌘7"),
            ("Outer sky", "⌘9"),
            ("Guide", "⌘/"),
        ]:
            b = btn(name, lambda key=name: self.navigate(key))
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setToolTip(f"{name}   {shortcut}")
            self.nav[name] = b
            self.top.addWidget(b)
        spacer = W.QWidget()
        spacer.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Preferred)
        self.top.addWidget(spacer)
        self.activity = label("", "value")
        self.top.addWidget(self.activity)
        self.top.addWidget(btn("Commands   ⌘K", self.palette))
        self.top.addWidget(btn("Settings", self.preferences))
        self.research.setDockOptions(
            W.QMainWindow.AllowNestedDocks
            | W.QMainWindow.AllowTabbedDocks
            | W.QMainWindow.AnimatedDocks
        )
        self.doc = None
        self.proc = None
        self.actions = {}
        self.docks = []
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.advance)
        self.menu = self.menuBar().addMenu("Workspace")
        self.target = label("Select a target")
        self.target.setStyleSheet("font-size:15px;font-weight:600")
        self.target.setMaximumWidth(245)
        self.engine = combo([])
        self.engine.setSizeAdjustPolicy(W.QComboBox.AdjustToContents)
        self.engine.currentIndexChanged.connect(self.parameters)
        self.engine.activated.connect(lambda _: self.show_parameters())
        self.runbtn = btn("▶   Run analysis", self.run, True)
        self.stop = btn("Stop", self.abort)
        self.stop.hide()
        bar = self.research.addToolBar("Research")
        bar.setObjectName("Research")
        bar.setMovable(False)
        space = W.QWidget()
        space.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Preferred)
        for w in [
            self.target,
            label("METHOD", "heading"),
            self.engine,
            btn("Parameters", lambda: self.show_parameters()),
            space,
            btn("JPL orbit", self.orbit),
            btn("TESS…", self.tess_target),
            btn("Import", self.import_data),
            btn("Export package", self.export),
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
        self.console.setMaximumBlockCount(500)
        self.older_runs = btn(
            "Older", lambda: self.history_page(self._history_page + 1)
        )
        self.newer_runs = btn(
            "Newer", lambda: self.history_page(self._history_page - 1)
        )
        self._history_page = 0
        self._catalog_page = 0
        self.next_targets = btn(
            "Next", lambda: self.target_page(self._catalog_page + 1)
        )
        self.prev_targets = btn(
            "Previous", lambda: self.target_page(self._catalog_page - 1)
        )
        for b in (
            self.next_targets,
            self.prev_targets,
            self.older_runs,
            self.newer_runs,
        ):
            b.hide()
        self.targets.setUniformItemSizes(True)
        self.history.setUniformItemSizes(True)
        self.console.setMaximumHeight(107)
        left = panel(
            self.find,
            self.targets,
            row(self.prev_targets, self.next_targets),
            row(btn("Retrieve", self.download), btn("Sources", self.atlas)),
            label("EXPERIMENT HISTORY", "heading"),
            self.history,
            row(self.newer_runs, self.older_runs),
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
        tabs.addTab(scroll(self.settingsbox), "Parameters")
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
        self.research.setCentralWidget(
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
            self.research.setCorner(corner, area)
        self.research.resizeDocks(self.docks[:2], [220, 292], Qt.Horizontal)
        self.research.resizeDocks([self.bottom], [338], Qt.Vertical)
        self.action("Research", "Ctrl+1", lambda: self.navigate("Research"))
        self.action("3D Atlas", "Ctrl+2", self.universe)
        self.action("Discovery", "Ctrl+3", self.discovery)
        self.action("Autonomy", "Ctrl+4", lambda: self.navigate("Autonomy"))
        self.action("Reports", "Ctrl+5", lambda: self.navigate("Reports"))
        self.action("Outer sky", "Ctrl+9", lambda: self.navigate("Outer sky"))
        self.action("Instances", "Ctrl+6", lambda: self.navigate("Instances"))
        self.action("Solar System", "Ctrl+7", lambda: self.navigate("Solar System"))
        self.action("Settings", "Ctrl+,", self.preferences)
        self.action("Reset research layout", "", self.reset_layout)
        self.action("Solar System and Milky Way", "Ctrl+U", self.universe)
        self.action("Command search", "Ctrl+K", self.palette)
        self.action("Run analysis", "Ctrl+Return", self.run, local=True)
        QShortcut(
            QKeySequence("Space"),
            self.research,
            activated=self.toggle,
            context=Qt.WidgetWithChildrenShortcut,
        )
        self.action("Observer perspective", "Ctrl+0", self.view.reset, local=True)
        self.action("Export evidence", "Ctrl+E", self.export, local=True)
        self.action("Import observations", "Ctrl+O", self.import_data)
        self.action("Campaigns", "Ctrl+D", self.discovery)
        self.action("Save layout", "Ctrl+Shift+S", lambda: self.layout_store(True))
        self.action("Restore layout", "Ctrl+Shift+R", lambda: self.layout_store(False))
        self.action("Compact density", "Ctrl+Shift+C", self.density)
        self.action("Research tutorials", "Ctrl+/", self.guide)
        self.action("Retrieve TESS by TIC", "", self.tess_target)
        self.action("Add DAMIT ID", "", self.add_damit)
        self.action("Atlas • JPL orbit", "Ctrl+J", self.orbit)
        self.default_layout = self.research.saveState()
        self.datasets = s.DatasetIndex()
        self.catalogue(self.settings.value("lastTarget", "eunomia"))
        self.refresh()
        if self.settings.contains("layout"):
            self.research.restoreState(self.settings.value("layout"))
        self.log("Local store ready")
        self.apply_preferences()
        startup = self.settings.value("startup", "Last workspace")
        if startup == "Last workspace":
            startup = self.settings.value(
                "lastPage", "Research" if self.history.count() else "Guide"
            )
        self.navigate(page or startup)
        self.monitor = QTimer(self)
        self.monitor.timeout.connect(self.monitor_jobs)
        self.monitor.start(2000)
        self.monitor_jobs()
        bounds = self.screen().availableGeometry()
        self.resize(min(1440, bounds.width() - 28), min(940, bounds.height() - 58))

    def monitor_jobs(self):
        with s.db() as db:
            running = sum(
                lab.worker_active(j)
                for (j,) in db.execute("select id from jobs where state='running'")
            )
        self.activity.setText(
            ("Working…" if self.proc else f"{running} active" if running else "")
        )
        if getattr(self, "last_running", 0) and not running:
            self.refresh()
        now = time.monotonic()
        if now - getattr(self, "_instances_checked", 0) >= 30:
            self._instances_checked = now
            try:
                from . import instances

                instances.ensure_running()
            except Exception:
                pass
        if getattr(self, "last_running", 0) and not running:
            self.log("Discovery updated. Open Discovery to review the results.")
        self.last_running = running

    def show_parameters(self):
        self.docks[1].show()
        self.docks[1].raise_()
        self.tabs.setCurrentIndex(1)

    def reset_layout(self):
        self.research.restoreState(self.default_layout)
        for d in self.docks:
            d.setFloating(False)
            d.show()
        self.navigate("Research")

    def navigate(self, name):
        from .discovery import Discovery
        from .universe import Universe
        from .workspace import Guide

        if name not in self.nav:
            name = "Research"
        if name not in self.sections:
            if name == "3D Atlas":
                page = self.scale_explorer = Universe(self)
            elif name == "Outer sky":
                from .distant_panel import OuterSky

                page = OuterSky()
            elif name == "Solar System":
                from .solar_panel import SolarPanel

                page = SolarPanel()
            elif name == "Instances":
                from .instance_page import Instances

                page = Instances(self)
            elif name == "Reports":
                from .survey_reports import page as report_page

                page = report_page()
            elif name == "Autonomy":
                from .observatory import Observatory

                page = Observatory(self)
            elif name == "Discovery":
                page = self.discover = Discovery(self)
            else:
                page = Guide(self)
            self.sections[name] = page
            self.pages.addWidget(page)
        if name != "Research" and self.timer.isActive():
            self.timer.stop()
            self.play.setText("▶")
        for key, b in self.nav.items():
            b.setChecked(key == name)
        self.pages.setCurrentWidget(self.sections[name])
        if name == "3D Atlas":
            self.scale_explorer.space.setFocus()
        elif name == "Discovery":
            self.discover.enter()
        elif name == "Research":
            self.stack.setFocus()
            self.refresh()
        elif name == "Guide":
            self.sections[name].refresh()
        self.msg.setVisible(name == "Research")
        self.setWindowTitle("Kepler  /  " + name)
        self.statusBar().clearMessage()

    def preferences(self):
        from .workspace import Preferences

        Preferences(self).exec()

    def apply_preferences(self):
        compact = self.settings.value("compact", False, type=bool)
        self.setStyleSheet(
            "QWidget{font-size:12px} QPushButton,QComboBox{padding:3px 6px}"
            if compact
            else ""
        )
        if "3D Atlas" in self.sections:
            self.scale_explorer.apply_preferences()
        if "Discovery" in self.sections:
            self.discover.apply_preferences()

    def choose(self, key, method):
        self.navigate("Research")
        self.find.clear()
        self.catalogue(key)
        self.engine.setCurrentText(method)
        self.show_parameters()
        self.log(f"{method} selected. Check the parameters, then choose Run analysis.")

    def dock(self, title, w, side):
        d = W.QDockWidget(title, self)
        d.setObjectName(title)
        d.setWidget(w)
        self.research.addDockWidget(side, d)
        self.menu.addAction(d.toggleViewAction())
        self.docks.append(d)
        return d

    def action(self, name, shortcut, fn, local=False):
        a = QAction(name, self)
        a.setShortcut(shortcut)
        a.triggered.connect(lambda _: fn())
        self.menu.addAction(a)
        if local:
            self.pages.currentChanged.connect(
                lambda _: a.setEnabled(self.pages.currentWidget() == self.research)
            )
        self.actions[name] = a

    def layout_store(self, save):
        names = self.settings.value("names", []) or []
        name, ok = W.QInputDialog.getItem(self, "Workspace", "Layout", names, 0, save)
        if ok and name:
            if save:
                self.settings.setValue("names", list(set(names + [name])))
                self.settings.setValue("saved/" + name, self.research.saveState())
            else:
                self.research.restoreState(self.settings.value("saved/" + name))

    def density(self):
        self.settings.setValue(
            "compact", not self.settings.value("compact", False, type=bool)
        )
        self.apply_preferences()

    def palette(self):
        from .workspace import Commands

        Commands(self).exec()

    def log(self, txt):
        self.console.appendPlainText(txt)
        self.statusBar().showMessage(txt, 10000)

    PAGE = 250

    def filter(self, t):
        term = t.casefold()
        self._filtered = [
            key
            for key, name in self._names.items()
            if term in name.casefold() or term in key.casefold()
        ]
        self.target_page(0, getattr(self, "k", None), activate=False)

    def catalogue(self, selected=None):
        # Share the header index with Discovery. Qt only owns one page.
        self._cached = {k: a["name"] for k, a in self.datasets.refresh().items()}
        self._names = {**s.NAMES, **self._cached}
        self._filtered = list(self._names)
        if self.find.text():
            self.filter(self.find.text())
        page = (
            self._filtered.index(selected) // self.PAGE
            if selected in self._filtered
            else 0
        )
        self.target_page(page, selected)

    def target_page(self, page, selected=None, activate=True):
        self._catalog_page = max(0, page)
        start = self._catalog_page * self.PAGE
        keys = self._filtered[start : start + self.PAGE]
        self.prev_targets.setVisible(start > 0)
        self.next_targets.setVisible(start + len(keys) < len(self._filtered))
        self.targets.blockSignals(True)
        self.targets.clear()
        for key in keys:
            cached = key in self._cached
            a = item(
                self.targets,
                ("●   " if cached else "↓   ") + self._names[key],
                key,
                "Cached" if cached else "Retrieve from public archive",
            )
            a.setForeground(QColor("#c3d8e8" if cached else "#8393a2"))
        self.targets.blockSignals(not activate)
        self.targets.setCurrentRow(
            keys.index(selected) if selected in keys else (0 if activate else -1)
        )
        self.targets.blockSignals(False)

    def refresh(self):
        self.history_page(0)

    def history_page(self, page):
        self._history_page = max(0, page)
        headers = s.run_headers(
            limit=self.PAGE + 1, offset=self._history_page * self.PAGE
        )
        self.older_runs.setVisible(len(headers) > self.PAGE)
        self.newer_runs.setVisible(self._history_page > 0)
        self.history.clear()
        for _, rid, name, engine, model, started in headers[: self.PAGE]:
            entry = W.QListWidgetItem(
                f"{name}\n{model or engine.title()}  ·  {started[11:16]}"
            )
            entry.setData(Qt.UserRole, rid)
            entry.setToolTip(rid + " UTC")
            self.history.addItem(entry)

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
        self.ds = s.cached_dataset(self.k)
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
        self.set_methods(role)
        self.tabs.setCurrentIndex(0)
        self.target.setToolTip(self.target.text())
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
        self.info.setText(
            self.target.text()
            + "   /   "
            + self.engine.currentText()
            + "\n\n"
            + DESCRIPTIONS[self.engine.currentText()]
            + "\n\nCheck Parameters, then choose Run analysis. "
            + (
                "Kepler will use your local observations."
                if self.ds
                else "Kepler will first retrieve the observations from the public archive."
            )
        )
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
        if self.ds and (prior := s.latest_run(self.ds["id"])):
            self.open_run(prior)

    def set_methods(self, role, selected=None):
        self.engine.blockSignals(True)
        self.engine.clear()
        self.engine.addItems(methods(role))
        if selected:
            self.engine.setCurrentText(selected)
        self.engine.blockSignals(False)

    def guide(self):
        self.navigate("Guide")

    def parameters(self):
        layout = self.settingsbox.layout()
        clear(layout)
        self.knobs = {}
        eng = self.engine.currentText()
        layout.addWidget(label(eng.upper() + "  /  NEXT RUN", "heading"))
        layout.addWidget(hint(DESCRIPTIONS[eng]))
        if not self.doc and hasattr(self, "info"):
            self.info.setText(
                self.target.text()
                + "   /   "
                + eng
                + "\n\n"
                + DESCRIPTIONS[eng]
                + "\n\nReview Parameters, then choose Run analysis."
            )
        for k, v, title in PARAMETERS[eng]:
            if isinstance(v, bool):
                w = W.QCheckBox(title)
                layout.addWidget(w)
            else:
                w = W.QLineEdit(str(v))
                w.setMaximumWidth(76)
                layout.addWidget(row(label(title), None, w))
            self.knobs[k] = w, type(v)
        if eng == "Flare":
            peak_box = self.knobs["peak"][0]
            layout.addWidget(
                row(
                    btn("Standard · 8", lambda: peak_box.setText("8")),
                    btn("Sensitive · 6", lambda: peak_box.setText("6")),
                )
            )
            layout.addWidget(
                hint(
                    "Sensitive lowers the peak threshold for faint bursts. Review additional candidates for noise, gaps and contamination. Scores rank peaks in units of local error or overall scatter, whichever is larger."
                )
            )
        self.mask = None
        if eng == "Transit" and self.doc and self.doc["engine"] == "transit":
            result = self.doc["result"]
            previous = self.doc["params"].get("mask")
            self.mask = previous or [
                result["period_d"],
                result["epoch_bjd_tdb"],
                result["duration_h"] / 24,
            ]
            self.use_mask = W.QCheckBox("Exclude these dips")
            self.use_mask.setChecked(bool(previous))
            layout.addWidget(self.use_mask)
            layout.addWidget(
                hint(
                    f"Remove a window around each dip at {self.mask[0]:.6f} d from the box search. Detrending still uses all accepted samples."
                )
            )
        self.question = W.QLineEdit()
        self.question.setPlaceholderText("Research question")
        layout.addWidget(self.question)
        layout.addWidget(btn("Use in Discovery…", self.to_campaign))
        layout.addStretch()

    def to_campaign(self):
        method = self.engine.currentText()
        if not self.ds:
            self.log("Retrieve this target before creating a local campaign.")
            return
        if self.mask and self.use_mask.isChecked():
            self.log(
                "A dip mask belongs to one star. Clear it before building a campaign."
            )
            return
        self.discovery()
        self.discover.use_target(self.ds, method, self.knobs, self.question.text())

    def outside_dips(self):
        if self.engine.currentText() != "Transit":
            self.engine.setCurrentText("Transit")
        self.use_mask.setChecked(True)
        self.show_parameters()
        self.log(
            "Check the exclusion period and choose Run analysis to search outside these dips."
        )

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
        self.activity.setText("Working…")
        self.stop.show()
        self.runbtn.setEnabled(False)
        self.msg.setText("COMPUTING  /  " + args[0])

        def finish(code, _):
            self.proc = None
            self.activity.clear()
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
            if not all(np.isfinite(float(x)) for x in params.values()):
                raise ValueError
            if self.mask and self.use_mask.isChecked():
                params["mask"] = self.mask
        except (ValueError, OverflowError):
            return self.log("Check numerical parameters")
        eng = self.engine.currentText().lower()

        def done(m):
            self.catalogue(m["key"])
            self.refresh()
            self.open_run(m["id"])

        self.call(
            [
                "parallax" if eng == "period" else eng,
                dict(
                    period="period",
                    parallax="reconstruct",
                    transit="search",
                    track="detect",
                    anomaly="scan",
                    flare="scan",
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

    def tess_target(self):
        dialog = W.QDialog(self)
        dialog.setWindowTitle("Retrieve a TESS light curve")
        current = re.fullmatch(r"tic-(\d+)-s(\d+)(-fast)?", self.k or "")
        tic = W.QLineEdit(current[1] if current else "")
        tic.setPlaceholderText("Numeric TIC ID")
        sector = W.QSpinBox()
        sector.setRange(1, 9999)
        sector.setValue(int(current[2]) if current else 109)
        fast = W.QCheckBox("20-second cadence")
        form = W.QFormLayout(dialog)
        form.addRow("TIC identifier", tic)
        form.addRow("Sector", sector)
        form.addRow(fast)
        form.addRow(
            hint(
                "SPOC targets only. The default is two-minute cadence. Available sectors and cadences vary by star."
            )
        )
        form.addRow(
            row(btn("Cancel", dialog.reject), btn("Retrieve", dialog.accept, True))
        )
        if dialog.exec():
            key = f"tic-{tic.text().strip()}-s{sector.value()}" + (
                "-fast" if fast.isChecked() else ""
            )

            def loaded(d):
                self.choose(d["key"], "Flare")

            self.call(["data", "download", key], loaded)

    def add_damit(self):
        i, ok = W.QInputDialog.getInt(
            self, "DAMIT", "Internal asteroid ID (not MPC number)", 108, 1
        )
        if ok:
            self.call(
                ["data", "download", f"damit-{i}"], lambda d: self.catalogue(d["key"])
            )

    def import_data(self):
        options = {
            "DAMIT  ·  asteroid light curves": "damit",
            "FITS  ·  stellar PDCSAP light curve": "lc",
            "CSV  ·  bjd_tdb, flux, error, quality": "csv",
            "FITS  ·  image sequence with WCS": "image",
        }
        fmt, ok = W.QInputDialog.getItem(
            self, "Import observations", "Format", list(options), 0, False
        )
        role = options.get(fmt)
        if not ok:
            return
        paths, _ = W.QFileDialog.getOpenFileNames(self, "Choose observation files")
        if paths:

            def imported(d):
                self.navigate("Research")
                self.find.clear()
                self.catalogue(d["key"])
                self.show_parameters()

            self.call(["data", "import", role, *paths], imported)

    def universe(self):
        self.navigate("3D Atlas")

    def discovery(self):
        self.navigate("Discovery")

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
            self.universe()
            self.scale_explorer.overlay(data)
            self.log("JPL orbit added. Use Orbit details to inspect the elements.")

        self.call(["atlas", "lookup", key], show)

    def orbit_details(self, data):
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
        g.plot(pos[:1], pos[1:2], pen=None, symbol="o", symbolBrush=MINT, symbolSize=10)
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
        folder = W.QFileDialog.getExistingDirectory(
            self, "Save evidence package in", self.settings.value("exportDir", "")
        )
        if folder:
            self.settings.setValue("exportDir", folder)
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
        self.set_methods(self.ds["files"][0]["role"], eng.title())
        self.target.setToolTip(doc["name"])
        self.parameters()
        self.question.setText(doc.get("question", ""))
        for key, val in doc["params"].items():
            if key in self.knobs:
                w, typ = self.knobs[key]
                if typ is bool:
                    w.setChecked(val)
                else:
                    w.setText(str(val))
        self.tabs.setCurrentIndex(0)
        self.msg.setText("LOCAL   /   " + rid + "   ·   " + f"{doc['seconds']:.1f} s")
        self.t = {k: np.asarray(v) for k, v in r.get("table", {}).items()}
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
        elif eng == "period":
            periods = r["periods"]
            x = [p["hours"] for p in periods]
            best = periods[0]
            self.visual.setText("ROTATION SCREEN   /   LOMB–SCARGLE PEAKS")
            self.chartTitle.setText("HARMONIC ASSIGNMENTS")
            self.key.setText("Lower scatter favours a tighter fold")
            for g, k, title, color in [
                (self.centralplot, "power", "Power", MINT),
                (self.mainplot, "fourier_rms", "Fourier RMS", BLUE),
                (self.lower, "pdm", "PDM", GOLD),
            ]:
                self.draw(
                    g,
                    x,
                    [p[k] for p in periods],
                    "Trial period (h)",
                    title,
                    color,
                    True,
                )
            self.fields(
                [
                    ("STRONGEST ASSIGNMENT", None),
                    ("Period", f"{best['hours']:.6f} h"),
                    ("Harmonic", best["harmonic"]),
                    ("Phase coverage", f"{best['coverage']:.0%}"),
                    ("Samples", r["points"]),
                    ("Assignments", len(periods)),
                ]
            )
            self.properties.layout().addWidget(hint(r["limitations"]))
            self.properties.layout().addWidget(
                btn("Set up shape fit", lambda: self.choose(self.k, "Parallax"))
            )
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
                    (
                        "LS peak" if eng != "transit" else "Period",
                        f"{r['period_d']:.6f} d",
                    ),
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
                if doc["params"].get("mask"):
                    self.fields(
                        [
                            ("Masked dips", f"{doc['params']['mask'][0]:.6f} d"),
                            (
                                "Masked samples",
                                str(np.count_nonzero(self.t["used"] == 0)),
                            ),
                        ]
                    )
                else:
                    self.controls.layout().addWidget(
                        btn("Search outside dips…", self.outside_dips)
                    )
                for flag in r["flags"]:
                    a = label(flag)
                    a.setWordWrap(True)
                    a.setStyleSheet("color:" + GOLD)
                    self.properties.layout().addWidget(a)
                self.draw(
                    self.centralplot,
                    self.t["phase"][self.t["used"] == 1],
                    self.t["observed"][self.t["used"] == 1],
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
            elif eng == "flare":
                self.visual.setText("FLARE SEARCH   /   CANDIDATES")
                self.fields(
                    [
                        ("TRANSIENTS", None),
                        ("Brightenings", len(r["events"])),
                        ("Inverted controls", len(r["negative_events"])),
                        ("Peak score", f"{r['score']:.1f}"),
                    ]
                )
                if r["events"]:
                    picks = combo(
                        [
                            f"#{n + 1}   +{ev['excess_pct']:.2f}%"
                            for n, ev in enumerate(r["events"])
                        ]
                    )
                    self.controls.layout().addWidget(picks)
                    detail = hint("")
                    self.properties.layout().addWidget(detail)

                    def show_peak(index):
                        ev = r["events"][index]
                        dt = (self.t["bjd_tdb"] - ev["time"]) * 1440
                        width = max(
                            20.0, ev["span_min"] * 1.3, 10 * np.median(np.diff(dt))
                        )
                        use = (dt >= -width) & (dt <= 1.5 * width)
                        self.draw(
                            self.centralplot,
                            dt[use],
                            100 * (self.t["observed"][use] - 1),
                            "Minutes from brightest sample",
                            "Excess (%)",
                            GOLD,
                            True,
                        )
                        warning = "  ·  ".join(ev.get("flags", []))
                        detail.setText(
                            warning
                            + ("\n" if warning else "")
                            + f"Peak BJD TDB {ev['time']:.6f}\n{ev['points']} samples over {ev['span_min']:.1f} min above threshold. Check for blending and detector artifacts."
                        )

                    picks.currentIndexChanged.connect(show_peak)
                    show_peak(0)
                else:
                    self.draw(
                        self.centralplot,
                        self.t["bjd_tdb"] - self.t["bjd_tdb"][0],
                        self.t["robust_z"],
                        "Elapsed days",
                        "Robust z",
                        GOLD,
                        True,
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

    def closeEvent(self, e):
        if self.proc:
            self.abort()
            self.proc.waitForFinished(1500) if self.proc else None
        self.settings.setValue(
            "lastPage",
            next(
                k for k, v in self.sections.items() if v == self.pages.currentWidget()
            ),
        )
        self.settings.setValue("lastTarget", self.k)
        self.settings.setValue("layout", self.research.saveState())
        self.settings.sync()
        super().closeEvent(e)


def app():
    a = W.QApplication.instance() or W.QApplication(sys.argv[:1])
    a.setApplicationName("Kepler")
    a.setStyle("Fusion")
    a.setStyleSheet(STYLE)
    pg.setConfigOptions(antialias=True)
    return a


def start(page=None):
    from . import instances

    with instances.lock("desktop") as primary:
        request = s.ROOT / "desktop-activate"
        if not primary:
            request.write_text(page or "Instances")
            return 0
        a = app()
        w = Workstation(page)

        def activate():
            try:
                section = request.read_text()
                request.unlink()
            except FileNotFoundError:
                return
            if section in w.nav:
                w.navigate(section)
            if w.isMinimized():
                w.showNormal()
            w.show()
            w.raise_()
            w.activateWindow()

        timer = QTimer(w)
        timer.timeout.connect(activate)
        timer.start(600)
        w.show()
        activate()
        instances.ensure_running()
        return a.exec()
