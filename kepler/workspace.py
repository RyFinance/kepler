"""Navigation help and local preferences shared across Kepler workspaces."""

from PySide6 import QtWidgets as W
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices

from . import store as s
from .desktop import btn, combo, hint, label, panel, row, scroll


def sheet(*widgets):
    frame = W.QFrame()
    frame.setObjectName("sheet")
    layout = W.QVBoxLayout(frame)
    layout.setContentsMargins(18, 15, 18, 15)
    layout.setSpacing(10)
    for w in widgets:
        if w is None:
            layout.addStretch()
        else:
            layout.addWidget(w)
    return frame


class Guide(W.QScrollArea):
    def __init__(self, host):
        super().__init__()
        self.setWidgetResizable(True)
        self.host = host
        self.counts = label("", "value")
        self.counts.setWordWrap(False)

        def lesson(title, body, action, handler):
            return sheet(
                label(title, "heading"), hint(body), None, btn(action, handler)
            )

        grid = W.QGridLayout()
        for i, entry in enumerate(
            [
                (
                    "01    /    ASTEROID SHAPE",
                    "Compare the brightness of Eunomia as it rotates. Click a measurement to see the fitted shape from that viewing direction. Held curves test prediction. A lower RMS error means a closer fit, but thickness can still be uncertain.",
                    "Set up Parallax",
                    lambda: host.choose("eunomia", "Parallax"),
                ),
                (
                    "02    /    ROTATION PERIOD",
                    "Screen Eunomia for repeated brightness changes. Compare peaks, harmonics and phase dispersion (PDM). Two similar faces can produce two peaks per turn. Check a shape fit before accepting the strongest period.",
                    "Set up Period",
                    lambda: host.choose("eunomia", "Period"),
                ),
                (
                    "03    /    TRANSITS",
                    "Search TrES-2 b for regular dips. Phase stacks observations from different cycles. Check the event count, odd and even depths, and secondary eclipse flag before interpreting a high signal-to-noise ratio.",
                    "Set up Transit",
                    lambda: host.choose("tres2", "Transit"),
                ),
                (
                    "04    /    VARIABILITY",
                    "Find unusual changes in TrES-2 b. Robust z measures distance from typical brightness in units of scatter. Check the original light curve for gaps, instrument effects and repeated transits.",
                    "Set up Anomaly",
                    lambda: host.choose("tres2", "Anomaly"),
                ),
                (
                    "05    /    MOVING OBJECTS",
                    "Blink five dated ZTF frames. Compare the linked centroids with the predicted track of Hecuba. Residuals measure departures from linear motion. Only the bundled Hecuba sequence includes this positional check.",
                    "Set up Track",
                    lambda: host.choose("hecuba", "Track"),
                ),
                (
                    "06    /    DISCOVERY",
                    "Select local observations, choose a method and set a cutoff. Each task runs separately. Review flags and catalogue context, inspect the full evidence, then return to save a decision. An empty shortlist is valid.",
                    "Build a campaign",
                    host.discovery,
                ),
                (
                    "07    /    STELLAR FLARES",
                    "Enter a TESS target and sector. Run Flare, then switch between peaks above the plot. Compare the two-minute and 20-second data when available. Both sample the same telescope exposures. Gaps can hide short bursts.",
                    "Retrieve TESS data",
                    host.tess_target,
                ),
            ]
        ):
            grid.addWidget(lesson(*entry), i // 3, i % 3)
        for i in range(3):
            grid.setColumnStretch(i, 1)
        lessons = W.QWidget()
        lessons.setLayout(grid)
        self.setWidget(
            panel(
                row(
                    label("What would you like to investigate?", "title"),
                    None,
                    self.counts,
                ),
                hint(
                    "Choose a worked example below. Check Parameters in Research, then select Run analysis. Kepler retrieves missing observations from the public archive and reuses local copies. The examples use known targets."
                ),
                lessons,
                sheet(
                    label("EXPLORE IN 3D    /    ⌘2", "heading"),
                    hint(
                        "Double-click a planet to follow it. Drag to orbit, Shift-drag to pan and scroll to zoom. Press 1–5 for scales from inner planets to the Milky Way. Space controls time. The planets are enlarged at a distance. The galactic disk illustrates structure. For a small body, use JPL orbit to add its two-body path at the catalogue epoch."
                    ),
                    row(
                        btn("Open 3D Atlas", host.universe),
                        btn("Look up a JPL orbit", host.orbit),
                        None,
                    ),
                ),
                sheet(
                    label("YOUR RESEARCH RECORD    /    ⌘1", "heading"),
                    hint(
                        "Select a run in Experiment history. Inspector shows the fitted result. Parameters affect your next run. Evidence lists assumptions, inputs and settings. Sources shows archive links and checksums. Export package writes a reproducible copy with data and plots."
                    ),
                    hint(
                        "Import accepts DAMIT photometry, PDCSAP light curves (lc), CSV with bjd_tdb, flux, error and quality columns, or dated FITS images with a sky coordinate solution. Keep all frames of a sequence together."
                    ),
                    row(
                        btn("Import observations", host.import_data),
                        btn(
                            "Open local library",
                            lambda: QDesktopServices.openUrl(
                                QUrl.fromLocalFile(str(s.ROOT))
                            ),
                        ),
                        None,
                    ),
                ),
                hint(
                    "⌘1  Research      ⌘2  3D Atlas      ⌘3  Discovery      ⌘K  Commands      ⌘,  Settings      ⌘/  Guide"
                ),
                None,
                gap=14,
                margin=24,
            )
        )

    def refresh(self):
        self.counts.setText(
            f"{len(s.listing('dataset'))} datasets    /    {len(s.listing('run'))} runs"
        )


class Preferences(W.QDialog):
    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.setWindowTitle("Kepler settings")
        self.resize(565, 610)
        self.startup = combo(["Last workspace", *host.nav])
        self.compact = W.QCheckBox("Compact controls")
        self.labels = W.QCheckBox("Names")
        self.paths = W.QCheckBox("Orbits and distance guides")
        self.speed = combo(["−30", "−1", "1", "8", "30", "90"])
        self.refresh = W.QSpinBox()
        self.refresh.setRange(1, 60)
        self.refresh.setSuffix(" s")
        self.threshold = W.QDoubleSpinBox()
        self.threshold.setRange(0, 100000)
        self.path = W.QLineEdit()
        self.path.setReadOnly(True)
        self.path.setPlaceholderText("Choose on first export")
        self.defaults(False)
        layout = W.QVBoxLayout(self)
        layout.addWidget(
            scroll(
                panel(
                    label("Workspace", "title"),
                    row(label("Open at launch"), None, self.startup),
                    row(
                        self.compact,
                        None,
                        btn("Reset research layout", self.reset_layout),
                    ),
                    label("3D ATLAS", "heading"),
                    row(self.labels, self.paths, None),
                    row(label("Playback speed in days per second"), None, self.speed),
                    label("DISCOVERY", "heading"),
                    row(label("Update active campaign every"), None, self.refresh),
                    row(label("Default transit S/N cutoff"), None, self.threshold),
                    hint(
                        "Changing the cutoff affects new campaigns only. Keep using Parameters in Research for individual fits."
                    ),
                    label("FILES", "heading"),
                    row(self.path, btn("Export folder…", self.folder)),
                    hint(f"Local library   {s.ROOT}"),
                    None,
                    margin=12,
                )
            )
        )
        layout.addWidget(
            row(
                btn("Defaults", lambda: self.defaults(True)),
                None,
                btn("Cancel", self.reject),
                btn("Save settings", self.save, True),
            )
        )

    def defaults(self, reset):
        def read(k, v):
            return v if reset else self.host.settings.value(k, v, type=type(v))

        self.startup.setCurrentText(read("startup", "Last workspace"))
        self.compact.setChecked(read("compact", False))
        self.labels.setChecked(read("atlasLabels", True))
        self.paths.setChecked(read("atlasPaths", True))
        self.speed.setCurrentIndex(read("speed", 3))
        self.refresh.setValue(read("interval", 3))
        self.threshold.setValue(read("transitCut", 7.0))
        self.path.setText(read("exportDir", ""))

    def reset_layout(self):
        self.host.reset_layout()
        self.reject()

    def folder(self):
        path = W.QFileDialog.getExistingDirectory(
            self, "Choose export folder", self.path.text()
        )
        if path:
            self.path.setText(path)

    def save(self):
        for key, value in dict(
            startup=self.startup.currentText(),
            compact=self.compact.isChecked(),
            atlasPaths=self.paths.isChecked(),
            atlasLabels=self.labels.isChecked(),
            speed=self.speed.currentIndex(),
            interval=self.refresh.value(),
            transitCut=self.threshold.value(),
            exportDir=self.path.text(),
        ).items():
            self.host.settings.setValue(key, value)
        self.host.settings.sync()
        self.host.apply_preferences()
        self.accept()


class Commands(W.QDialog):
    """Substring search across actions, targets and stored runs."""

    def __init__(self, host):
        super().__init__(host)
        self.setWindowTitle("Find in Kepler")
        self.resize(575, 450)
        self.search = W.QLineEdit()
        self.search.setPlaceholderText("Search commands, targets, run IDs or methods…")
        self.list = W.QListWidget()
        self.entries = []
        for name, action in host.actions.items():
            if not action.isEnabled() or name == "Command search":
                continue
            self.entries.append(
                (name + "    " + action.shortcut().toString(), action.trigger)
            )

        def target(key):
            host.navigate("Research")
            host.find.clear()
            host.catalogue(key)

        for i in range(host.targets.count()):
            a = host.targets.item(i)
            self.entries.append(
                (
                    "Target    /    " + a.text()[4:],
                    lambda k=a.data(Qt.UserRole): target(k),
                )
            )

        def run(rid):
            host.navigate("Research")
            host.find.clear()
            host.open_run(rid)

        for m in s.listing("run"):
            self.entries.append(
                (
                    f"{m['engine'].title()}    /    {m['name']}    ·    {m['id']}",
                    lambda rid=m["id"]: run(rid),
                )
            )
        self.search.textChanged.connect(self.filter)
        self.list.itemActivated.connect(lambda _: self.execute())
        self.search.returnPressed.connect(self.execute)
        layout = W.QVBoxLayout(self)
        layout.addWidget(self.search)
        layout.addWidget(self.list)
        self.filter("")
        self.search.setFocus()

    def filter(self, text):
        words = text.casefold().split()
        self.list.clear()
        self.matched = []
        for title, fn in self.entries:
            if all(word in title.casefold() for word in words):
                self.list.addItem(title)
                self.matched.append(fn)
        if self.matched:
            self.list.setCurrentRow(0)

    def execute(self):
        i = self.list.currentRow()
        if i >= 0:
            self.accept()
            self.matched[i]()
