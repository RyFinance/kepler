"""Desktop injection comparisons, refreshed off the Qt event thread."""

import time
from concurrent.futures import ThreadPoolExecutor

from PySide6 import QtWidgets as W
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor

from . import research_report
from .desktop import combo, hint, label, row
from .workspace import sheet


class ResearchPanel:
    def __init__(self):
        self.study = combo([])
        self.group = combo([])
        for key, name in (
            ("all", "All stars"),
            ("rapid", "Rapid variables"),
            ("slow", "Slow variables"),
            ("short", "Short dips"),
            ("long", "Long dips"),
        ):
            self.group.addItem(name, key)
        self.details = label("", "value")
        self.details.setWordWrap(True)
        self.note = hint("")
        self.progress = W.QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(5)
        self.table = W.QTableWidget()
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(W.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(W.QAbstractItemView.NoSelection)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.horizontalHeader().setSectionResizeMode(W.QHeaderView.Stretch)
        self.table.setHorizontalScrollMode(W.QAbstractItemView.ScrollPerPixel)
        self.frame = sheet(
            row(
                label("R&D   /   INJECTION STUDIES", "heading"),
                None,
                self.study,
                self.group,
            ),
            self.details,
            self.progress,
            self.table,
            self.note,
        )
        self.frame.hide()
        self.study.currentIndexChanged.connect(self.render)
        self.group.currentIndexChanged.connect(self.render)
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.pending = None
        self.next_poll = 0
        self.data = {}

    def refresh(self):
        if self.pending is not None and self.pending.done():
            task, self.pending = self.pending, None
            self.update(task.result())
        if self.pending is None and time.monotonic() >= self.next_poll:
            self.pending = self.executor.submit(research_report.snapshot)
            self.next_poll = time.monotonic() + 30

    def update(self, data):
        if self.study.view().isVisible():
            return
        self.data = data
        old = self.study.currentData()
        self.study.blockSignals(True)
        self.study.clear()
        for key, title in (
            ("benchmark", "Adaptive grid · stride 5"),
            ("pilot", "Adaptive pilot · stride 7"),
            ("long", "Long-period trials"),
        ):
            if key in data:
                self.study.addItem(title, key)
        for family in data.get("filters", {}):
            self.study.addItem(f"{family.title()} variables · filters", family)
        self.study.setCurrentIndex(max(0, self.study.findData(old)))
        self.study.blockSignals(False)
        self.frame.setVisible(bool(self.study.count() or data.get("errors")))
        self.render()

    def render(self, *_):
        key = self.study.currentData()
        grid = key in ("benchmark", "pilot", "long")
        self.group.setVisible(grid)
        self.table.setVisible(bool(key))
        self.progress.setVisible(bool(key))
        self.study.setVisible(bool(key))
        errors = "  ·  ".join(
            f"{k.title()} unavailable — {v}"
            for k, v in self.data.get("errors", {}).items()
        )
        if not key:
            self.details.setText(errors)
            self.note.clear()
            return
        try:
            headers, rows, details, note = (
                research_report.grid_table(self.data[key], self.group.currentData())
                if grid
                else research_report.filter_table(self.data["filters"][key])
            )
            if grid:
                done, total = self.data[key]["attempted"], self.data[key]["planned"]
            else:
                study = self.data["filters"][key]
                done, total = study["count"], study["spec"]["size"]
        except (KeyError, TypeError, ValueError):
            self.table.hide()
            self.progress.hide()
            self.details.setText(
                "Incomplete study summary. Refresh the benchmark report."
            )
            self.note.clear()
            return
        self.progress.setRange(0, max(1, total))
        self.progress.setValue(done)
        self.progress.setAccessibleName("Completed injection trials")
        self.details.setText(details)
        self.note.setText(note + ("\n" + errors if errors else ""))
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.horizontalHeader().setMinimumSectionSize(102)
        self.table.horizontalHeader().setSectionResizeMode(
            0, W.QHeaderView.ResizeToContents
        )
        self.table.setRowCount(len(rows))
        self.table.setFixedHeight(52 + 32 * len(rows))
        for i, values in enumerate(rows):
            for j, value in enumerate(values):
                cell = W.QTableWidgetItem(str(value))
                if j:
                    cell.setTextAlignment(Qt.AlignCenter)
                if j == 1:
                    cell.setForeground(QColor("#91bdf9"))
                if grid and i and j == 2:
                    arm = ("joint", "fast", "adaptive", "timed")[i]
                    pair = self.data[key][self.group.currentData()]["vs_full"][arm]
                    if pair["losses"]:
                        cell.setForeground(QColor("#ffc875"))
                    cell.setToolTip(
                        f"{pair['injected']['period']} period disagreements and "
                        f"{pair['injected']['recurrence']} changed repeat decisions on injected curves"
                    )
                self.table.setItem(i, j, cell)
