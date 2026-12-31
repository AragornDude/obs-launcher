"""Filesystem layout under $XDG_DATA_HOME/obs-launcher."""

from __future__ import annotations

import os
from pathlib import Path


def data_root() -> Path:
    override = os.environ.get("OBS_LAUNCHER_HOME")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(Path.home(), ".local", "share")
    return Path(base) / "obs-launcher"


def config_file() -> Path:
    return data_root() / "config.json"


def manifests_dir() -> Path:
    return data_root() / "manifests"


def manifest_cache() -> Path:
    return manifests_dir() / "versions.json"


def versions_dir() -> Path:
    return data_root() / "versions"


def instances_dir() -> Path:
    return data_root() / "instances"


def downloads_dir() -> Path:
    """Staging area for in-flight downloads/builds (same filesystem as versions/ so renames are atomic)."""
    return data_root() / ".staging"


def ensure_layout() -> None:
    for d in (manifests_dir(), versions_dir(), instances_dir(), downloads_dir()):
        d.mkdir(parents=True, exist_ok=True)
