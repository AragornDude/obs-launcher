"""Instance cards and the build console drawer."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont, QGuiApplication, QTextCursor
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu, QPlainTextEdit,
    QPushButton, QSplitter, QToolButton, QVBoxLayout, QWidget,
)

from .. import gpu
from ..instances import Instance
from ..jobs import CANCELLED, DONE, FAILED, RUNNING, Job

BADGE_COLORS = {
    "version": "#3b6ea8",
    "system": "#6b5b95",
    "browser-on": "#2e8b57",
    "browser-off": "#7a7a7a",
    "gpu": "#8a6d1f",
    "running": "#1f9d55",
    "stopped": "#5c6670",
    "missing": "#c0392b",
    "installing": "#2d7dd2",
    "default": "#b8860b",
}


def badge(text: str, kind: str, tooltip: str = "") -> QLabel:
    lbl = QLabel(text)
    lbl.setStyleSheet(
        f"background:{BADGE_COLORS[kind]}; color:white; border-radius:8px; padding:2px 8px; font-size:11px;"
    )
    if tooltip:
        lbl.setToolTip(tooltip)
    return lbl


class InstanceCard(QFrame):
    launch_clicked = Signal(str)
    stop_clicked = Signal(str)
    edit_clicked = Signal(str)
    clone_clicked = Signal(str)
    plugins_clicked = Signal(str)
    folder_clicked = Signal(str)
    logs_clicked = Signal(str)
    obs_logs_clicked = Signal(str)
    delete_clicked = Signal(str)
    cancel_job_clicked = Signal(str)
    set_default_clicked = Signal(str)
    check_paths_clicked = Signal(str)
    clear_default_clicked = Signal()

    def __init__(self, inst: Instance, running: bool, installed: bool, job: Job | None,
                 default_source: bool = False, has_default: bool = False, parent=None):
        super().__init__(parent)
        self.inst_id = inst.id
        self.setObjectName("card")
        self.setFixedWidth(360)
        self.setFrameShape(QFrame.StyledPanel)
        self.setStyleSheet(
            "#card { border: 1px solid palette(mid); border-radius: 10px; background: palette(base); }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        title = QLabel(inst.name)
        f = QFont(title.font()); f.setPointSizeF(f.pointSizeF() * 1.25); f.setBold(True)
        title.setFont(f)
        title.setWordWrap(True)
        sub = QLabel(inst.id)
        sub.setStyleSheet("color: palette(placeholder-text); font-size: 11px;")
        root.addWidget(title)
        root.addWidget(sub)

        badges = QHBoxLayout(); badges.setSpacing(4)
        if inst.use_system_obs:
            badges.addWidget(badge("System OBS", "system"))
        else:
            badges.addWidget(badge(inst.obs_version or "no version", "version"))
            badges.addWidget(badge("Browser" if inst.browser_support else "No browser",
                                   "browser-on" if inst.browser_support else "browser-off"))
        badges.addWidget(badge(inst.gpu_mode.upper(), "gpu", gpu.MODE_LABELS.get(inst.gpu_mode, "")))
        if default_source:
            badges.addWidget(badge("★ Default", "default", "New instances start with this instance's settings "
                                   "(as they were when saved)"))
        badges.addStretch(1)
        root.addLayout(badges)

        status_row = QHBoxLayout()
        if job is not None:
            status = badge("Installing…", "installing", job.title)
        elif running:
            status = badge("● Running", "running")
        elif not installed:
            status = badge("Runtime missing", "missing", "Edit the instance or install the version from Versions")
        else:
            status = badge("Stopped", "stopped")
        status_row.addWidget(status)
        status_row.addStretch(1)
        root.addLayout(status_row)

        buttons = QHBoxLayout(); buttons.setSpacing(6)
        if job is not None:
            primary = QPushButton("Cancel install")
            primary.clicked.connect(lambda: self.cancel_job_clicked.emit(self.inst_id))
        elif running:
            primary = QPushButton("Stop")
            primary.clicked.connect(lambda: self.stop_clicked.emit(self.inst_id))
        else:
            primary = QPushButton("Launch")
            primary.setEnabled(installed)
            primary.clicked.connect(lambda: self.launch_clicked.emit(self.inst_id))
        primary.setMinimumWidth(76)
        buttons.addWidget(primary)

        edit = QPushButton("Edit")
        edit.clicked.connect(lambda: self.edit_clicked.emit(self.inst_id))
        buttons.addWidget(edit)

        plugins = QPushButton("Plugins")
        plugins.setToolTip("Manage this instance's OBS plugins")
        plugins.clicked.connect(lambda: self.plugins_clicked.emit(self.inst_id))
        buttons.addWidget(plugins)

        paths_btn = QPushButton("Paths")
        paths_btn.setToolTip("Check for recording folders and scene files that don't exist on this computer "
                             "(also runs automatically when you launch)")
        paths_btn.clicked.connect(lambda: self.check_paths_clicked.emit(self.inst_id))
        buttons.addWidget(paths_btn)

        more = QToolButton()
        more.setText("⋯")
        more.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(more)
        menu.addAction("Clone instance…", lambda: self.clone_clicked.emit(self.inst_id))
        menu.addAction("Open instance folder", lambda: self.folder_clicked.emit(self.inst_id))
        menu.addAction("View launch log", lambda: self.logs_clicked.emit(self.inst_id))
        menu.addAction("Open OBS log folder", lambda: self.obs_logs_clicked.emit(self.inst_id))
        menu.addSeparator()
        menu.addAction("Set settings as default for new instances",
                       lambda: self.set_default_clicked.emit(self.inst_id))
        if has_default:
            menu.addAction("Clear default settings", self.clear_default_clicked.emit)
        menu.addSeparator()
        menu.addAction("Delete instance…", lambda: self.delete_clicked.emit(self.inst_id))
        more.setMenu(menu)
        buttons.addWidget(more)
        root.addLayout(buttons)


class BuildConsole(QWidget):
    """Collapsible drawer streaming download / container build output, with Cancel."""

    def __init__(self, manager, parent=None):
        super().__init__(parent)
        self.manager = manager
        self._items: dict[int, QListWidgetItem] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        split = QSplitter(Qt.Horizontal)
        self.list = QListWidget()
        self.list.setMaximumWidth(320)
        self.list.currentItemChanged.connect(self._show_selected)
        split.addWidget(self.list)

        right = QWidget()
        rl = QVBoxLayout(right); rl.setContentsMargins(0, 0, 0, 0)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(20000)
        mono = QFont("monospace"); mono.setStyleHint(QFont.Monospace); mono.setPointSizeF(9)
        self.text.setFont(mono)
        rl.addWidget(self.text)
        row = QHBoxLayout()
        self.status = QLabel("")
        row.addWidget(self.status)
        row.addStretch(1)
        self.copy_btn = QPushButton("Copy Log")
        self.copy_btn.setToolTip("Copy the selected job's full log to the clipboard")
        self.copy_btn.setEnabled(False)
        self.copy_btn.clicked.connect(self._copy_selected)
        row.addWidget(self.copy_btn)
        self.cancel_btn = QPushButton("Cancel Build")
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self._cancel_selected)
        row.addWidget(self.cancel_btn)
        rl.addLayout(row)
        split.addWidget(right)
        split.setStretchFactor(1, 1)
        layout.addWidget(split)

        manager.job_added.connect(self._on_added)
        manager.job_log.connect(self._on_log)
        manager.job_state.connect(self._on_state)

    def _label(self, job: Job) -> str:
        icon = {RUNNING: "⏳", DONE: "✔", FAILED: "✖", CANCELLED: "⊘"}.get(job.state, "…")
        return f"{icon} {job.title}"

    def _selected_job(self) -> Job | None:
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item else None

    def _on_added(self, job: Job):
        item = QListWidgetItem(self._label(job))
        item.setData(Qt.UserRole, job)
        self.list.insertItem(0, item)
        self._items[job.id] = item
        self.list.setCurrentItem(item)

    def _on_log(self, job: Job, line: str):
        if self._selected_job() is job:
            at_bottom = self.text.verticalScrollBar().value() >= self.text.verticalScrollBar().maximum() - 4
            self.text.appendPlainText(line)
            if at_bottom:
                self.text.moveCursor(QTextCursor.End)

    def _on_state(self, job: Job):
        item = self._items.get(job.id)
        if item:
            item.setText(self._label(job))
        if self._selected_job() is job:
            self._update_controls(job)

    def _show_selected(self, *_):
        job = self._selected_job()
        self.text.clear()
        if job:
            self.text.setPlainText("\n".join(job.lines))
            self.text.moveCursor(QTextCursor.End)
        self._update_controls(job)

    def _update_controls(self, job: Job | None):
        active = job is not None and job.state == RUNNING and not job.cancelled
        self.cancel_btn.setEnabled(active)
        self.copy_btn.setEnabled(job is not None)
        self.status.setText("" if job is None else f"{job.state}" + (f": {job.error}" if job.error else ""))

    def _copy_selected(self):
        job = self._selected_job()
        if not job:
            return
        text = "\n".join(job.lines)
        if job.error:
            text += f"\n\n{job.state}: {job.error}"
        QGuiApplication.clipboard().setText(text)
        self.copy_btn.setText("Copied ✓")
        QTimer.singleShot(1500, lambda: self.copy_btn.setText("Copy Log"))

    def _cancel_selected(self):
        job = self._selected_job()
        if job:
            job.cancel()
            self.cancel_btn.setEnabled(False)
