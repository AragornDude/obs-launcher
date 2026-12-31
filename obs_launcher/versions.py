"""Installed, immutable OBS runtimes under versions/<version>-<variant>/.

Every acquisition tier produces the same normalized layout:

    versions/<key>/meta.json
    versions/<key>/squashfs-root/AppRun
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import paths
from .util import LauncherError, now_iso, read_json, write_json_atomic

VARIANTS = ("browser", "nobrowser")
VERSION_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,79}$")

LogFn = Callable[[str], None]


def variant_for(browser: bool) -> str:
    return "browser" if browser else "nobrowser"


def version_key(version: str, browser: bool) -> str:
    return f"{version}-{variant_for(browser)}"


def validate_version_label(version: str) -> str:
    if not VERSION_LABEL_RE.match(version):
        raise LauncherError(
            f"Invalid version label {version!r}: use letters, digits, '.', '_', '+', '-' (max 80 chars)."
        )
    return version


@dataclass
class VersionMeta:
    version: str
    variant: str
    source_tier: str  # "tier1" | "tier2" | "tier3" | "import"
    provider: str = ""
    source_url: str = ""
    sha256: str = ""
    installed_at: str = field(default_factory=now_iso)
    capabilities: dict = field(default_factory=dict)
    notes: str = ""

    @property
    def key(self) -> str:
        return f"{self.version}-{self.variant}"


@dataclass
class InstalledVersion:
    key: str
    path: Path
    meta: VersionMeta

    @property
    def apprun(self) -> Path:
        return self.path / "squashfs-root" / "AppRun"

    @property
    def browser(self) -> bool:
        return self.meta.variant == "browser"


def version_dir(key: str) -> Path:
    return paths.versions_dir() / key


def get_installed(version: str, browser: bool) -> Optional[InstalledVersion]:
    return get_installed_key(version_key(version, browser))


def get_installed_key(key: str) -> Optional[InstalledVersion]:
    d = version_dir(key)
    raw = read_json(d / "meta.json")
    if not raw or not (d / "squashfs-root" / "AppRun").exists():
        return None
    known = {k: v for k, v in raw.items() if k in VersionMeta.__dataclass_fields__}
    return InstalledVersion(key=key, path=d, meta=VersionMeta(**known))


def list_installed() -> list[InstalledVersion]:
    root = paths.versions_dir()
    if not root.is_dir():
        return []
    out = []
    for entry in sorted(root.iterdir()):
        if entry.is_dir() and not entry.name.startswith("."):
            iv = get_installed_key(entry.name)
            if iv:
                out.append(iv)
    return out


def remove_version(key: str) -> None:
    d = version_dir(key)
    if not d.exists():
        raise LauncherError(f"Version {key} is not installed.")
    shutil.rmtree(d)


# --------------------------------------------------------------------------- install helpers

_install_lock = threading.Lock()


def commit_appdir(staged_appdir: Path, meta: VersionMeta) -> InstalledVersion:
    """Atomically move a staged squashfs-root into versions/<key>/ and write meta.json."""
    apprun = staged_appdir / "AppRun"
    if not apprun.exists():
        raise LauncherError(f"Staged runtime has no AppRun: {staged_appdir}")
    _ensure_executable(apprun)
    target = version_dir(meta.key)
    with _install_lock:
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        os.replace(staged_appdir, target / "squashfs-root")
        write_json_atomic(target / "meta.json", asdict(meta))
    iv = get_installed_key(meta.key)
    assert iv is not None
    return iv


def extract_appimage(appimage: Path, workdir: Path, log: LogFn, cancel: Optional[threading.Event] = None) -> Path:
    """Run `<AppImage> --appimage-extract` inside workdir and return the squashfs-root path.

    Extracting once at install time removes the FUSE requirement and the per-launch
    /tmp mount cost when several instances start at once.
    """
    _ensure_executable(appimage)
    workdir.mkdir(parents=True, exist_ok=True)
    out = workdir / "squashfs-root"
    for stale in (out, workdir / "AppDir"):
        if stale.is_symlink():
            stale.unlink()
        elif stale.exists():
            shutil.rmtree(stale)
    log(f"Extracting {appimage.name} ...")
    env = dict(os.environ)
    env.pop("APPIMAGE", None)
    env.pop("APPDIR", None)
    proc = subprocess.Popen(
        [str(appimage.resolve()), "--appimage-extract"],
        cwd=workdir,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        while True:
            try:
                proc.wait(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if cancel is not None and cancel.is_set():
                    proc.kill()
                    proc.wait()
                    raise LauncherError("Cancelled.")
    finally:
        err = proc.stderr.read() if proc.stderr else ""
    if proc.returncode != 0 or not (out / "AppRun").exists():
        raise LauncherError(
            f"AppImage extraction failed (exit {proc.returncode}). {err.strip()[-500:]}"
        )
    log("Extraction complete.")
    # uruntime-based AppImages (e.g. pkgforge "anylinux") extract to AppDir/ and make
    # squashfs-root a symlink to it; return the real directory so it can be moved.
    return out.resolve() if out.is_symlink() else out


def validate_runtime(appdir: Path, browser: bool) -> list[str]:
    """Cheap structural checks on an extracted runtime. Returns a list of problems (empty = OK)."""
    problems = []
    if not (appdir / "AppRun").exists():
        problems.append("no AppRun")
    has_cef = any(appdir.rglob("libcef.so"))
    core_browser = [p for p in appdir.rglob("obs-browser.so") if p.parent.name == "core"]
    if browser and not has_cef:
        problems.append("browser variant requested but the runtime contains no libcef.so")
    if not browser and core_browser and not has_cef:
        # OBS 33+ compiles a fixed list of "core" modules and refuses to start if any fails to load.
        # "Lite" repacks that strip libcef from a browser-enabled build therefore cannot run.
        problems.append(
            "obs-browser is a core module in this build but libcef was stripped; OBS 33+ will refuse "
            "to start (a no-browser runtime must be compiled with ENABLE_BROWSER=OFF, e.g. Tier 3)"
        )
    return problems


def import_appimage(appimage: Path, version: str, browser: bool, log: LogFn, keep_source: bool = True) -> InstalledVersion:
    """Milestone-1 path: register a manually downloaded AppImage as a runtime."""
    validate_version_label(version)
    if not appimage.is_file():
        raise LauncherError(f"No such file: {appimage}")
    staging = paths.downloads_dir() / f"import-{version_key(version, browser)}"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        work_copy = staging / "obs.AppImage"
        shutil.copy2(appimage, work_copy)
        appdir = extract_appimage(work_copy, staging, log)
        for problem in validate_runtime(appdir, browser):
            log(f"warning: {problem}")
        from .download import sha256_file

        meta = VersionMeta(
            version=version,
            variant=variant_for(browser),
            source_tier="import",
            provider="manual",
            source_url=str(appimage.resolve()),
            sha256=sha256_file(work_copy),
            capabilities={"browser": browser},
        )
        iv = commit_appdir(appdir, meta)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    if not keep_source:
        appimage.unlink(missing_ok=True)
    log(f"Installed {iv.key}")
    return iv


def _ensure_executable(p: Path) -> None:
    mode = p.stat().st_mode
    p.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
