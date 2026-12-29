"""Local campaign builder, progress view and human review queue."""

import csv
import json
import math

import numpy as np
import pyqtgraph as pg
from PySide6 import QtWidgets as W
from PySide6.QtCore import QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QColor

from . import lab
from . import store as s
from .desktop import (
    PARAMETERS,
    btn,
    clear,
    combo,
    hint,
    item,
    label,
    methods,
    panel,
    plot,
    row,
    scroll,
)
from .view import GOLD, MINT

# Each objective uses a single interpretable metric. Never compare units across engines.
METRICS = {
    "Transit": (
        "Box S/N",
        7.0,
        "Find periodic dips. Inspect parity, secondary eclipses and event coverage.",
    ),
    "Flare": (
        "Peak score",
        0.0,
        "Find sharp brightenings with a resolved tail. Check inverted controls and inspect individual events in Research.",
    ),
    "Anomaly": (
        "Peak |z|",
        5.0,
        "Find clusters of unusual flux. One event can be an instrument artifact.",
    ),
    "Period": (
        "Peak power",
        0.0,
        "Screen asteroid rotation periods. Examine competing assignments and aliases.",
    ),
    "Parallax": (
        "Held RMS gain",
        0.0,
        "Fit asteroid shapes. Rank by reduction in held-out RMS relative to a constant.",
    ),
    "Track": (
        "Tracklets",
        0.0,
        "Link moving sources in FITS frames. Count linked tracks before checking identity.",
    ),
}


def last_review(candidate):
    return (candidate["reviews"] or [{"status": "Unreviewed", "note": ""}])[0]


def table(columns):
    t = W.QTableWidget(0, len(columns))
    t.setHorizontalHeaderLabels(columns)
    t.setSelectionBehavior(W.QAbstractItemView.SelectRows)
    t.setSelectionMode(W.QAbstractItemView.SingleSelection)
    t.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
    t.setShowGrid(False)
    t.setAlternatingRowColors(True)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(34)
    t.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
    t.horizontalHeader().setMinimumSectionSize(90)
    t.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    t.setMinimumHeight(110)
    return t


def cell(t, r, col, value, rid, color=None):
    entry = W.QTableWidgetItem()
    entry.setData(Qt.DisplayRole, value)
    entry.setData(Qt.UserRole, rid)
    entry.setToolTip(str(value))
    if color:
        entry.setForeground(QColor(color))
    t.setItem(r, col, entry)


def write_registry(path, job, candidates):
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "campaign",
                "run",
                "dataset",
                "finished_utc",
                "name",
                "method",
                "metric",
                "score",
                "catalogue",
                "flags",
                "decision",
                "note",
                "review_history_json",
            ]
        )
        for c in candidates:
            rec = s.get(c["run"], "run")
            review = last_review(c)
            values = [
                job,
                c["run"],
                rec["dataset"],
                rec["finished"],
                c["name"],
                c["engine"],
                METRICS[c["engine"].title()][0],
                c["score"],
                c["match"] or "",
                " | ".join(c["flags"]),
                review["status"],
                review["note"],
                json.dumps(c["reviews"], ensure_ascii=False),
            ]
            writer.writerow(
                [
                    "'" + x
                    if isinstance(x, str)
                    and x.lstrip().startswith(("=", "+", "-", "@"))
                    else x
                    for x in values
                ]
            )


class Discovery(W.QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.state = None
        self.drafts = {}
        self.candidates = {}
        self.loaded = None
        self.method = combo(list(METRICS))
        self.method.currentTextChanged.connect(self.objective)
        self.explain = hint("")
        self.title = W.QLineEdit()
        self.title.setPlaceholderText("Campaign name (optional)")
        self.sources = W.QListWidget()
        self.sources.setMinimumHeight(94)
        self.sources.itemChanged.connect(self.source_changed)
        self.source_search = W.QLineEdit()
        self.source_search.setPlaceholderText("Find dataset, TIC or ID")
        self.source_search.setClearButtonEnabled(True)
        self.source_search.textChanged.connect(self.filter_sources)
        self.source_prev = btn("‹", lambda: self.show_sources(self.offset - 32))
        self.source_next = btn("›", lambda: self.show_sources(self.offset + 32))
        self.source_range = label("")
        self.select_page = btn("Select page", lambda: self.check(True))
        self.chosen = {}
        self.catalog = {}
        self.offset = 0
        self.add = combo([])
        self.retrieve = btn("Retrieve", self.download)
        self.total = label("", "value")
        self.cut_name = label("")
        self.cut = W.QDoubleSpinBox()
        self.cut.setRange(0, 1e8)
        self.cut.setDecimals(5)
        self.extra = panel(margin=0)
        self.advanced = W.QPushButton("Search parameters")
        self.advanced.setCheckable(True)
        self.advanced.toggled.connect(self.extra.setVisible)
        self.extra.hide()
        self.start = btn("Start campaign", self.create, True)
        self.error = hint("")
        self.error.setStyleSheet("color:" + GOLD)
        self.error.hide()
        builder = panel(
            label("New campaign", "title"),
            self.title,
            self.method,
            self.explain,
            row(
                label("LOCAL DATA", "heading"),
                None,
                self.select_page,
                btn("None", lambda: self.check(False)),
            ),
            self.source_search,
            self.sources,
            row(self.source_prev, None, self.source_range, None, self.source_next),
            self.total,
            row(self.add, self.retrieve),
            row(self.cut_name, None, self.cut),
            self.advanced,
            self.extra,
            hint(
                "Scores must exceed the cutoff. One worker runs up to 32 tasks in order. It can continue after you close Kepler while your Mac is awake."
            ),
            self.error,
            self.start,
            gap=10,
            margin=16,
        )
        self.sources.setMaximumHeight(280)
        builder.layout().setStretchFactor(self.sources, 1)
        builder.setMinimumWidth(284)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.jobs = combo([])
        self.jobs.setSizeAdjustPolicy(W.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.jobs.setMinimumContentsLength(18)
        self.jobs.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Preferred)
        self.jobs.currentIndexChanged.connect(self.show_job)
        self.state_text = label("", "value")
        self.progress = W.QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(5)
        self.summary = hint("")
        self.pause = btn("Pause after task", lambda: self.control("paused"))
        self.resume = btn("Resume", lambda: self.control("resume"))
        self.cancel = btn("Cancel…", lambda: self.control("cancelled"))
        self.retry = btn("Retry errors", self.retry_failed)
        self.queue = table(["Target", "Method", "State", "Run ID"])
        self.queue.cellDoubleClicked.connect(lambda *_: self.inspect_task())
        self.queue.itemSelectionChanged.connect(self.task_details)
        self.task_info = W.QPlainTextEdit()
        self.task_info.setReadOnly(True)
        self.task_info.setMaximumHeight(160)
        self.task_open = btn("Inspect result", self.inspect_task)
        self.find = W.QLineEdit()
        self.find.setPlaceholderText("Filter target, method, flag or ID")
        self.find.textChanged.connect(self.filter)
        self.review_filter = combo(["All reviews", *lab.REVIEWS])
        self.review_filter.currentIndexChanged.connect(self.filter)
        self.flag_filter = combo(
            ["All results", "Flagged", "No flags", "No catalogue match"]
        )
        self.flag_filter.currentIndexChanged.connect(self.filter)
        self.export_btn = btn("Export CSV", self.export)
        self.results = table(
            ["Target", "Metric", "Score", "Catalogue", "Flags", "Review"]
        )
        self.results.itemSelectionChanged.connect(self.details)
        self.results.cellDoubleClicked.connect(lambda *_: self.inspect())
        self.results.horizontalHeader().setSortIndicator(2, Qt.DescendingOrder)
        self.empty = hint("")
        self.detail = hint("")
        self.history = W.QPlainTextEdit()
        self.history.setReadOnly(True)
        self.history.setMaximumHeight(74)
        self.history.setMinimumHeight(42)
        self.history.setPlaceholderText("No reviews for this run yet")
        self.decision = combo(lab.REVIEWS)
        self.note = W.QLineEdit()
        self.note.setPlaceholderText("Evidence, uncertainty or next check")
        self.note.setMaxLength(3000)
        self.note.textEdited.connect(self.draft)
        self.decision.activated.connect(self.draft)
        self.next = btn("Next unreviewed", self.next_review)
        self.inspect_btn = btn("Inspect in Research", self.inspect, True)
        self.save_btn = btn("Save review", self.save)
        self.preview = plot()
        self.preview.setMaximumHeight(172)
        self.preview.setSizePolicy(W.QSizePolicy.Expanding, W.QSizePolicy.Ignored)
        self.preview.setMinimumWidth(200)
        self.preview.setMouseEnabled(x=False, y=False)
        self.preview_title = label("", "value")
        self.detail.setMinimumWidth(200)
        evidence = row(
            self.preview, panel(self.preview_title, self.detail, self.history, margin=0)
        )
        evidence.layout().setStretch(0, 3)
        evidence.layout().setStretch(1, 2)
        self.review = panel(
            row(label("EVIDENCE", "heading"), None, self.next, self.inspect_btn),
            evidence,
            row(self.decision, self.note, self.save_btn),
            margin=0,
        )
        self.preview_title.setWordWrap(True)
        self.tabs = W.QTabWidget()
        self.tabs.addTab(
            panel(
                row(self.find, self.flag_filter, self.review_filter, self.export_btn),
                self.empty,
                self.results,
                self.review,
                gap=7,
            ),
            "Review queue",
        )
        self.tabs.addTab(
            panel(
                self.queue,
                row(label("TASK RECORD", "heading"), None, self.task_open),
                self.task_info,
            ),
            "All tasks",
        )
        self.board = panel(
            row(
                self.state_text, None, self.pause, self.resume, self.retry, self.cancel
            ),
            self.progress,
            self.summary,
            self.tabs,
            margin=0,
            gap=10,
        )
        self.welcome = panel(
            None,
            label("Start with local observations", "title"),
            hint(
                "Choose a search on the left. Retrieve observations or select data already on this Mac. Inspect the settings and start the campaign. You can also import your own files."
            ),
            row(
                btn("Import observations", host.import_data),
                btn("Read the guide", host.guide),
                None,
            ),
            None,
            margin=26,
        )
        main = panel(
            row(label("Discovery", "title"), self.jobs, btn("Refresh", self.enter)),
            self.welcome,
            self.board,
            gap=10,
            margin=14,
        )
        split = W.QSplitter()
        split.setChildrenCollapsible(False)
        left = scroll(builder)
        left.setMinimumWidth(306)
        split.addWidget(left)
        split.addWidget(main)
        split.setStretchFactor(1, 1)
        split.setSizes([335, 960])
        layout = W.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(split)
        self.apply_preferences()
        self.objective()
        self.first_entry = True

    def apply_preferences(self):
        self.timer.setInterval(self.host.settings.value("interval", 3, type=int) * 1000)
        if self.method.currentText() == "Transit":
            self.cut.setValue(self.host.settings.value("transitCut", 7.0, type=float))

    def enter(self):
        if not self.first_entry:
            self.load_sources()
        self.first_entry = False
        self.refresh_jobs()
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def objective(self):
        method = self.method.currentText()
        metric, cutoff, desc = METRICS[method]
        self.explain.setText(desc)
        self.cut_name.setText(metric + "  >")
        self.cut.setDecimals(
            0 if method == "Track" else 5 if method in ("Period", "Parallax") else 2
        )
        self.cut.setSingleStep(0.001 if method in ("Period", "Parallax") else 1.0)
        self.cut.setValue(
            self.host.settings.value("transitCut", 7.0, type=float)
            if method == "Transit"
            else cutoff
        )
        self.knobs = {}
        clear(self.extra.layout())
        for k, default, title in PARAMETERS[method]:
            if isinstance(default, bool):
                w = W.QCheckBox(title)
                self.extra.layout().addWidget(w)
            else:
                w = W.QLineEdit(str(default))
                w.setMaximumWidth(87)
                self.extra.layout().addWidget(row(label(title), None, w))
            self.knobs[k] = (w, type(default))
        self.error.hide()
        self.load_sources(reset=True)

    def use_target(self, ds, method, knobs, question):
        self.method.setCurrentText(method)
        rid = ds["id"]
        if rid not in self.catalog:
            self.catalog[rid] = (
                ds["name"] + "  ·  earlier snapshot",
                ds["created"],
                ds["key"],
            )
        self.chosen = {rid: None}
        with QSignalBlocker(self.source_search):
            self.source_search.setText(rid)
        self.filter_sources()
        for key, (widget, typ) in knobs.items():
            target = self.knobs[key][0]
            if typ is bool:
                target.setChecked(widget.isChecked())
            else:
                target.setText(widget.text())
        self.title.setText(question)
        self.advanced.setChecked(True)
        self.host.log(
            "Copied target and parameters. Add more datasets or start the campaign."
        )

    def load_sources(self, reset=False, new=None):
        method = self.method.currentText()
        cache = self.host.datasets.refresh()
        # Build Qt items for just one campaign-sized page. Checkboxes on other
        # pages and earlier snapshots keep their identity across refreshes.
        previous = self.catalog
        self.catalog = {
            d["id"]: (d["name"], d["created"], key)
            for key, d in cache.items()
            if method in methods(d["role"])
        }
        if reset:
            self.chosen = dict.fromkeys(self.catalog) if len(self.catalog) <= 32 else {}
            with QSignalBlocker(self.source_search):
                self.source_search.clear()
        else:
            for rid in self.chosen:
                if rid not in self.catalog:
                    name, created, key = previous[rid]
                    suffix = "  ·  earlier snapshot"
                    self.catalog[rid] = (
                        name.removesuffix(suffix) + suffix,
                        created,
                        key,
                    )
        if new in cache and cache[new]["id"] in self.catalog:
            rid = cache[new]["id"]
            if len(self.chosen) < 32:
                self.chosen[rid] = None
            with QSignalBlocker(self.source_search):
                self.source_search.setText(rid)
        self.filter_sources()
        self.add.clear()
        for k, name in s.NAMES.items():
            role = "lc" if k in s.STARS else "image" if k == "hecuba" else "damit"
            if method in methods(role) and k not in cache:
                self.add.addItem(name, k)
        self.add.setVisible(bool(self.add.count()))
        self.retrieve.setVisible(bool(self.add.count()))
        self.count()

    def download(self):
        def complete(data):
            self.load_sources(new=data["key"])
            self.host.catalogue(self.host.k)

        if self.add.currentData():
            self.host.call(["data", "download", self.add.currentData()], complete)

    def filter_sources(self):
        query = self.source_search.text().strip().casefold()
        self.matches = (
            [
                rid
                for rid, (name, _, key) in self.catalog.items()
                if query in f"{name} {key} {rid}".casefold()
            ]
            if query
            else list(self.catalog)
        )
        self.show_sources(0)

    def show_sources(self, offset):
        self.offset = offset
        self.page_ids = self.matches[offset : offset + 32]
        with QSignalBlocker(self.sources):
            self.sources.clear()
            for rid in self.page_ids:
                name, created, key = self.catalog[rid]
                entry = item(
                    self.sources, name, rid, f"{key}   /   {created}   /   {rid}"
                )
                entry.setCheckState(Qt.Checked if rid in self.chosen else Qt.Unchecked)
        end = offset + len(self.page_ids)
        self.source_range.setText(
            f"{offset + 1:,}–{end:,} of {len(self.matches):,}" if end else "No matches"
        )
        self.source_prev.setEnabled(offset > 0)
        self.source_next.setEnabled(end < len(self.matches))
        self.count()

    def source_changed(self, entry):
        rid = entry.data(Qt.UserRole)
        if entry.checkState() == Qt.Checked:
            if rid not in self.chosen and len(self.chosen) >= 32:
                with QSignalBlocker(self.sources):
                    entry.setCheckState(Qt.Unchecked)
                return
            self.chosen[rid] = None
        else:
            self.chosen.pop(rid, None)
        self.count()

    def check(self, on):
        if on:
            if len(self.chosen.keys() | set(self.page_ids)) > 32:
                return
            self.chosen.update(dict.fromkeys(self.page_ids))
        else:
            self.chosen.clear()
        self.show_sources(self.offset)

    def selected(self):
        return list(self.chosen)

    def count(self):
        n = len(self.chosen)
        self.total.setText(
            f"{n} selected   /   32 maximum"
            if self.catalog
            else "Retrieve a dataset to begin"
        )
        self.select_page.setEnabled(
            bool(self.page_ids) and len(self.chosen.keys() | set(self.page_ids)) <= 32
        )
        self.start.setEnabled(1 <= n <= 32)

    def submit(self, config):
        self.error.hide()
        try:
            j = lab.create(config)
            self.refresh_jobs(j)
            self.tabs.setCurrentIndex(1)
            self.find.clear()
            self.review_filter.setCurrentIndex(0)
            self.flag_filter.setCurrentIndex(0)
            lab.launch(j)
            self.host.log("Started campaign " + j)
        except (OSError, ValueError) as exc:
            self.error.setText(str(exc))
            self.error.show()

    def create(self):
        if not 1 <= len(self.selected()) <= 32:
            return
        method = self.method.currentText()
        try:
            params = {
                k: w.isChecked() if typ is bool else typ(w.text())
                for k, (w, typ) in self.knobs.items()
            }
            if not all(math.isfinite(x) for x in params.values()):
                raise ValueError
            if "low" in params and not 0 < params["low"] < params["high"]:
                raise ValueError
            if any(x < 0 for x in params.values()):
                raise ValueError
        except (ValueError, OverflowError):
            self.error.setText("Check numeric parameters and period bounds.")
            self.error.show()
            self.advanced.setChecked(True)
            return
        name = self.title.text().strip() or method + " search"
        tasks = [
            dict(engine=method.lower(), key=k, params=params, question=name)
            for k in self.selected()
        ]
        self.submit(
            dict(name=name, created=s.now(), tasks=tasks, threshold=self.cut.value())
        )

    def refresh_jobs(self, selected=None):
        selected = selected or self.jobs.currentData()
        self.jobs.blockSignals(True)
        self.jobs.clear()
        with s.db() as db:
            for j, config in db.execute(
                "select id,config from jobs order by rowid desc"
            ):
                cfg = json.loads(config)
                name = cfg.get("name") or cfg["tasks"][0]["engine"].title() + " search"
                self.jobs.addItem(f"{name}   ·   {j[:8]}", j)
        self.jobs.setCurrentIndex(max(0, self.jobs.findData(selected)))
        self.jobs.blockSignals(False)
        self.show_job()

    def poll(self):
        if self.state and (
            self.loaded or self.state["state"] in ("running", "ready", "paused")
        ):
            current = lab.campaign_record(self.state["id"])
            if any(
                self.state[k] != value for k, value in current.items()
            ) or self.loaded != lab.worker_active(current["id"]):
                self.show_job()

    def show_job(self):
        j = self.jobs.currentData()
        self.board.setVisible(bool(j))
        self.welcome.setVisible(not j)
        if not j:
            return
        try:
            st = lab.status(j)
        except (OSError, ValueError) as e:
            self.host.log("Unable to verify campaign evidence. " + str(e))
            self.board.hide()
            return
        live = lab.worker_active(j)
        if self.state == st and self.loaded == live:
            return
        self.loaded = live
        self.state = st
        state = st["state"]
        tasks = st["tasks"]
        cfg = st["config"]
        failed = sum(t[1] == "error" for t in tasks)
        done = sum(t[1] == "done" for t in tasks)
        self.progress.setRange(0, len(tasks))
        self.progress.setValue(done + failed)
        display = state
        if live and state in ("paused", "cancelled"):
            display = "Finishing task"
        if not live and state == "running":
            display = "Interrupted"
        self.state_text.setText(
            f"{display.upper()}   ·   {done + failed} / {len(tasks)}"
        )
        self.state_text.setToolTip(j)
        self.pause.setEnabled(state == "running" and live)
        self.resume.setEnabled(state in ("ready", "paused", "running") and not live)
        self.cancel.setEnabled(state in ("ready", "paused", "running"))
        self.retry.setVisible(bool(failed) and not live)
        self.summary.setText(
            f"{done} completed    ·    {failed} errors    ·    {len(st['candidates'])} above cutoff    ·    threshold > {cfg.get('threshold', 0):g}    /    Review before drawing conclusions."
        )
        current = self.current(self.queue)
        self.queue.setRowCount(len(tasks))
        index = 0
        for i, status, rid, error in tasks:
            task = cfg["tasks"][i]
            name = s.get(task["key"], "dataset")["name"]
            for k, value in enumerate([name, task["engine"].title(), status, rid]):
                cell(self.queue, i, k, value, rid, GOLD if error else None)
            if rid == current:
                index = i
        self.queue.selectRow(index)
        self.task_details()
        self.candidates = {c["run"]: c for c in st["candidates"]}
        self.filter()

    def control(self, state):
        j = self.jobs.currentData()
        if (
            state == "cancelled"
            and W.QMessageBox.question(
                self,
                "Cancel campaign?",
                "End this campaign after the current task? Completed evidence stays available. Cancelled campaigns cannot resume.",
            )
            != W.QMessageBox.Yes
        ):
            return
        try:
            if state == "resume":
                lab.launch(j)
            else:
                lab.control(j, state)
            self.show_job()
        except (OSError, ValueError) as exc:
            self.host.log(str(exc))

    def retry_failed(self):
        cfg = dict(self.state["config"])
        cfg["tasks"] = [
            dict(cfg["tasks"][i])
            for i, status, *_ in self.state["tasks"]
            if status == "error"
        ]
        cfg.update(
            name="Retry " + self.state["id"][:8],
            created=s.now(),
            parent=self.state["id"],
        )
        self.submit(cfg)

    def current(self, t):
        a = t.currentItem()
        return a.data(Qt.UserRole) if a else None

    def task_details(self):
        i = self.queue.currentRow()
        if not self.state or not 0 <= i < len(self.state["tasks"]):
            return
        _, state, rid, error = self.state["tasks"][i]
        task = self.state["config"]["tasks"][i]
        self.task_open.setEnabled(state == "done")
        self.task_info.setPlainText(
            (error + "\n" if error else "")
            + f"Campaign {self.state['id']}    /    Run {rid}\n"
            + json.dumps(task, indent=2, ensure_ascii=False)
        )

    def inspect_task(self):
        if self.task_open.isEnabled():
            self.open(self.current(self.queue))

    def open(self, rid):
        self.host.navigate("Research")
        self.host.find.clear()
        key = s.get(rid, "run")["key"]
        if not any(
            self.host.targets.item(i).data(Qt.UserRole) == key
            for i in range(self.host.targets.count())
        ):
            self.host.catalogue()
        self.host.open_run(rid)

    def filter(self):
        rid = self.current(self.results)
        text = self.find.text().strip().casefold()
        review = self.review_filter.currentText()
        rows = []
        for c in self.candidates.values():
            status = last_review(c)["status"]
            match = c["match"]
            if (
                text
                not in " ".join(
                    [c["run"], c["name"], c["engine"], match or "", *c["flags"]]
                ).casefold()
            ):
                continue
            if self.review_filter.currentIndex() and review != status:
                continue
            if not [
                True,
                bool(c["flags"]),
                c["engine"] in ("transit", "flare") and not c["flags"],
                not match or match == "Period mismatch",
            ][self.flag_filter.currentIndex()]:
                continue
            rows.append(c)
        t = self.results
        t.blockSignals(True)
        t.setSortingEnabled(False)
        t.setRowCount(len(rows))
        for r, c in enumerate(rows):
            values = [
                c["name"],
                METRICS[c["engine"].title()][0],
                float(f"{c['score']:.7g}"),
                c["match"] or "Unchecked",
                len(c["flags"]) if c["engine"] in ("transit", "flare") else "—",
                last_review(c)["status"],
            ]
            for i, value in enumerate(values):
                cell(
                    t,
                    r,
                    i,
                    value,
                    c["run"],
                    MINT if i == 2 else GOLD if i == 4 and c["flags"] else None,
                )
        if len({c["engine"] for c in rows}) <= 1:
            t.setSortingEnabled(True)
        if rows:
            t.selectRow(
                next(
                    (
                        r
                        for r in range(len(rows))
                        if t.item(r, 0).data(Qt.UserRole) == rid
                    ),
                    0,
                )
            )
        t.blockSignals(False)
        self.export_btn.setEnabled(bool(rows))
        self.empty.setVisible(not rows)
        self.empty.setText(
            "No results match the filters."
            if self.candidates
            else "No scores above the cutoff yet. Check All tasks for progress, errors and completed runs."
        )
        self.review.setVisible(bool(rows))
        self.details()

    def details(self):
        rid = self.current(self.results)
        c = self.candidates.get(rid)
        if not c:
            return
        try:
            doc = lab.load(rid)
        except (OSError, ValueError) as exc:
            self.host.log(str(exc))
            self.preview.clear()
            self.review.hide()
            return
        self.preview_title.setText(self.plot_evidence(doc))
        flags = "  ·  ".join(c["flags"]) or "No screening flags recorded"
        if c["engine"] not in ("transit", "flare"):
            flags = {
                "parallax": "Check held residuals and alternate poles.",
                "period": "Peaks can be harmonics or daily aliases.",
                "anomaly": "Compare excursions with gaps and transits.",
                "track": "Inspect the linked positions across frames.",
            }[c["engine"]]
        self.detail.setText(f"{c['name']}   ·   {c['engine'].title()}\n{flags}")
        self.detail.setToolTip(rid + "\n" + doc["result"]["limitations"])
        status, note = self.drafts.get(rid, (last_review(c)["status"], ""))
        self.decision.setCurrentText(status)
        self.note.setText(note)
        self.history.setPlainText(
            "\n".join(
                f"{h['created'][:16]} UTC   ·   {h['status']}   {h['note']}"
                for h in c["reviews"]
            )
        )

    def plot_evidence(self, doc):
        """Plot measured samples or the fitted diagnostic for one review item."""
        eng = doc["engine"]
        r = doc["result"]
        t = r.get("table", {})

        def dots(x, y, xlabel, ylabel):
            self.host.draw(self.preview, x, y, xlabel, ylabel, MINT, True)

        if eng == "transit":
            phase = np.asarray(t["phase"])
            used = np.asarray(t["used"], bool)
            order = np.argsort(phase)
            dots(phase[used], np.asarray(t["observed"])[used], "Phase (cycles)", "Flux")
            self.preview.plot(
                phase[order],
                np.asarray(t["predicted"])[order],
                pen=pg.mkPen(GOLD, width=2),
            )
            return f"{r['period_d']:.5f} d  ·  {100 * r['depth']:.3f}% dip  ·  {r['events_sampled']} events"
        if eng == "flare" and r["events"]:
            event = r["events"][0]
            dt = (np.asarray(t["bjd_tdb"]) - event["time"]) * 1440
            use = abs(dt) < max(event["span_min"] * 1.5, 25)
            dots(
                dt[use],
                100 * (np.asarray(t["observed"])[use] - 1),
                "Minutes from peak",
                "Excess (%)",
            )
            return f"+{event['excess_pct']:.2f}%   ·   {len(r['events'])} candidates"
        if eng in ("anomaly", "flare"):
            jd = np.asarray(t["bjd_tdb"])
            dots(jd - jd.min(), t["robust_z"], "Elapsed days", "Robust z")
            return f"{len(r['events'])} excursions  ·  {r['points']:,} samples"
        if eng == "period":
            trials = r["periods"]
            dots(
                [a["hours"] for a in trials],
                [a["power"] for a in trials],
                "Trial period (h)",
                "Power",
            )
            return f"{trials[0]['hours']:.5f} h  ·  check aliases"
        if eng == "parallax":
            held = np.asarray(t["held"], bool)
            dots(
                np.asarray(t["predicted"])[held],
                np.asarray(t["observed"])[held],
                "Predicted flux",
                "Held flux",
            )
            return f"{r['period_h']:.5f} h  ·  held RMS {r['held_rms']:.4f}"
        if r["tracks"]:
            dots(t["frame"], t["residual_arcsec"], "Frame", "Error (″)")
            return f"First track  ·  RMS {r['tracks'][0]['rms_arcsec']:.3f}″"
        self.preview.clear()
        return "No linked track"

    def draft(self):
        rid = self.current(self.results)
        if rid:
            self.drafts[rid] = (self.decision.currentText(), self.note.text())

    def save(self):
        rid = self.current(self.results)
        if rid:
            lab.review(rid, self.decision.currentText(), self.note.text().strip())
            self.drafts.pop(rid, None)
            self.show_job()
            self.host.log("Review saved locally for " + rid)

    def inspect(self):
        rid = self.current(self.results)
        if rid:
            self.open(rid)

    def visible_candidates(self):
        return [
            self.candidates[self.results.item(i, 0).data(Qt.UserRole)]
            for i in range(self.results.rowCount())
        ]

    def next_review(self):
        rows = self.visible_candidates()
        for n in range(1, len(rows) + 1):
            i = (self.results.currentRow() + n) % len(rows)
            if last_review(rows[i])["status"] == "Unreviewed":
                self.results.selectRow(i)
                return
        self.host.log("No unreviewed results in this filter")

    def export(self):
        path, _ = W.QFileDialog.getSaveFileName(
            self,
            "Save filtered review queue",
            "Kepler-" + self.state["id"] + ".csv",
            "CSV (*.csv)",
        )
        if path:
            try:
                write_registry(path, self.state["id"], self.visible_candidates())
                self.host.log("Saved " + path)
            except OSError as exc:
                self.host.log(str(exc))
