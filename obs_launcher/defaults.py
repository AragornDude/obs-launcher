"""Default OBS settings applied to new instances.

A snapshot of one instance's *settings* (everything in OBS's Settings window, but no scenes) is stored under
<data_root>/defaults/obs-studio and copied into every new instance created with
use_default=True.

What counts as settings:
    global.ini        app-wide settings (theme, renderer, auto-update, ...)
    user.ini          user settings (window/dock layout, hotkey focus, websocket, ...)
    plugin_config/    per-plugin settings (obs-websocket, rtmp-services, ...)
    plugin_manager/   which third-party modules are enabled (OBS 32+)
    the active profile  basic/profiles/<active>/: OBS keeps the Settings-window values there
                      (Output, Video resolution/FPS, Audio, Stream service + key, Hotkeys, encoders)

Never copied: scene collections (basic/scenes), other profiles, logs, crashes, profiler data, updates,
the plugins folder, and plugin_config/obs-browser (CEF cache/cookies, can be hundreds of MB).

The snapshot is sanitised so it can't tie a new instance back to its source:
    global.ini  [Locations] removed (OBS 31+ stores absolute config paths there),
                InstallGUID removed (OBS generates a fresh one)
    user.ini    [Basic] SceneCollection/SceneCollectionFile removed, so the new instance starts
                with its own empty scene collection (Profile/ProfileDir kept: they name the copied profile)
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import paths
from .instances import Instance, _read_ini, bump_ws_port, strip_ini_keys, strip_ini_section
from .util import LauncherError, now_iso, read_json, write_json_atomic

INCLUDE = ("global.ini", "user.ini", "plugin_config", "plugin_manager")
SKIP_PLUGIN_CONFIG = {"obs-browser"}
SCENE_KEYS = ("SceneCollection", "SceneCollectionFile")
PROFILE_SNAPSHOT = "profile"  # <snapshot>/profile/<ProfileDir>/...


def defaults_dir() -> Path:
    return paths.data_root() / "defaults"


def _snapshot_dir() -> Path:
    return defaults_dir() / "obs-studio"


def _meta_file() -> Path:
    return defaults_dir() / "default.json"


@dataclass
class DefaultInfo:
    source_id: str
    source_name: str
    obs_version: Optional[str]
    saved_at: str

    @property
    def summary(self) -> str:
        ver = f", OBS {self.obs_version}" if self.obs_version else ""
        return f"from “{self.source_name}”{ver}, saved {self.saved_at[:16].replace('T', ' ')}"


def get() -> Optional[DefaultInfo]:
    data = read_json(_meta_file())
    if not isinstance(data, dict) or not _snapshot_dir().is_dir():
        return None
    try:
        return DefaultInfo(data["source_id"], data["source_name"], data.get("obs_version"), data["saved_at"])
    except KeyError:
        return None


def _ignore(src_root: Path):
    def ignore(directory: str, names: list[str]) -> set[str]:
        if Path(directory) == src_root / "plugin_config":
            return {n for n in names if n in SKIP_PLUGIN_CONFIG}
        return set()
    return ignore


def _active_profile_dir(obs_config: Path) -> Optional[Path]:
    """basic/profiles/<ProfileDir> named in user.ini (OBS 31+) or global.ini (<= 30)."""
    for ini in ("user.ini", "global.ini"):
        cp = _read_ini(obs_config / ini)
        if cp is not None and cp.has_option("Basic", "ProfileDir"):
            d = obs_config / "basic" / "profiles" / cp.get("Basic", "ProfileDir")
            if (d / "basic.ini").is_file():
                return d
    return None


def save_from(inst: Instance) -> DefaultInfo:
    """Snapshot `inst`'s settings as the default. OBS writes its ini files on exit, so changes
    made in a still-running OBS may not be on disk yet."""
    src = inst.obs_config_dir
    if not any((src / name).exists() for name in INCLUDE):
        raise LauncherError(f"{inst.name} has no OBS settings yet. Launch it once and close OBS first.")

    root = defaults_dir()
    root.mkdir(parents=True, exist_ok=True)
    staging = root / ".staging"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    try:
        for name in INCLUDE:
            s = src / name
            if s.is_dir():
                shutil.copytree(s, staging / name, ignore=_ignore(src), symlinks=False)
            elif s.is_file():
                shutil.copy2(s, staging / name)
        profile_dir = _active_profile_dir(src)
        if profile_dir is not None:
            shutil.copytree(profile_dir, staging / PROFILE_SNAPSHOT / profile_dir.name, symlinks=False)
        else:
            # No profile to carry over: let OBS create its own.
            strip_ini_keys(staging / "user.ini", "Basic", ("Profile", "ProfileDir"))
        strip_ini_section(staging / "global.ini", "Locations")
        strip_ini_keys(staging / "global.ini", "General", ("InstallGUID",))
        strip_ini_keys(staging / "user.ini", "Basic", SCENE_KEYS)

        shutil.rmtree(_snapshot_dir(), ignore_errors=True)
        staging.rename(_snapshot_dir())
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    info = DefaultInfo(inst.id, inst.name, inst.runtime_label() if not inst.use_system_obs else "system", now_iso())
    write_json_atomic(_meta_file(), info.__dict__)
    return info


def clear() -> bool:
    existed = get() is not None
    shutil.rmtree(_snapshot_dir(), ignore_errors=True)
    _meta_file().unlink(missing_ok=True)
    return existed


def apply_to(inst: Instance) -> Optional[tuple[int, int]]:
    """Copy the default settings into a (fresh) instance. Returns a websocket port change, if any."""
    snap = _snapshot_dir()
    if get() is None:
        raise LauncherError("No default settings have been saved.")
    dst = inst.obs_config_dir
    dst.mkdir(parents=True, exist_ok=True)
    for item in snap.iterdir():
        if item.name == PROFILE_SNAPSHOT:
            shutil.copytree(item, dst / "basic" / "profiles", dirs_exist_ok=True)
        elif item.is_dir():
            shutil.copytree(item, dst / item.name, dirs_exist_ok=True)
        else:
            shutil.copy2(item, dst / item.name)
    # Only moves the port if another instance already uses it.
    return bump_ws_port(inst, only_if_taken=True)
