"""Create/Edit Instance, Clone, and Version manager dialogs."""

from __future__ import annotations

import shlex
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
    QPushButton, QRadioButton, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from .. import acquire, defaults, gpu, instances, manifest, source_spec, versions
from ..config import Config
from ..instances import GPU_MODES, Instance
from ..util import LauncherError, human_size


def _parse_env_text(text: str) -> dict:
    env = {}
    for n, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise LauncherError(f"Environment line {n} must be KEY=VALUE: {line!r}")
        k, v = line.split("=", 1)
        env[k.strip()] = v
    return env


class InstanceDialog(QDialog):
    """Create (inst=None) or edit an instance.

    After exec(), `result_values` holds the chosen settings; the caller decides whether a
    runtime install is needed (so the dialog never blocks on downloads).
    """

    def __init__(self, cfg: Config, inst: Instance | None = None, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.inst = inst
        self.result_values: dict = {}
        self.setWindowTitle("Edit Instance" if inst else "New Instance")
        self.setMinimumWidth(520)

        form = QFormLayout()
        self.name = QLineEdit(inst.name if inst else "")
        self.name.setPlaceholderText("e.g. Main Broadcast")
        form.addRow("Name", self.name)

        self.rb_managed = QRadioButton("Launcher-managed OBS version")
        self.rb_system = QRadioButton(f"System OBS ({cfg.system_obs_path})")
        rt = QVBoxLayout(); rt.addWidget(self.rb_managed); rt.addWidget(self.rb_system)
        form.addRow("Runtime", rt)

        self.version = QComboBox()
        self.version.setEditable(True)
        self.version.setInsertPolicy(QComboBox.NoInsert)
        self.version.lineEdit().setPlaceholderText("33.0.1, a GitHub release/commit/PR URL, owner/repo@ref …")
        self._fill_versions()
        form.addRow("OBS version", self.version)

        self.browser = QCheckBox("Browser Source / docks (CEF)")
        form.addRow("", self.browser)

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setStyleSheet("color: palette(placeholder-text);")
        form.addRow("", self.status)

        self.gpu = QComboBox()
        for mode in GPU_MODES:
            self.gpu.addItem(gpu.MODE_LABELS[mode], mode)
        form.addRow("GPU mode", self.gpu)

        self.args = QLineEdit(shlex.join(inst.launch_args) if inst else "")
        self.args.setPlaceholderText("--verbose --startrecording … (--multi is always added)")
        form.addRow("Launch args", self.args)

        self.env = QPlainTextEdit("\n".join(f"{k}={v}" for k, v in (inst.custom_env if inst else {}).items()))
        self.env.setPlaceholderText("KEY=VALUE per line")
        self.env.setFixedHeight(80)
        form.addRow("Extra env", self.env)

        self.use_default = None
        if inst is None:  # only when creating
            info = defaults.get()
            self.use_default = QCheckBox("Start from default settings")
            if info:
                self.use_default.setChecked(True)
                self.use_default.setToolTip(f"Default settings {info.summary}.\n"
                                            "Untick to start with OBS's own defaults. "
                                            "Scenes always start empty.")
            else:
                self.use_default.setEnabled(False)
                self.use_default.setToolTip("No default saved yet. Use ⋯ → “Set settings as default "
                                            "for new instances” on an existing instance.")
            hint = QLabel(info.summary if info else "No default saved yet")
            hint.setStyleSheet("color: palette(placeholder-text); font-size: 11px;")
            hint.setWordWrap(True)
            box = QVBoxLayout(); box.setSpacing(2); box.setContentsMargins(0, 0, 0, 0)
            box.addWidget(self.use_default); box.addWidget(hint)
            form.addRow("Settings", box)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

        # initial values
        if inst:
            (self.rb_system if inst.use_system_obs else self.rb_managed).setChecked(True)
            if inst.obs_version:
                self.version.setCurrentText(inst.obs_version)
            self.browser.setChecked(inst.browser_support)
            self.gpu.setCurrentIndex(GPU_MODES.index(inst.gpu_mode))
        else:
            self.rb_managed.setChecked(True)
            self.browser.setChecked(True)
        for w in (self.rb_managed, self.rb_system, self.browser):
            w.toggled.connect(self._refresh_status)
        self.version.currentTextChanged.connect(self._refresh_status)
        self._refresh_status()

    def _fill_versions(self):
        seen = set()
        for iv in versions.list_installed():
            if iv.meta.version not in seen:
                seen.add(iv.meta.version)
                self.version.addItem(f"{iv.meta.version}", iv.meta.version)
        try:
            for e in manifest.load(self.cfg):
                if e.version not in seen:
                    seen.add(e.version)
                    self.version.addItem(e.version, e.version)
        except LauncherError:
            pass

    def _refresh_status(self, *_):
        managed = self.rb_managed.isChecked()
        self.version.setEnabled(managed)
        self.browser.setEnabled(managed)
        if not managed:
            self.status.setText("Uses the host's OBS install; only config/data/cache are isolated.")
            return
        text = self.version.currentText().strip()
        if not text:
            self.status.setText("Pick or paste a version.")
            return
        browser = self.browser.isChecked()
        if versions.get_installed(text, browser):
            self.status.setText(f"✔ {versions.version_key(text, browser)} is installed — switching is instant; "
                                "scenes and plugins are kept.")
            return
        try:
            spec = acquire.resolve_spec(text)
        except LauncherError as exc:
            self.status.setText(f"⚠ {exc}")
            return
        key = versions.version_key(spec.label, browser)
        if versions.get_installed(spec.label, browser):
            self.status.setText(f"✔ {key} is installed — switching is instant; scenes and plugins are kept.")
        elif spec.official_release and manifest.find(spec.label, self.cfg) and \
                manifest.find(spec.label, self.cfg).candidates(versions.variant_for(browser)):
            self.status.setText(f"⬇ {key} will be downloaded (Tier 1, ~15 s) in the background.")
        elif spec.official_release and browser:
            self.status.setText(f"⚙ {key} isn't pre-built; it will be repackaged from the PPA (Tier 2) "
                                "or compiled from source (Tier 3, 5–20 min) in the background.")
        elif spec.official_release:
            self.status.setText(f"⚙ {key} isn't pre-built; it will be compiled from source with "
                                "ENABLE_BROWSER=OFF (Tier 3, 5–20 min) in the background.")
        else:
            self.status.setText(f"⚙ {spec.repo_url} {spec.kind} {spec.ref} will be compiled from source "
                                f"(Tier 3, 5–20 min) as {key}.")

    def _accept(self):
        try:
            name = self.name.text().strip()
            if not name:
                raise LauncherError("Name is required.")
            managed = self.rb_managed.isChecked()
            spec_text = self.version.currentText().strip() if managed else None
            label = None
            if managed:
                if not spec_text:
                    raise LauncherError("Choose an OBS version.")
                label = acquire.label_for(spec_text)
            self.result_values = {
                "name": name,
                "use_system_obs": not managed,
                "spec_text": spec_text,
                "label": label,
                "browser_support": self.browser.isChecked(),
                "gpu_mode": self.gpu.currentData(),
                "launch_args": shlex.split(self.args.text()),
                "custom_env": _parse_env_text(self.env.toPlainText()),
                "use_default": bool(self.use_default and self.use_default.isChecked()),
            }
        except (LauncherError, ValueError) as exc:
            QMessageBox.warning(self, "Invalid settings", str(exc))
            return
        self.accept()


class CloneDialog(QDialog):
    def __init__(self, src: Instance, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Clone {src.name}")
        form = QFormLayout(self)
        self.name = QLineEdit(f"{src.name} (copy)")
        form.addRow("New name", self.name)
        port = instances.get_ws_port(src)
        self.bump = QCheckBox(
            f"Increment obs-websocket port ({port} → next free)" if port else
            "Increment obs-websocket port (no websocket config yet)"
        )
        self.bump.setChecked(True)
        self.bump.setEnabled(port is not None)
        form.addRow("", self.bump)
        form.addRow("", QLabel("Copies scenes, profiles, plugins and settings. Cache and logs are not copied."))
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)


class VersionsDialog(QDialog):
    """Installed runtimes, Tier 1 catalogue, and custom source builds."""

    def __init__(self, cfg: Config, window, parent=None):
        super().__init__(parent)
        self.cfg = cfg
        self.window = window  # MainWindow: start_job(), refresh()
        self.setWindowTitle("OBS Versions")
        self.resize(820, 520)

        tabs = QTabWidget()
        tabs.addTab(self._installed_tab(), "Installed")
        tabs.addTab(self._available_tab(), "Download (Tier 1)")
        tabs.addTab(self._build_tab(), "Build from source")
        layout = QVBoxLayout(self)
        layout.addWidget(tabs)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        layout.addWidget(bb)
        self.window.jobs.job_finished.connect(lambda _j: self.reload())
        self.reload()

    # ---- tabs
    def _table(self, headers):
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setSelectionBehavior(QAbstractItemView.SelectRows)
        t.setSelectionMode(QAbstractItemView.SingleSelection)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.verticalHeader().setVisible(False)
        t.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        t.horizontalHeader().setStretchLastSection(True)
        return t

    def _installed_tab(self):
        w = QWidget(); l = QVBoxLayout(w)
        self.installed = self._table(["Runtime", "Tier", "Provider", "Installed", "Used by"])
        l.addWidget(self.installed)
        row = QHBoxLayout()
        b = QPushButton("Import AppImage…"); b.clicked.connect(self._import); row.addWidget(b)
        b = QPushButton("Open folder"); b.clicked.connect(self._open_selected); row.addWidget(b)
        row.addStretch(1)
        b = QPushButton("Remove"); b.clicked.connect(self._remove_selected); row.addWidget(b)
        l.addLayout(row)
        return w

    def _available_tab(self):
        w = QWidget(); l = QVBoxLayout(w)
        self.available = self._table(["Version", "Released", "Browser build", "No-browser build"])
        l.addWidget(self.available)
        row = QHBoxLayout()
        b = QPushButton("Refresh manifest"); b.clicked.connect(self._refresh_manifest); row.addWidget(b)
        row.addStretch(1)
        b = QPushButton("Install with browser"); b.clicked.connect(lambda: self._install_selected(True)); row.addWidget(b)
        b = QPushButton("Install without browser"); b.clicked.connect(lambda: self._install_selected(False)); row.addWidget(b)
        l.addLayout(row)
        return w

    def _build_tab(self):
        w = QWidget(); l = QVBoxLayout(w)
        info = QLabel(
            "Compile any OBS release, beta, commit, pull request or fork inside a throw-away "
            "container (Tier 3). Paste e.g.\n"
            "  https://github.com/obsproject/obs-studio/releases/tag/33.0.1\n"
            "  https://github.com/obsproject/obs-studio/pull/12345\n"
            "  someone/obs-studio@my-branch     or a commit sha"
        )
        info.setWordWrap(True)
        l.addWidget(info)
        form = QFormLayout()
        self.src = QLineEdit(); self.src.setPlaceholderText("GitHub URL, tag, sha, or owner/repo@ref")
        form.addRow("Source", self.src)
        self.src_browser = QCheckBox("Include Browser Source (downloads matching CEF)")
        self.src_browser.setChecked(True)
        form.addRow("", self.src_browser)
        self.src_hint = QLabel(); self.src_hint.setStyleSheet("color: palette(placeholder-text);")
        form.addRow("", self.src_hint)
        self.src.textChanged.connect(self._update_src_hint)
        l.addLayout(form)
        row = QHBoxLayout(); row.addStretch(1)
        b = QPushButton("Install (try Tier 1 → 2 → 3)"); b.clicked.connect(lambda: self._build(False)); row.addWidget(b)
        b = QPushButton("Build from source (Tier 3)"); b.clicked.connect(lambda: self._build(True)); row.addWidget(b)
        l.addLayout(row)
        l.addStretch(1)
        return w

    # ---- data
    def reload(self):
        users: dict[str, list[str]] = {}
        for i in instances.list_all():
            if not i.use_system_obs and i.obs_version:
                users.setdefault(versions.version_key(i.obs_version, i.browser_support), []).append(i.id)
        rows = versions.list_installed()
        self.installed.setRowCount(len(rows))
        for r, iv in enumerate(rows):
            vals = [iv.key, iv.meta.source_tier, iv.meta.provider, iv.meta.installed_at, ", ".join(users.get(iv.key, []))]
            for c, v in enumerate(vals):
                item = QTableWidgetItem(v)
                if c == 0:
                    item.setData(Qt.UserRole, iv.key)
                    item.setToolTip(iv.meta.notes or iv.meta.source_url)
                self.installed.setItem(r, c, item)

        installed = {iv.key for iv in rows}
        try:
            entries = manifest.load(self.cfg)
        except LauncherError:
            entries = []
        self.available.setRowCount(len(entries))
        for r, e in enumerate(entries):
            item = QTableWidgetItem(e.version); item.setData(Qt.UserRole, e.version)
            self.available.setItem(r, 0, item)
            self.available.setItem(r, 1, QTableWidgetItem(e.release_date))
            for c, variant in ((2, "browser"), (3, "nobrowser")):
                cands = e.candidates(variant)
                if not cands:
                    txt = "—"
                elif f"{e.version}-{variant}" in installed:
                    txt = "✔ installed"
                else:
                    txt = f"{cands[0].provider}" + (f" · {human_size(cands[0].size)}" if cands[0].size else "")
                self.available.setItem(r, c, QTableWidgetItem(txt))

    def _selected(self, table) -> str | None:
        rows = table.selectionModel().selectedRows()
        if not rows:
            return None
        return table.item(rows[0].row(), 0).data(Qt.UserRole)

    # ---- actions
    def _install_selected(self, browser: bool):
        version = self._selected(self.available)
        if not version:
            return
        self.window.start_install(version, browser)

    def _refresh_manifest(self):
        try:
            QMessageBox.information(self, "Manifest", manifest.refresh(self.cfg))
        except LauncherError as exc:
            QMessageBox.warning(self, "Manifest", str(exc))
        self.reload()

    def _remove_selected(self):
        key = self._selected(self.installed)
        if not key:
            return
        users = [i.id for i in instances.list_all() if not i.use_system_obs and i.obs_version
                 and versions.version_key(i.obs_version, i.browser_support) == key]
        msg = f"Remove runtime {key}?"
        if users:
            msg += f"\n\nIt is used by: {', '.join(users)}. Those instances keep their data but won't launch until switched."
        if QMessageBox.question(self, "Remove runtime", msg) != QMessageBox.Yes:
            return
        versions.remove_version(key)
        self.reload()
        self.window.refresh()

    def _open_selected(self):
        key = self._selected(self.installed)
        if key:
            instances.open_folder(versions.version_dir(key))

    def _import(self):
        path, _ = QFileDialog.getOpenFileName(self, "Select OBS AppImage", str(Path.home()), "AppImage (*.AppImage);;All files (*)")
        if not path:
            return
        version, ok = QInputDialog.getText(self, "Version label", "Version label for this AppImage (e.g. 33.0.1):")
        if not ok or not version.strip():
            return
        browser = QMessageBox.question(self, "Browser", "Does this AppImage include Browser Source (CEF)?") == QMessageBox.Yes
        self.window.start_job(
            f"Import {Path(path).name}",
            lambda job: versions.import_appimage(Path(path), version.strip(), browser, job.log),
        )

    def _update_src_hint(self, text):
        try:
            s = source_spec.parse(text) if text.strip() else None
        except LauncherError as exc:
            self.src_hint.setText(f"⚠ {exc}")
            return
        if s is None:
            self.src_hint.setText("")
            return
        img = self.cfg.tier3_image_for(s.major)
        self.src_hint.setText(f"{s.kind} {s.ref} from {s.repo_url} → runtime “{s.label}”, built in {img}")

    def _build(self, tier3_only: bool):
        text = self.src.text().strip()
        if not text:
            return
        try:
            source_spec.parse(text)
        except LauncherError as exc:
            QMessageBox.warning(self, "Source", str(exc))
            return
        self.window.start_install(text, self.src_browser.isChecked(), tiers=(3,) if tier3_only else acquire.ALL_TIERS)


class PluginManagerDialog(QDialog):
    """Per-instance plugin manager: add from .deb/.zip/.tar.*/.so (drag & drop works too), remove."""

    def __init__(self, inst: Instance, parent=None):
        super().__init__(parent)
        self.inst = inst
        self.setWindowTitle(f"Plugins: {inst.name}")
        self.resize(760, 420)
        self.setAcceptDrops(True)

        layout = QVBoxLayout(self)
        self.running_note = QLabel("OBS is running for this instance: changes take effect after you restart it.")
        self.running_note.setStyleSheet("background: #8a6d1f; color: white; padding: 6px; border-radius: 4px;")
        self.running_note.setWordWrap(True)
        layout.addWidget(self.running_note)

        hint = QLabel("Add a plugin's Linux package: .deb, .zip, .tar.gz/.xz/.zst or a bare .so. "
                      "Packages inside a .zip are found too. You can also drop files on this window.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: palette(placeholder-text);")
        layout.addWidget(hint)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Plugin", "Version", "Installed from", "Status"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.table, 1)

        row = QHBoxLayout()
        add = QPushButton("Add Plugin…")
        add.clicked.connect(self._add_dialog)
        self.remove_btn = QPushButton("Remove")
        self.remove_btn.clicked.connect(self._remove_selected)
        folder = QPushButton("Open Folder")
        folder.clicked.connect(lambda: instances.open_folder(self.inst.plugins_dir))
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row.addWidget(add); row.addWidget(self.remove_btn); row.addWidget(folder)
        row.addStretch(1); row.addWidget(close)
        layout.addLayout(row)
        self.refresh()

    # ------------------------------------------------------------------ table
    def refresh(self):
        from .. import plugins, runner
        self.running_note.setVisible(runner.is_running(self.inst))
        rows = plugins.list_installed(self.inst)
        self.table.setRowCount(len(rows))
        for r, p in enumerate(rows):
            issues = plugins.problems(p.module, self.inst)
            source = p.source or ("added by hand" if not p.managed else "")
            cells = [p.name, p.version or "–", source, "OK" if not issues else "⚠ " + "; ".join(issues)]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setData(Qt.UserRole, p.name)
                if c == 3:
                    item.setToolTip("\n".join(issues) if issues else f"{p.path}")
                    if issues:
                        item.setForeground(Qt.red)
                self.table.setItem(r, c, item)
        if not rows:
            self.table.setRowCount(1)
            empty = QTableWidgetItem("No plugins yet. Click “Add Plugin…” or drop a package here.")
            empty.setFlags(Qt.NoItemFlags)
            self.table.setItem(0, 0, empty)
            self.table.setSpan(0, 0, 1, 4)
        else:
            self.table.clearSpans()
        self._update_buttons()

    def _selected_names(self) -> list[str]:
        names = {i.data(Qt.UserRole) for i in self.table.selectedItems() if i.data(Qt.UserRole)}
        return sorted(names)

    def _update_buttons(self):
        self.remove_btn.setEnabled(bool(self._selected_names()))

    # ------------------------------------------------------------------ add
    def _add_dialog(self):
        from .. import plugins
        files, _ = QFileDialog.getOpenFileNames(
            self, "Add OBS plugin", str(Path.home() / "Downloads"), f"{plugins.FILE_FILTER};;All files (*)")
        if files:
            self.add_files([Path(f) for f in files])

    def add_files(self, files: list[Path]):
        from PySide6.QtGui import QGuiApplication
        from .. import plugins
        installed, warnings, failures = [], [], []
        for f in files:
            QGuiApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                pkg = plugins.open_package(f)
            except LauncherError as exc:
                failures.append(f"{f.name}: {exc}")
                continue
            finally:
                QGuiApplication.restoreOverrideCursor()
            with pkg:
                if not pkg.candidates:
                    failures.append(f"{f.name}: {pkg.notes[0] if pkg.notes else 'no OBS plugin found'}")
                    continue
                names = [c.name for c in pkg.candidates]
                existing = sorted({p.name for p in plugins.list_installed(self.inst)} & set(names))
                if existing and QMessageBox.question(
                        self, "Replace plugin",
                        f"{', '.join(existing)} is already installed in {self.inst.name}. Replace it with the "
                        f"version from {f.name}?") != QMessageBox.Yes:
                    names = [n for n in names if n not in existing]
                    if not names:
                        continue
                try:
                    for p in plugins.install(pkg, self.inst, names):
                        installed.append(f"{p.name} {p.version}".strip())
                        warnings += [f"{p.name}: {w}" for w in plugins.problems(p.module, self.inst)]
                except (LauncherError, OSError) as exc:
                    failures.append(f"{f.name}: {exc}")
                warnings += [f"{f.name}: {n}" for n in pkg.notes]
        self.refresh()
        if failures or warnings:
            parts = []
            if installed:
                parts.append("Installed: " + ", ".join(installed))
            if warnings:
                parts.append("Warnings:\n• " + "\n• ".join(warnings))
            if failures:
                parts.append("Not installed:\n• " + "\n• ".join(failures))
            box = QMessageBox.warning if failures and not installed else QMessageBox.information
            box(self, "Add plugin", "\n\n".join(parts))

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        files = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
        if files:
            event.acceptProposedAction()
            self.add_files(files)

    # ------------------------------------------------------------------ remove
    def _remove_selected(self):
        from .. import plugins
        names = self._selected_names()
        if not names or QMessageBox.question(
                self, "Remove plugin",
                f"Remove {', '.join(names)} from {self.inst.name}?\n\n"
                "The plugin's files are deleted. Its settings in your scenes stay, so re-adding it later "
                "brings its sources back.") != QMessageBox.Yes:
            return
        for n in names:
            try:
                plugins.remove(self.inst, n)
            except (LauncherError, OSError) as exc:
                QMessageBox.warning(self, "Remove plugin", str(exc))
        self.refresh()


class PathCheckDialog(QDialog):
    """Missing recording folders / scene files, with proposed fixes.

    launching=True: shown before a launch; buttons Fix & Launch / Launch Without Fixing / Cancel,
    and `self.choice` is "launch" or "cancel" afterwards. Otherwise a standalone checker.
    """

    COL_APPLY, COL_WHERE, COL_OLD, COL_NEW = range(4)

    def __init__(self, inst: Instance, report=None, launching: bool = False, parent=None):
        from .. import pathcheck, runner
        super().__init__(parent)
        self.inst = inst
        self.launching = launching
        self.choice = "cancel"
        self.report = report or pathcheck.scan(inst)
        self.running = runner.is_running(inst)
        self.setWindowTitle(f"Check paths: {inst.name}")
        self.resize(980, 460)

        layout = QVBoxLayout(self)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        if self.running:
            note = QLabel("OBS is running for this instance. Close it before fixing: OBS rewrites its "
                          "config when it exits and would undo the changes.")
            note.setWordWrap(True)
            note.setStyleSheet("background: #8a6d1f; color: white; padding: 6px; border-radius: 4px;")
            layout.addWidget(note)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Fix", "Used by", "Missing path", "New path"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setWordWrap(False)
        hdr = self.table.horizontalHeader()
        hdr.setSectionResizeMode(self.COL_APPLY, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(self.COL_WHERE, QHeaderView.Interactive)
        hdr.setSectionResizeMode(self.COL_OLD, QHeaderView.Interactive)
        hdr.setSectionResizeMode(self.COL_NEW, QHeaderView.Stretch)
        self.table.setColumnWidth(self.COL_WHERE, 230)
        self.table.setColumnWidth(self.COL_OLD, 300)
        layout.addWidget(self.table, 1)

        tools = QHBoxLayout()
        map_btn = QPushButton("Map a Folder…")
        map_btn.setToolTip("Tell the launcher where a folder from the old computer/install is now; "
                           "every missing path under it is rewritten (remembered for this instance)")
        map_btn.clicked.connect(self._map_folder)
        tools.addWidget(map_btn)
        self.show_ignored_btn = QPushButton()
        self.show_ignored_btn.clicked.connect(self._unignore)
        tools.addWidget(self.show_ignored_btn)
        tools.addStretch(1)
        self.ignore_box = QCheckBox("Don't warn again about paths left unfixed")
        tools.addWidget(self.ignore_box)
        layout.addLayout(tools)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        if launching:
            self.fix_btn = QPushButton("Fix && Launch")
            self.fix_btn.clicked.connect(lambda: self._finish(fix=True, launch=True))
            skip = QPushButton("Launch Without Fixing")
            skip.clicked.connect(lambda: self._finish(fix=False, launch=True))
            cancel = QPushButton("Cancel")
            cancel.clicked.connect(self.reject)
            for b in (self.fix_btn, skip, cancel):
                buttons.addWidget(b)
        else:
            self.fix_btn = QPushButton("Apply Fixes")
            self.fix_btn.clicked.connect(lambda: self._finish(fix=True, launch=False))
            close = QPushButton("Close")
            close.clicked.connect(lambda: self._finish(fix=False, launch=False))
            buttons.addWidget(self.fix_btn)
            buttons.addWidget(close)
        self.fix_btn.setDefault(True)
        layout.addLayout(buttons)
        self._fill()

    # ------------------------------------------------------------------ table
    def _fill(self):
        r = self.report
        issues = r.issues
        if not issues:
            self.summary.setText(f"<b>All folders and files used by “{self.inst.name}” exist on this computer.</b>")
        else:
            n_out = sum(1 for i in issues if i.kind == "output")
            parts = []
            if n_out:
                parts.append(f"{n_out} recording folder(s) don't exist (OBS then reports “not sufficient disk "
                             "space”, even when recording to a URL)")
            if len(issues) - n_out:
                parts.append(f"{len(issues) - n_out} file(s) used by scenes are missing")
            self.summary.setText(
                f"<b>{'; '.join(parts)}.</b><br>Proposed fixes are ticked; untick to leave a path as it is. "
                "Use <i>Locate…</i> or <i>Map a Folder…</i> for anything not found automatically.")
        self.table.setRowCount(len(issues))
        self._editors = []
        for row, issue in enumerate(issues):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            chk.setCheckState(Qt.Checked if issue.proposed else Qt.Unchecked)
            self.table.setItem(row, self.COL_APPLY, chk)
            where = QTableWidgetItem(issue.where)
            where.setToolTip(f"{issue.where}\n{issue.file}")
            where.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(row, self.COL_WHERE, where)
            old = QTableWidgetItem(issue.old)
            old.setToolTip(issue.old)
            old.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(row, self.COL_OLD, old)

            cell = QWidget()
            h = QHBoxLayout(cell)
            h.setContentsMargins(2, 0, 2, 0)
            edit = QLineEdit(issue.proposed or "")
            edit.setPlaceholderText("not found: Locate… or Map a Folder…")
            edit.setToolTip(f"Found via: {issue.rule}" if issue.rule else "")
            edit.textEdited.connect(lambda _t, rw=row: self.table.item(rw, self.COL_APPLY).setCheckState(Qt.Checked))
            btn = QPushButton("Browse…" if issue.kind == "output" else "Locate…")
            btn.clicked.connect(lambda _c=False, i=issue, e=edit, rw=row: self._locate(i, e, rw))
            h.addWidget(edit, 1)
            h.addWidget(btn)
            self.table.setCellWidget(row, self.COL_NEW, cell)
            self._editors.append(edit)
        self.table.resizeRowsToContents()
        self.show_ignored_btn.setVisible(r.ignored > 0)
        self.show_ignored_btn.setText(f"Show {r.ignored} Ignored")
        self.ignore_box.setVisible(bool(issues))
        self.fix_btn.setEnabled(bool(issues) and not self.running)

    def _rescan(self):
        from .. import pathcheck
        self.report = pathcheck.scan(self.inst)
        self._fill()

    # ------------------------------------------------------------------ actions
    def _locate(self, issue, edit: QLineEdit, row: int):
        from .. import pathcheck
        start = edit.text() or str(Path.home())
        if issue.kind == "output":
            new = QFileDialog.getExistingDirectory(self, "Choose recording folder", start)
            if new:
                edit.setText(new)
                self.table.item(row, self.COL_APPLY).setCheckState(Qt.Checked)
            return
        new, _ = QFileDialog.getOpenFileName(self, f"Locate {Path(issue.old).name}", str(Path(start).parent))
        if not new:
            return
        old_p, new_p = Path(issue.old), Path(new)
        if old_p.name == new_p.name and old_p.parent != new_p.parent:
            # Same file name in another folder: remember the folder move so siblings resolve too.
            pathcheck.add_mapping(self.inst, str(old_p.parent), str(new_p.parent))
            self._rescan()
        else:
            edit.setText(new)
            self.table.item(row, self.COL_APPLY).setCheckState(Qt.Checked)

    def _map_folder(self):
        from .. import pathcheck
        suggestions = self.report.old_roots + sorted({str(Path(i.old).parent) for i in self.report.unresolved})
        old, ok = QInputDialog.getItem(
            self, "Map a folder", "Folder as it was on the old computer / install\n"
            "(e.g. the old home folder or the portable OBS folder):", suggestions or [""], 0, True)
        if not ok or not old.strip():
            return
        new = QFileDialog.getExistingDirectory(self, f"Where is “{old}” on this computer?", str(Path.home()))
        if new:
            pathcheck.add_mapping(self.inst, old.strip(), new)
            self._rescan()

    def _unignore(self):
        from .. import pathcheck
        pathcheck.clear_ignored(self.inst)
        self._rescan()

    def _finish(self, fix: bool, launch: bool):
        from .. import pathcheck
        fixes, left = [], []
        for row, issue in enumerate(self.report.issues):
            new = self._editors[row].text().strip()
            if fix and self.table.item(row, self.COL_APPLY).checkState() == Qt.Checked and new:
                fixes.append((issue, new))
            else:
                left.append(issue.old)
        if fixes:
            try:
                n = pathcheck.apply(self.inst, fixes)
            except (OSError, ValueError, LauncherError) as exc:
                QMessageBox.warning(self, "Fix paths", f"Could not apply the fixes:\n{exc}")
                return
            if not launch:
                QMessageBox.information(self, "Fix paths", f"Updated {n} path(s) in “{self.inst.name}”.")
        if left and self.ignore_box.isChecked():
            pathcheck.ignore(self.inst, left)
        if launch:
            self.choice = "launch"
            self.accept()
        elif fixes:
            self._rescan()
        else:
            self.accept()
