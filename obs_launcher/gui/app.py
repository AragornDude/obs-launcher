"""Main window: instance dashboard + build console drawer."""

from __future__ import annotations

import subprocess
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QDockWidget, QLabel, QMainWindow, QMessageBox, QScrollArea, QToolBar, QWidget,
)

from .. import acquire, defaults, instances, paths, runner, versions
from ..config import Config
from ..util import LauncherError
from .dialogs import CloneDialog, InstanceDialog, PathCheckDialog, PluginManagerDialog, VersionsDialog
from .flowlayout import FlowLayout, clear_layout
from .jobmanager import JobManager
from .widgets import BuildConsole, InstanceCard


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        paths.ensure_layout()
        self.cfg = Config.load()
        self.jobs = JobManager(self)
        self.procs: dict[str, subprocess.Popen] = {}  # children launched from this GUI (reaped by timer)
        self._last_state: tuple = ()

        self.setWindowTitle("OBS Launcher")
        self.setWindowIcon(QIcon.fromTheme("com.obsproject.Studio", QIcon.fromTheme("video-display")))
        self.resize(1100, 720)

        tb = QToolBar("Main")
        tb.setMovable(False)
        tb.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.addToolBar(tb)
        self._action(tb, "New Instance", "list-add", self.new_instance, QKeySequence.New)
        self._action(tb, "Versions", "folder-download", self.open_versions)
        tb.addSeparator()
        self._action(tb, "Refresh", "view-refresh", self.refresh, QKeySequence.Refresh)
        self._action(tb, "Data Folder", "folder-open", lambda: instances.open_folder(paths.data_root()))

        # cards
        self.cards_host = QWidget()
        self.flow = FlowLayout(self.cards_host, spacing=14)
        self.flow.setContentsMargins(16, 16, 16, 16)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.cards_host)
        self.setCentralWidget(scroll)

        # build console drawer
        self.console = BuildConsole(self.jobs)
        self.dock = QDockWidget("Build Console", self)
        self.dock.setObjectName("build-console")
        self.dock.setWidget(self.console)
        self.dock.setFeatures(QDockWidget.DockWidgetClosable | QDockWidget.DockWidgetMovable)
        self.addDockWidget(Qt.BottomDockWidgetArea, self.dock)
        self.dock.hide()
        toggle = self.dock.toggleViewAction()
        toggle.setText("Build Console")
        toggle.setShortcut(QKeySequence("Ctrl+L"))
        tb.addAction(toggle)

        self.jobs.job_added.connect(lambda _j: (self.dock.show(), self.refresh()))
        self.jobs.job_finished.connect(self._on_job_finished)

        self.statusBar().showMessage(f"Data: {paths.data_root()}")
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(1500)
        self.refresh()

    def _action(self, tb, text, icon, slot, shortcut=None):
        a = QAction(QIcon.fromTheme(icon), text, self)
        if shortcut:
            a.setShortcut(shortcut)
        a.triggered.connect(slot)
        tb.addAction(a)
        return a

    # ------------------------------------------------------------------ dashboard
    def _state_snapshot(self):
        rows = instances.list_all()
        state = tuple(
            (i.id, i.name, i.obs_version, i.use_system_obs, i.browser_support, i.gpu_mode,
             runner.is_running(i), self._installed(i), self.jobs.job_for_instance(i.id) is not None)
            for i in rows
        )
        return rows, state

    def _installed(self, inst) -> bool:
        if inst.use_system_obs:
            return True
        return bool(inst.obs_version and versions.get_installed(inst.obs_version, inst.browser_support))

    def refresh(self):
        rows, state = self._state_snapshot()
        self._last_state = state
        clear_layout(self.flow)
        if not rows:
            empty = QLabel("No instances yet.\n\nClick “New Instance” to create an isolated OBS setup.")
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet("color: palette(placeholder-text); font-size: 15px; padding: 60px;")
            self.flow.addWidget(empty)
            return
        default = defaults.get()
        for inst, st in zip(rows, state):
            card = InstanceCard(inst, running=st[6], installed=st[7], job=self.jobs.job_for_instance(inst.id),
                                default_source=bool(default and default.source_id == inst.id),
                                has_default=default is not None)
            card.launch_clicked.connect(self.launch)
            card.stop_clicked.connect(self.stop)
            card.edit_clicked.connect(self.edit_instance)
            card.clone_clicked.connect(self.clone_instance)
            card.plugins_clicked.connect(self.manage_plugins)
            card.check_paths_clicked.connect(self.check_paths)
            card.folder_clicked.connect(lambda iid: self._guard(lambda: instances.open_folder(instances.load(iid).dir)))
            card.logs_clicked.connect(self.view_log)
            card.obs_logs_clicked.connect(lambda iid: self._guard(lambda: instances.open_folder(runner.obs_log_dir(instances.load(iid)))))
            card.delete_clicked.connect(self.delete_instance)
            card.cancel_job_clicked.connect(self._cancel_instance_job)
            card.set_default_clicked.connect(self.set_default_settings)
            card.clear_default_clicked.connect(self.clear_default_settings)
            self.flow.addWidget(card)

    def _poll(self):
        for iid, proc in list(self.procs.items()):
            if proc.poll() is not None:
                del self.procs[iid]
        _rows, state = self._state_snapshot()
        if state != self._last_state:
            self.refresh()

    def _guard(self, fn):
        try:
            return fn()
        except LauncherError as exc:
            QMessageBox.warning(self, "OBS Launcher", str(exc))

    # ------------------------------------------------------------------ jobs
    def start_job(self, title, fn, instance_id=None):
        return self.jobs.start(title, fn, instance_id=instance_id)

    def start_install(self, spec_text: str, browser: bool, tiers=acquire.ALL_TIERS):
        return self.start_job(
            f"Install {spec_text} ({'browser' if browser else 'no browser'})",
            lambda job: acquire.ensure_runtime(self.cfg, job, spec_text, browser, tiers),
        )

    def _on_job_finished(self, job):
        self.refresh()
        if job.state == "failed":
            self.statusBar().showMessage(f"✖ {job.title} failed — see Build Console", 10000)
        elif job.state == "done":
            self.statusBar().showMessage(f"✔ {job.title}", 8000)

    def _cancel_instance_job(self, iid):
        job = self.jobs.job_for_instance(iid)
        if job:
            job.cancel()

    # ------------------------------------------------------------------ instance actions
    def new_instance(self):
        dlg = InstanceDialog(self.cfg, None, self)
        if not dlg.exec():
            return
        v = dlg.result_values

        def create():
            return instances.create(
                name=v["name"],
                obs_version=v["label"],
                use_system_obs=v["use_system_obs"],
                browser_support=v["browser_support"],
                gpu_mode=v["gpu_mode"],
                launch_args=v["launch_args"],
                custom_env=v["custom_env"],
                use_default=v["use_default"],
            )

        inst = self._guard(create)
        if inst is None:
            return
        if not inst.use_system_obs and not versions.get_installed(inst.obs_version, inst.browser_support):
            self._switch_in_background(inst.id, v["spec_text"], v["browser_support"])
        self.refresh()

    def edit_instance(self, iid):
        inst = self._guard(lambda: instances.load(iid))
        if inst is None:
            return
        dlg = InstanceDialog(self.cfg, inst, self)
        if not dlg.exec():
            return
        v = dlg.result_values
        inst.name = v["name"]
        inst.gpu_mode = v["gpu_mode"]
        inst.launch_args = v["launch_args"]
        inst.custom_env = v["custom_env"]
        needs_install = False
        if v["use_system_obs"]:
            inst.use_system_obs = True
        elif versions.get_installed(v["label"], v["browser_support"]):
            # On-the-fly swap: just repoint; config/ scenes/plugins are untouched.
            inst.use_system_obs = False
            inst.obs_version = v["label"]
            inst.browser_support = v["browser_support"]
        else:
            needs_install = True  # keep the current runtime until the new one is ready
        self._guard(lambda: instances.update(inst))
        if needs_install:
            self._switch_in_background(iid, v["spec_text"], v["browser_support"])
        if runner.is_running(inst):
            self.statusBar().showMessage("Saved. Changes apply on the next launch.", 6000)
        self.refresh()

    def _switch_in_background(self, iid, spec_text, browser):
        if self.jobs.job_for_instance(iid):
            QMessageBox.information(self, "Busy", "This instance already has an install in progress.")
            return
        self.start_job(
            f"{iid}: install {spec_text} ({'browser' if browser else 'no browser'})",
            lambda job: acquire.switch_runtime(self.cfg, job, iid, spec_text, browser),
            instance_id=iid,
        )

    def clone_instance(self, iid):
        src = self._guard(lambda: instances.load(iid))
        if src is None:
            return
        dlg = CloneDialog(src, self)
        if not dlg.exec():
            return
        res = self._guard(lambda: instances.clone(iid, dlg.name.text().strip() or f"{src.name} copy",
                                                  bump_websocket_port=dlg.bump.isChecked()))
        if res:
            new, change = res
            msg = f"Cloned to {new.id}"
            if change:
                msg += f" — obs-websocket port {change[0]} → {change[1]}"
            self.statusBar().showMessage(msg, 8000)
        self.refresh()

    def check_paths(self, iid):
        inst = self._guard(lambda: instances.load(iid))
        if inst is not None:
            PathCheckDialog(inst, parent=self).exec()

    def manage_plugins(self, iid):
        inst = self._guard(lambda: instances.load(iid))
        if inst is not None:
            PluginManagerDialog(inst, self).exec()

    def set_default_settings(self, iid):
        inst = self._guard(lambda: instances.load(iid))
        if inst is None:
            return
        current = defaults.get()
        text = (f"Save the OBS settings of “{inst.name}” as the default for new instances?\n\n"
                "Copied: everything in OBS's Settings window (Output, Video, Audio, Stream incl. stream key, "
                "Hotkeys, Advanced, from the active profile), window & dock layout and plugin settings "
                "(e.g. obs-websocket).\nNot copied: scenes and sources.")
        if runner.is_running(inst):
            text += "\n\nOBS is running: changes made since it started are saved only when OBS exits."
        if current and current.source_id != iid:
            text += f"\n\nThis replaces the current default ({current.summary})."
        if QMessageBox.question(self, "Set default settings", text) != QMessageBox.Yes:
            return
        info = self._guard(lambda: defaults.save_from(inst))
        if info:
            self.statusBar().showMessage(f"Default settings saved {info.summary}", 8000)
        self.refresh()

    def clear_default_settings(self):
        info = defaults.get()
        if info is None:
            return
        if QMessageBox.question(self, "Clear default settings",
                                f"Remove the saved default settings ({info.summary})?\n\n"
                                "New instances will start with OBS's own defaults. "
                                "Existing instances are not affected.") != QMessageBox.Yes:
            return
        self._guard(defaults.clear)
        self.refresh()

    def delete_instance(self, iid):
        inst = self._guard(lambda: instances.load(iid))
        if inst is None:
            return
        if QMessageBox.warning(
            self, "Delete instance",
            f"Delete “{inst.name}” and ALL of its scenes, profiles and plugins?\n\n{inst.dir}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        self._guard(lambda: instances.delete(iid))
        self.refresh()

    def launch(self, iid):
        from .. import pathcheck
        inst = self._guard(lambda: instances.load(iid))
        if inst is None:
            return
        report = self._guard(lambda: pathcheck.scan(inst))
        if report is not None and report.issues:
            dlg = PathCheckDialog(inst, report, launching=True, parent=self)
            dlg.exec()
            if dlg.choice != "launch":
                return

        def go():
            inst = instances.load(iid)
            proc, log = runner.launch(inst, self.cfg)
            self.procs[iid] = proc
            self.statusBar().showMessage(f"Launched {inst.name} (pid {proc.pid}) — log: {log}", 8000)
        self._guard(go)
        self.refresh()

    def stop(self, iid):
        inst = self._guard(lambda: instances.load(iid))
        if inst is None:
            return
        # First click: polite SIGTERM. If it is still alive on a later click, offer a force kill.
        if getattr(self, "_stopping", {}).get(iid):
            if QMessageBox.question(self, "Force stop", f"{inst.name} hasn't exited. Kill it?") == QMessageBox.Yes:
                runner.stop(inst, force=True, timeout=3)
        else:
            runner.stop(inst, timeout=0)
            self._stopping = getattr(self, "_stopping", {})
            self._stopping[iid] = True
            QTimer.singleShot(15000, lambda: self._stopping.pop(iid, None))
        self.refresh()

    def view_log(self, iid):
        inst = self._guard(lambda: instances.load(iid))
        if inst is None:
            return
        log = runner.latest_log(inst)
        if not log:
            QMessageBox.information(self, "Logs", "No launch logs yet.")
            return
        instances.xdg_open(log)

    def open_versions(self):
        VersionsDialog(self.cfg, self, self).exec()
        self.refresh()

    def closeEvent(self, event):
        active = self.jobs.active()
        if active:
            if QMessageBox.question(
                self, "Builds running",
                f"{len(active)} install/build job(s) are still running. Cancel them and quit?",
            ) != QMessageBox.Yes:
                event.ignore()
                return
            for j in active:
                j.cancel()
            for j in active:
                if j.thread:
                    j.thread.join(timeout=10)
        event.accept()


def run() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("OBS Launcher")
    # Matches the installed .desktop file, so Wayland compositors/docks show the right icon.
    app.setDesktopFileName("io.github.AragornDude.ObsLauncher")
    from importlib.resources import files
    from PySide6.QtGui import QIcon
    icon = QIcon.fromTheme("io.github.AragornDude.ObsLauncher")
    if icon.isNull():
        icon = QIcon(str(files("obs_launcher") / "data" / "icon.svg"))
    app.setWindowIcon(icon)
    w = MainWindow()
    w.show()
    return app.exec()
