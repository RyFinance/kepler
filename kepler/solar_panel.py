"""Solar System desk. All network and fitting work stays outside the UI thread."""

import base64
import json
import sys

import numpy as np
from astropy.time import Time
from PySide6 import QtWidgets as W
from PySide6.QtCore import QProcess, Qt, QTimer
from PySide6.QtGui import QImage, QPixmap

from . import solar_worker as worker
from .desktop import btn, clear, label, panel, plot, row
from .view import BLUE, GOLD, MINT


def table(headers):
    view = W.QTreeWidget()
    view.setHeaderLabels(headers)
    view.setRootIsDecorated(False)
    view.setStyleSheet("QTreeWidget {alternate-background-color:#141e29}")
    view.setAlternatingRowColors(True)
    view.header().setSectionResizeMode(W.QHeaderView.ResizeToContents)
    return view


def add(view, values, value=None):
    entry = W.QTreeWidgetItem([str(x) for x in values])
    entry.setData(0, Qt.UserRole, value)
    view.addTopLevelItem(entry)
    return entry


def utc(jd):
    return Time(jd, format="jd", scale="utc").isot.replace("T", " ")[:19]


class SolarPanel(W.QWidget):
    def __init__(self):
        super().__init__()
        self.proc = None
        self.version = None
        self.health = label("", "value")
        self.feedback = label("", "muted")
        self.feedback.setWordWrap(True)
        self.tabs = W.QTabWidget()
        self.history = table(["Observation", "Tracks", "State"])
        self.history.currentItemChanged.connect(self.load)
        self.tracks = W.QComboBox()
        self.tracks.currentIndexChanged.connect(self.draw)
        self.selection = []
        self.motion = plot()
        self.motion.setLabel("bottom", "East offset", units="arcsec")
        self.motion.setLabel("left", "North offset", units="arcsec")
        self.motion.setAspectLocked(True)
        self.images = row()
        self.measurements = table(
            ["UTC midpoint", "RA °", "Dec °", "Filter S/N", "Residual ″", "Frame"]
        )
        self.measurements.setMinimumHeight(186)
        self.quality = label("Select an observation", "value")
        self.quality.setWordWrap(True)
        self.track_info = label("", "muted")
        self.track_info.setWordWrap(True)
        self.open_body = btn("Inspect orbit", self.inspect_selected)
        self.open_body.setEnabled(False)
        detail = panel(
            row(self.tracks, self.open_body),
            self.quality,
            self.motion,
            self.images,
            self.measurements,
            self.track_info,
        )
        split = W.QSplitter()
        split.addWidget(self.history)
        split.addWidget(detail)
        split.setSizes([300, 720])
        self.tabs.addTab(split, "Moving sources")
        self.watch = table(
            [
                "JPL designation",
                "Approach · TDB",
                "AU",
                "3σ min",
                "3σ max",
                "± time (3σ)",
                "km/s",
            ]
        )
        self.watch.itemActivated.connect(
            lambda item, _: self.run("inspect", item.data(0, Qt.UserRole))
        )
        self.asof = label("No snapshot yet", "value")
        self.tabs.addTab(
            panel(
                row(
                    self.asof,
                    None,
                    btn("Refresh JPL", lambda: self.run("watch", "--refresh")),
                ),
                self.watch,
                label(
                    "Double-click to inspect an orbit. Nominal close approaches carry uncertainty. No impact assessment.",
                    "muted",
                ),
            ),
            "Earth approaches",
        )
        self.target = W.QLineEdit("108")
        self.target.setPlaceholderText("Designation or comet name")
        self.body = label("Select a saved solution or query JPL.", "value")
        self.body.setWordWrap(True)
        self.orbit = plot()
        self.orbit.setAspectLocked(True)
        for axis, coord in (("left", "Y"), ("bottom", "X")):
            self.orbit.setLabel(axis, f"Ecliptic {coord}", units="AU")
        self.elements = table(["Element", "Value", "1σ", "Unit"])
        self.elements.setMinimumHeight(182)
        self.solutions = W.QComboBox()
        self.solutions.currentIndexChanged.connect(self.show_orbit)
        self.tabs.addTab(
            panel(
                row(
                    self.solutions,
                    self.target,
                    btn(
                        "Look up",
                        lambda: self.run(
                            "inspect", self.target.text().strip(), "--refresh"
                        ),
                    ),
                ),
                row(
                    label("Use the date above for a targeted archive search.", "muted"),
                    None,
                    btn(
                        "Search predicted path",
                        lambda: self.run(
                            "recover",
                            self.target.text().strip(),
                            "--params",
                            json.dumps(dict(start=self.start.text())),
                        ),
                    ),
                ),
                self.body,
                self.orbit,
                self.elements,
                label(
                    "JPL osculating orbit at solution epoch · projected onto J2000 ecliptic · Sun in gold",
                    "muted",
                ),
            ),
            "Orbit inspector",
        )
        self.results = table(["Experiment", "Input", "Result", "Interpretation"])
        self.tabs.addTab(
            panel(
                row(
                    label("Recovery checks", "title"),
                    None,
                    btn(
                        "Inject into Hecuba", lambda: self.run("calibrate", "--refresh")
                    ),
                    btn(
                        "Test selected orbit",
                        lambda: self.run(
                            "benchmark", self.target.text().strip(), "--refresh"
                        ),
                    ),
                ),
                label(
                    "Injections use image copies. Orbit tests use predicted JPL positions. The final exposure or night is withheld.",
                    "muted",
                ),
                self.results,
            ),
            "Validation",
        )
        self.flux = table(
            [
                "Target",
                "UTC midpoint",
                "Quality",
                "Flux · counts",
                "Local contrast",
                "Controls as bright",
            ]
        )
        self.tabs.addTab(
            panel(
                label("Brightness at predicted positions", "title"),
                label(
                    "32 displaced control apertures per frame. A bright pixel can come from another source. These measurements do not identify a body.",
                    "muted",
                ),
                self.flux,
            ),
            "Photometry",
        )
        self.tasks = table(["Job", "Type", "State", "Last change · UTC", "Details"])
        self.tasks.itemActivated.connect(self.retry)
        self.tabs.addTab(
            panel(
                self.tasks,
                label("Double-click a waiting or failed job to retry.", "muted"),
            ),
            "Queue",
        )
        self.ra, self.dec, self.start = (
            W.QLineEdit("163.344"),
            W.QLineEdit("9.137"),
            W.QLineEdit("2019-01-28"),
        )
        for box in (self.ra, self.dec, self.start):
            box.setMaximumWidth(125)
        self.days = W.QSpinBox()
        self.days.setRange(1, 100)
        self.days.setPrefix("Days   ")
        controls = row(
            label("ZTF   /   RA °"),
            self.ra,
            label("Dec °"),
            self.dec,
            label("From"),
            self.start,
            self.days,
            btn("Search field", self.scan, True),
            btn("Check Hecuba", lambda: self.run("cached", "hecuba")),
            None,
        )
        header = row(
            label("Solar System", "title"),
            self.health,
            None,
            btn("Start", lambda: self.run("start"), True),
            btn("Pause", lambda: self.run("pause")),
            btn("Refresh", lambda: self.refresh(True)),
        )
        layout = W.QVBoxLayout(self)
        for widget in (header, controls, self.tabs, self.feedback):
            layout.addWidget(widget)
        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self.isVisible() and self.refresh())
        self.timer.start(5000)
        self.refresh()

    def scan(self):
        try:
            params = dict(
                ra=float(self.ra.text()),
                dec=float(self.dec.text()),
                start=self.start.text(),
                days=self.days.value(),
            )
        except ValueError:
            self.feedback.setText("Enter decimal degrees for RA and Dec.")
            return
        self.run("scan", "--params", json.dumps(params))

    def run(self, *args):
        if self.proc:
            self.feedback.setText("Waiting for the current request.")
            return
        self.feedback.setText("Working · " + " ".join(args[:2]))
        self.proc = QProcess(self)
        self.proc.finished.connect(self.finish)
        self.proc.start(sys.executable, ["-m", "kepler.cli", "solar", *args])

    def finish(self, *_):
        proc, self.proc = self.proc, None
        try:
            result = json.loads(bytes(proc.readAllStandardOutput()))
            state = result.get("state", "Updated")
            self.feedback.setText(f"{state}   {result.get('note', '')}")
            self.refresh(True)
            if result.get("kind") == "inspect" and state == "done":
                self.tabs.setCurrentIndex(2)
                self.solutions.setCurrentIndex(self.solutions.findData(result["id"]))
            elif result.get("kind") in ("calibrate", "benchmark", "fit"):
                self.tabs.setCurrentIndex(3)
            elif result.get("kind") in ("scan", "cached", "recover"):
                self.tabs.setCurrentIndex(0)
                self.select(result["id"])
        except ValueError:
            self.feedback.setText(
                bytes(proc.readAllStandardError()).decode(errors="replace")[-260:]
            )
        proc.deleteLater()

    def retry(self, item, _):
        if item.text(2) in ("waiting", "failed"):
            self.run("retry", item.text(0))

    def select(self, key):
        for i in range(self.history.topLevelItemCount()):
            entry = self.history.topLevelItem(i)
            if entry.data(0, Qt.UserRole) == key:
                self.history.setCurrentItem(entry)
                return
        if self.history.topLevelItemCount():
            self.history.setCurrentItem(self.history.topLevelItem(0))

    def refresh(self, force=False):
        info = worker.status()
        self.health.setText(
            ("Running" if info["active"] else "Stopped")
            + "   /   "
            + info["message"][:66]
        )
        if info["jobs"] == self.version and not force:
            return
        self.version = info["jobs"]
        prior = self.history.currentItem()
        key = prior.data(0, Qt.UserRole) if prior else None
        body = self.solutions.currentData()
        typed = self.target.text() if self.target.hasFocus() else None
        self.solutions.clear()
        self.tasks.clear()
        self.results.clear()
        self.flux.clear()
        self.history.clear()
        for j in info["jobs"]:
            add(
                self.tasks,
                [
                    j["id"],
                    j["kind"],
                    j["state"],
                    j["updated"][:19],
                    j["note"] or j["target"] or "",
                ],
            )
            if j["kind"] in ("scan", "cached", "recover"):
                job = worker.get(j["id"])
                for measurement in (
                    (job["result"] or {}).get("forced", {}).get("rows", [])
                ):
                    m = measurement
                    add(
                        self.flux,
                        [
                            j["target"],
                            utc(m["jd_utc"]),
                            m["quality"],
                            f"{m['flux_counts']:.1f}" if "flux_counts" in m else "–",
                            f"{m['contrast']:.2f}" if "contrast" in m else "–",
                            f"{m['controls_as_bright']} / {m['controls']}"
                            if "controls_as_bright" in m
                            else "–",
                        ],
                    )
                field = job["args"].get("field")
                title = j["target"] or f"{field['ra']:.3f}°  {field['dec']:+.3f}°"
                entry = add(
                    self.history,
                    [
                        title,
                        j["tracks"] if j["tracks"] is not None else "–",
                        j["state"],
                    ],
                    j["id"],
                )
                entry.setToolTip(0, str(j["night"] or job["args"]) + "  ·  " + j["id"])
            elif j["kind"] == "inspect" and j["state"] == "done":
                self.solutions.addItem(j["target"], j["id"])
            elif (
                j["kind"] in ("calibrate", "benchmark", "fit") and j["state"] == "done"
            ):
                data = worker.get(j["id"])["result"]
                if j["kind"] == "calibrate":
                    for level in data["levels"]:
                        add(
                            self.results,
                            [
                                "ZTF injection",
                                f"{level['peak_sky_sigma']} σ peak",
                                f"{level['held_out_recoveries']} / {data['trials_per_level']}",
                                "Unmodified control"
                                if not level["peak_sky_sigma"]
                                else "Recovered through withheld exposure",
                            ],
                        )
                else:
                    fit = data.get("fit", data)
                    worst = max(p["error_arcsec"] for p in fit["predictions"])
                    add(
                        self.results,
                        [
                            "JPL model" if "fit" in data else "Proposed arc",
                            j["target"] or j["id"],
                            fit["validation"],
                            f"Worst withheld residual {worst:.4f}″",
                        ],
                    )
            elif j["kind"] == "watch":
                data = worker.get(j["id"])["result"]
                if data:
                    self.watch.clear()
                    self.asof.setText(
                        f"{len(data['rows'])} approaches within 0.05 AU   /   fetched {data['source']['acquired'][:16]} UTC"
                    )
                    for r in data["rows"]:
                        add(
                            self.watch,
                            [
                                r["des"],
                                r["cd"],
                                *(
                                    f"{r[k]:.6f}"
                                    for k in ("dist", "dist_min", "dist_max")
                                ),
                                r["t_sigma_f"],
                                f"{r['v_rel']:.2f}",
                            ],
                            r["des"],
                        )
        if key is None:
            key = next((j["id"] for j in info["jobs"] if j["tracks"]), None)
        self.select(key)
        self.solutions.setCurrentIndex(max(0, self.solutions.findData(body)))
        if typed is not None:
            self.target.setText(typed)

    def load(self, item, *_):
        if not item:
            return
        job = worker.get(item.data(0, Qt.UserRole))
        data = job["result"] or {}
        self.tracks.clear()
        self.selection = data.get("tracks", [])
        for t in self.selection:
            self.tracks.addItem(
                f"{t['rank']:.1f}   /   {t.get('name', t['classification'])}"
            )
        if not self.selection:
            self.draw(-1)
            self.quality.setText(
                job["note"]
                or (
                    "No suitable night"
                    if not data.get("sources")
                    else f"No linked sources across {len(data['sources'])} exposures"
                )
                if data
                else job["state"]
            )

    def draw(self, index):
        self.motion.clear()
        self.motion.enableAutoRange()
        self.measurements.clear()
        self.track_info.clear()
        self.open_body.setEnabled(False)
        clear(self.images.layout())
        if index < 0:
            return
        t = self.selection[index]
        self.open_body.setEnabled("designation" in t or "name" in t)
        self.quality.setText(
            f"{t['classification']}   /   {t['speed_arcsec_h']:.2f} ″/h   /   fit RMS {t['rms_arcsec']:.3f}″   /   withheld {t['validation']}"
        )
        obs = t["observations"]
        from astropy.coordinates import SkyCoord

        def sky(p):
            return SkyCoord(p["ra_deg"], p["dec_deg"], unit="deg")

        origin = sky(obs[0]["prediction"])
        self.motion.plot(
            *np.array(
                [
                    [
                        v.arcsec
                        for v in origin.spherical_offsets_to(sky(o["prediction"]))
                    ]
                    for o in obs
                ]
            ).T,
            pen=BLUE,
        )
        for o in obs:
            measured = o["detected"]
            if measured:
                x, y = origin.spherical_offsets_to(sky(o))
                self.motion.plot(
                    [x.arcsec],
                    [y.arcsec],
                    symbol="o",
                    symbolBrush=GOLD if o["held_out"] else MINT,
                    pen=None,
                )
            add(
                self.measurements,
                [
                    utc(o["jd_utc"]),
                    *(
                        [f"{o[k]:.6f}" for k in ("ra_deg", "dec_deg")]
                        + [f"{o['filter_snr']:.1f}", f"{o['residual_arcsec']:.3f}"]
                        if measured
                        else ["–"] * 4
                    ),
                    ("held out" if o["held_out"] else "fit")
                    if measured
                    else o["quality"] + " · gap",
                ],
            )
            if "stamp" in o:
                raw = base64.b64decode(o["stamp"])
                thumb = label("")
                thumb.setPixmap(
                    QPixmap.fromImage(
                        QImage(raw, 25, 25, 25, QImage.Format_Grayscale8)
                    ).scaled(60, 60)
                )
                thumb.setToolTip(
                    f"Frame {o['frame']} · {o['quality']} · detector pixels"
                )
                self.images.layout().addWidget(thumb)
        r = t["recovery"]
        self.track_info.setText(
            f"Short extrapolation to {utc(r['jd_utc'])} UTC   /   {r['ra_deg']:.5f}°, {r['dec_deg']:+.5f}°   /   linear σ {r['linear_sigma_arcsec']:.2f}″\n"
            "Blue shows the fit. Gold marks a withheld detection. Unmatched tracks need independent observations."
        )

    def inspect_selected(self):
        t = self.selection[self.tracks.currentIndex()]
        self.run("inspect", t.get("designation") or t["name"].split()[0])

    def show_orbit(self, index):
        if index < 0:
            return
        data = worker.get(self.solutions.itemData(index))["result"]
        obj, orb = data["object"], data["orbit"]
        self.target.setText(obj["des"])
        self.body.setText(
            f"{obj['fullname']}   /   {obj['orbit_class']['name']}   /   epoch JD {orb['epoch']} TDB\n"
            f"{orb.get('n_obs_used')} measurements   ·   arc {orb.get('data_arc')} d   ·   condition code {orb.get('condition_code')}   ·   solution {orb['orbit_id']}"
        )
        self.orbit.clear()
        self.elements.clear()
        for el in orb["elements"]:
            add(
                self.elements,
                [
                    el["name"],
                    el["value"],
                    el.get("sigma") or "–",
                    el.get("units") or "",
                ],
            )
        if data["geometry"]:
            x, y, _ = np.array(data["geometry"]["path_au"]).T
            self.orbit.plot(x, y, pen=BLUE)
            self.orbit.plot([0], [0], symbol="o", symbolBrush=GOLD)
            x, y, _ = data["geometry"]["position_au"]
            self.orbit.plot([x], [y], symbol="o", symbolBrush=MINT)
            self.orbit.autoRange()
        else:
            self.body.setText(self.body.text() + "   ·   no bound ellipse")
