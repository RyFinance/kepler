"""One desktop for the survey, cached search sessions and older windows."""

import json
import subprocess
import time

from PySide6 import QtWidgets as W
from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor

from . import autonomy as a
from . import instances as jobs
from . import viewers
from .desktop import btn, combo, hint, label, panel, row
from .workspace import sheet


class Instances(W.QScrollArea):
    def __init__(self, host):
        super().__init__()
        self.setWidgetResizable(True)
        with a.db() as db:
            jobs.initialize(db)
        self.band = combo(list(jobs.BANDS))
        self.add = btn("+  New instance", self.create, True)
        self.summary = label("", "value")
        self.worker = label("", "muted")
        self.table = table = W.QTableWidget(0, 6)
        table.setHorizontalHeaderLabels(
            [
                "Instance",
                "Status",
                "Target and sectors",
                "Last result",
                "Done",
                "Controls",
            ]
        )
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(52)
        table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        table.setSelectionMode(W.QAbstractItemView.NoSelection)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        table.setMinimumHeight(155)
        table.setHorizontalScrollMode(W.QAbstractItemView.ScrollPerPixel)
        for col, width in enumerate([148, 154, 350, 212, 64, 174]):
            table.setColumnWidth(col, width)
        table.horizontalHeader().setMinimumSectionSize(55)
        table.horizontalHeader().setSectionResizeMode(2, W.QHeaderView.Stretch)
        self.empty = hint(
            "No search instances yet. Choose a period range and press + New instance to search cached TESS observations."
        )
        self.survey, self.fields, self.review = [label("", "value") for _ in range(3)]
        for line in (self.survey, self.fields, self.review):
            line.setWordWrap(True)
        self.windows = combo([])
        self.legacy = sheet(
            row(
                label("EARLIER WINDOWS", "heading"),
                self.windows,
                None,
                btn("Show", lambda: self.manage("show")),
                btn("Hide", lambda: self.manage("hide")),
                btn("Hide all", lambda: self.manage("hide", True)),
                btn("Close window", lambda: self.manage("close")),
            ),
            hint(
                "These viewers share the survey. Names show their opening workspace. Hiding keeps the window in memory. Closing releases it."
            ),
        )
        self.setWidget(
            panel(
                row(label("Instances", "title"), None, self.summary),
                sheet(
                    row(
                        label("TRANSIT SEARCHES", "heading"), None, self.band, self.add
                    ),
                    hint(
                        "Each instance gets a different star. Workers run in parallel without extra windows. The arrow points to the sector used to check the fit."
                    ),
                    self.empty,
                    table,
                    self.worker,
                ),
                sheet(
                    row(
                        label("BACKGROUND SERVICES", "heading"),
                        None,
                        btn("Autonomy", lambda: host.navigate("Autonomy")),
                        btn("Reports", lambda: host.navigate("Reports")),
                    ),
                    self.survey,
                    self.fields,
                    self.review,
                ),
                self.legacy,
                None,
                margin=20,
                gap=12,
            )
        )
        self.ids = []
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)

    def showEvent(self, event):
        super().showEvent(event)
        self.refresh_windows()
        self.refresh()
        self.timer.start(2000)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def refresh_windows(self):
        selected = self.windows.currentData()
        self.windows.clear()
        try:
            for entry in viewers.registered():
                self.windows.addItem(
                    f"{entry['name']}   ·   PID {entry['pid']}", entry["pid"]
                )
        except (OSError, ValueError, subprocess.SubprocessError, KeyError):
            self.windows.clear()
        self.windows.setCurrentIndex(max(0, self.windows.findData(selected)))
        self.legacy.setVisible(self.windows.count() > 0)

    def manage(self, action, all_windows=False):
        if (
            action == "close"
            and W.QMessageBox.question(
                self,
                "Close earlier window?",
                f"Quit {self.windows.currentText()}? Unsaved changes in that window may be lost. Background searches continue.",
                W.QMessageBox.Yes | W.QMessageBox.Cancel,
                W.QMessageBox.Cancel,
            )
            != W.QMessageBox.Yes
        ):
            return
        pids = (
            [self.windows.itemData(k) for k in range(self.windows.count())]
            if all_windows
            else [self.windows.currentData()]
        )
        try:
            viewers.control(pids, action)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            W.QMessageBox.warning(self, "Viewer unavailable", str(exc))
        QTimer.singleShot(800, self.refresh_windows)

    def create(self):
        jobs.create(self.band.currentText())
        self.start_worker()
        self.table.scrollToBottom()

    def change(self, identifier, state):
        jobs.change(identifier, state)
        if state == "active":
            self.start_worker()
        else:
            self.refresh()

    def start_worker(self):
        try:
            jobs.ensure_running()
        except OSError as exc:
            W.QMessageBox.warning(self, "Could not start worker", str(exc))
        self.refresh()

    def refresh(self):
        db = a.reader()
        sessions = jobs.rows(db)
        settings = {
            k: json.loads(v)
            for k, v in db.execute("""SELECT key,value FROM auto_settings WHERE key IN
            ('enabled','message','field_status','review_success','review_failed','runway')""")
        }
        live = {i for i, _, state, *_ in sessions if jobs.busy(f"workers/search-{i}")}
        active = sum(state == "active" for _, _, state, *_ in sessions)
        fitting = sum(bool(target) and i in live for i, _, _, target, *_ in sessions)
        self.summary.setText(
            f"{len(live)} workers online   /   {fitting} fitting   /   {len(sessions)} open"
        )
        self.table.setFixedHeight(36 + min(8, len(sessions)) * 52)
        self.table.setVisible(bool(sessions))
        self.empty.setVisible(not sessions)
        ids = [(i, state) for i, _, state, *_ in sessions]
        if ids != self.ids:
            self.ids = ids
            self.table.setRowCount(0)
            self.table.setRowCount(len(ids))
            for n, (i, state) in enumerate(ids):
                for col in range(5):
                    self.table.setItem(n, col, W.QTableWidgetItem())
                resume = state == "paused"
                toggle = btn(
                    "Resume" if resume else "Pause",
                    lambda k=i, v=resume: self.change(k, "active" if v else "paused"),
                )
                close = btn("×  Close", lambda k=i: self.change(k, "closed"))
                close.setToolTip(
                    "Finish the current fit, save the result and close this instance"
                )
                self.table.setCellWidget(
                    n, 5, row(toggle, close) if state != "closed" else label("Saving…")
                )
        for n, (i, band, state, target, pid, status, last, count) in enumerate(
            sessions
        ):
            if target and i in live:
                status = status if state == "active" else "Finishing"
            elif state != "active":
                status = state.title()
            elif not settings.get("enabled"):
                status = "Survey paused"
            elif i not in live and not status.startswith("Error"):
                status = "Offline"
            detail = jobs.describe(json.loads(target)) if target and i in live else "—"
            process = f" · {pid}" if pid and i in live else ""
            for col, text in enumerate(
                [
                    f"Search {i}{process}\n{band}",
                    status,
                    detail,
                    last or "—",
                    str(count),
                ]
            ):
                item = self.table.item(n, col)
                if item.text() != text:
                    item.setText(text)
                    item.setToolTip(text)
            self.table.item(n, 1).setForeground(
                QColor(
                    "#74d5bc" if status in ("Fitting", "Split screen") else "#91bdf9"
                )
            )
        note = "Pause or close takes effect after the current fit. Completed results stay in Reports."
        if active:
            if not settings.get("enabled"):
                note = "Survey paused. Resume in Autonomy to continue searches."
            elif any(
                state == "active" and i not in live for i, _, state, *_ in sessions
            ):
                note = "Worker offline. Pause and resume to retry."
        self.worker.setText(note)

        def service(name, locked, key):
            status = (
                "Running"
                if jobs.busy(locked)
                else "Idle"
                if settings.get("enabled")
                else "Paused"
            )
            return f"{name}   ·   {status}   /   {settings.get(key, 'Waiting')}"

        progress = dict(
            db.execute("SELECT state,count(*) FROM auto_queue GROUP BY state")
        )
        remaining = progress.get("waiting", 0) + progress.get("retry", 0)
        self.survey.setText(
            service("Survey", "autonomy", "message")
            + f"\n{progress.get('running', 0)} scanning  ·  {remaining:,} queued  ·  {progress.get('done', 0):,} complete"
        )
        if (plan := settings.get("runway")) and plan["until"] > time.time():
            delay = max(0, int(plan["next"] - time.time()))
            self.survey.setText(
                self.survey.text()
                + f"\nWeekly pacing · next slot in {delay}s · cached checks continue"
            )
        self.fields.setText(service("Image checks", "fields", "field_status"))
        last = settings.get("review_success")
        stamp = time.strftime("%H:%M", time.localtime(last)) if last else "—"
        state = (
            "Running"
            if jobs.busy("reports")
            else "Last review failed"
            if settings.get("review_failed")
            else "Scheduled"
        )
        self.review.setText(
            f"Reports   ·   {state}   /   Last successful review {stamp}"
        )
