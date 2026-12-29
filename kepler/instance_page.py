"""One desktop for the survey, cached search sessions and older windows."""

import json
import subprocess
import sys
import time

from PySide6 import QtWidgets as W
from PySide6.QtCore import QProcess, QTimer
from PySide6.QtGui import QColor

from . import autonomy as a
from . import evidence, specialists, stage_metrics, target_focus, viewers
from . import instances as jobs
from .desktop import btn, combo, hint, label, panel, row
from .research_panel import ResearchPanel
from .workspace import sheet


class Instances(W.QScrollArea):
    def __init__(self, host):
        super().__init__()
        self.setWidgetResizable(True)
        with a.db() as db:
            jobs.initialize(db)
        self.download_button = btn("Pause downloads", self.toggle_downloads)
        self.band = combo(list(jobs.BANDS))
        self.specialty = combo(["Automatic", *specialists.ROLES])
        self.specialty.setToolTip("Preferred follow-up check for a new instance")
        self.add = btn("+  New instance", self.create, True)
        self.summary = label("", "value")
        self.worker = label("", "muted")
        self.table = table = W.QTableWidget(0, 7)
        table.setHorizontalHeaderLabels(
            [
                "Instance",
                "Status",
                "Target and sectors",
                "Last result",
                "Done",
                "Controls",
                "Specialty",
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
        for col, width in enumerate([148, 154, 350, 212, 64, 174, 146]):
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
        self.backlog = label("", "value")
        self.backlog.setWordWrap(True)
        self.followups = combo([])
        self.followups.setMinimumWidth(200)
        self.followups.currentIndexChanged.connect(self.show_evidence)
        self.diagnosis = label("", "value")
        self.diagnosis.setWordWrap(True)
        self.focus_status = label("", "muted")
        self.focus_status.setWordWrap(True)
        self.archive_status = label("", "muted")
        self.archive_status.setWordWrap(True)
        self.archive_btn = btn("Search archives and save brief", self.build_brief)
        self.archive_btn.setToolTip(
            "Send target coordinates to public archives and save results in Downloads"
        )
        self.archive_job = QProcess(self)
        self.archive_job.finished.connect(self.finished_brief)
        self.archive_job.errorOccurred.connect(
            lambda *_: self.archive_status.setText("Archive process failed to run")
        )
        self.triage = sheet(
            row(label("SPECIALIST REVIEW", "heading"), None, self.followups),
            self.backlog,
            self.diagnosis,
            row(
                btn("Focus workers on selection", self.focus_selected),
                self.archive_btn,
                btn("RV mass estimate", self.estimate_mass),
                None,
            ),
            self.focus_status,
            self.archive_status,
            hint(
                "Each sector counts once per period group. Conflicts mean that different fits disagree about the same sector. Review flags are preliminary."
            ),
        )
        self.research = ResearchPanel()
        self.timings = label("", "value")
        self.timings.setWordWrap(True)
        self.next_review = 0
        self.next_progress = 0
        self.progress_text = ""
        self.setWidget(
            panel(
                row(label("Instances", "title"), None, self.summary),
                sheet(
                    row(
                        label("TRANSIT SEARCHES", "heading"),
                        None,
                        self.band,
                        self.specialty,
                        self.add,
                    ),
                    hint(
                        "Choose a preferred check for each worker. Workers share evidence, help with other checks when idle and keep their period range. Findings require independent review."
                    ),
                    self.empty,
                    table,
                    self.worker,
                ),
                sheet(
                    row(
                        label("BACKGROUND SERVICES", "heading"),
                        None,
                        self.download_button,
                        btn("Autonomy", lambda: host.navigate("Autonomy")),
                        btn("Reports", lambda: host.navigate("Reports")),
                    ),
                    self.survey,
                    self.fields,
                    self.review,
                ),
                self.triage,
                self.research.frame,
                sheet(
                    label("SCAN TIMINGS", "heading"),
                    self.timings,
                    hint(
                        "P90 is the time within which 90% of measured runs finished. Transfer, validation and compression are included in intake. Samples run concurrently."
                    ),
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
        identifier = jobs.create(self.band.currentText())
        self.set_specialty(identifier, self.specialty.currentText())
        self.start_worker()
        self.table.scrollToBottom()

    def set_specialty(self, identifier, chosen):
        if chosen in ("Automatic", *specialists.ROLES):
            a.put(
                **{
                    f"role_{identifier}": chosen
                    if chosen in specialists.ROLES
                    else None
                }
            )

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

    def show_evidence(self, *_):
        data = self.followups.currentData()
        if not data:
            self.diagnosis.setText("Waiting for completed follow-up checks.")
            return
        lines = []
        for k, title in [
            ("repeat_sectors", "Repeat"),
            ("weak_sectors", "Weak"),
            ("conflicting_sectors", "Conflicting"),
        ]:
            if data[k]:
                lines.append(title + " · " + ", ".join(f"S{n}" for n in data[k]))
        lines.append("Next · " + " · ".join(data["actions"]))
        if data["pending"]:
            lines.append("Additional checks pending")
        self.diagnosis.setToolTip(data.get("literature", {}).get("url", ""))
        self.diagnosis.setText("\n".join(lines))

    def refresh_review(self, db, enabled):
        self.triage.setVisible(enabled)
        if (
            not enabled
            or time.monotonic() < self.next_review
            or self.followups.view().isVisible()
        ):
            return
        self.next_review = time.monotonic() + 10
        self.timings.setText(
            "\n".join(stage_metrics.lines(db)) or "Waiting for scan timings"
        )
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='expert_tasks'"
        ).fetchone():
            self.triage.hide()
            return
        tasks = dict(
            db.execute(
                "SELECT role,count(*) FROM expert_tasks WHERE data IS NULL GROUP BY role"
            )
        )
        self.backlog.setText(
            "Outstanding checks   ·   "
            + "   ·   ".join(
                f"{role} {tasks.get(role, 0)}" for role in specialists.ROLES
            )
        )
        old = (self.followups.currentData() or {}).get("tic")
        self.followups.blockSignals(True)
        self.followups.clear()
        for tic, info in sorted(evidence.reports(db).items()):
            self.followups.addItem(
                f"TIC {tic}   ·   {info['period']:.6f} d", dict(tic=tic, **info)
            )
            if tic == old:
                self.followups.setCurrentIndex(self.followups.count() - 1)
        self.followups.blockSignals(False)
        self.show_evidence()

    def focus_selected(self):
        data = self.followups.currentData()
        if not data:
            return
        try:
            target_focus.selected(data["tic"], data["period"])
        except (ValueError, OSError) as e:
            self.focus_status.setText(str(e))
            return
        self.refresh_focus()

    def refresh_focus(self):
        plan = a.get("target_focus")
        data = self.followups.currentData()
        self.archive_btn.setEnabled(False)
        if not plan:
            self.focus_status.setText(
                "Select a star to distribute cached checks across active workers."
            )
            return
        rows = target_focus.results(plan)
        done = [r for r in rows if r]
        valid = [r for r in done if r.get("primary") is not None]
        self.focus_status.setText(
            f"TIC {plan['tic']} · {len(done)}/{len(rows)} checks complete · {len(valid)} with coverage · {sum('error' in r for r in done)} errors"
        )
        self.archive_btn.setEnabled(
            bool(
                data
                and plan["tic"] == data["tic"]
                and valid
                and all(rows)
                and self.archive_job.state() == QProcess.NotRunning
            )
        )

    def estimate_mass(self):
        from .followup_report import mass_min

        data = self.followups.currentData()
        if not data:
            return
        title = f"TIC {data['tic']} · single-lined orbit"
        plan = a.get("target_focus") or {}
        period = plan["period"] if plan.get("tic") == data["tic"] else data["period"]
        p, ok = W.QInputDialog.getDouble(
            self, title, "Fitted orbital period (days)", period, 0.000001, 1e6, 8
        )
        if not ok:
            return
        m, ok = W.QInputDialog.getDouble(
            self, title, "Host mass (solar masses)", 0, 0, 1000, 5
        )
        if not ok or not m:
            return
        k, ok = W.QInputDialog.getDouble(
            self,
            title,
            "Fitted RV semi-amplitude K (m/s). Do not enter a velocity range.",
            0,
            0,
            1e6,
            3,
        )
        if not ok or not k:
            return
        e, ok = W.QInputDialog.getDouble(
            self, title, "Orbital eccentricity (0 for circular)", 0, 0, 0.99999, 5
        )
        if not ok:
            return
        W.QMessageBox.information(
            self,
            title,
            f"Minimum companion mass ≈ {mass_min(p, m, k, e):.3g} Jupiter masses. Assumes an edge-on orbit, correct host and uncontaminated velocities. This calculation does not confirm a companion.",
        )

    def build_brief(self):
        plan = a.get("target_focus")
        data = self.followups.currentData()
        if not plan or not data or plan["tic"] != data["tic"]:
            return
        self.archive_btn.setEnabled(False)
        self.archive_status.setText("Checking public archives…")
        self.archive_job.start(
            sys.executable, ["-m", "kepler.followup_report", plan["token"]]
        )

    def finished_brief(self, code, *_):
        output = (
            bytes(self.archive_job.readAllStandardOutput())
            .decode(errors="replace")
            .strip()
        )
        errors = (
            bytes(self.archive_job.readAllStandardError())
            .decode(errors="replace")
            .strip()
        )
        self.archive_status.setText(
            ("Saved · " + output)
            if not code
            else ("Could not create brief · " + errors[-160:])
        )
        self.refresh_focus()

    def toggle_downloads(self):
        a.put(downloads_paused=not a.get("downloads_paused", False))
        self.refresh()

    def refresh(self):
        db = a.reader()
        sessions = jobs.rows(db)
        settings = {
            k: json.loads(v)
            for k, v in db.execute("""SELECT key,value FROM auto_settings WHERE key IN
            ('cache_sweep','offline_trials','downloads_paused','enabled','message','field_status','review_success','review_failed','specialists_enabled')""")
        }
        self.download_button.setText(
            "Resume downloads"
            if settings.get("downloads_paused")
            else "Pause downloads"
        )
        live = {i for i, _, state, *_ in sessions if jobs.busy(f"workers/search-{i}")}
        active = sum(state == "active" for _, _, state, *_ in sessions)
        fitting = sum(
            (bool(target) or status.startswith(("R&D · TIC", "Offline triage · TIC")))
            and i in live
            for i, _, _, target, _, status, *_ in sessions
        )
        self.summary.setText(
            f"{len(live)} workers online   /   {fitting} fitting   /   {len(sessions)} open"
        )
        self.table.setFixedHeight(36 + min(8, len(sessions)) * 52)
        self.table.setVisible(bool(sessions))
        self.research.refresh()
        self.refresh_review(db, bool(settings.get("specialists_enabled")))
        self.refresh_focus()
        self.specialty.setVisible(bool(settings.get("specialists_enabled")))
        self.table.setColumnHidden(6, not settings.get("specialists_enabled"))
        self.empty.setVisible(not sessions)
        ids = [(i, state) for i, _, state, *_ in sessions]
        if ids != self.ids:
            self.ids = ids
            self.table.setRowCount(0)
            self.table.setRowCount(len(ids))
            for n, (i, state) in enumerate(ids):
                for col in range(5):
                    self.table.setItem(n, col, W.QTableWidgetItem())
                preference = combo(["Automatic", *specialists.ROLES])
                preference.setCurrentText(a.get(f"role_{i}") or "Automatic")
                preference.currentTextChanged.connect(
                    lambda text, k=i: self.set_specialty(k, text)
                )
                self.table.setCellWidget(n, 6, preference)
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
            if settings.get("specialists_enabled"):
                choice = self.table.cellWidget(n, 6).currentText()
                process = " · " + (
                    specialists.role(i) if choice == "Automatic" else choice
                )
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
            elif settings.get("downloads_paused") and settings.get("cache_sweep"):
                from . import triage

                if time.monotonic() >= self.next_progress:
                    self.next_progress = time.monotonic() + 5
                    self.progress_text = triage.progress(db)
                note = self.progress_text
            elif settings.get("downloads_paused") and settings.get("offline_trials"):
                from .offline_trials import progress

                if time.monotonic() >= self.next_progress:
                    self.next_progress = time.monotonic() + 5
                    self.progress_text = progress()
                note = self.progress_text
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
