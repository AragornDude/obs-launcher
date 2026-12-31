"""Small shared helpers: atomic JSON IO, timestamps, slugs."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SLUG_RE = re.compile(r"[^a-z0-9]+")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def timestamp_for_filename() -> str:
    return datetime.now().strftime("%Y-%m-%d_%H-%M-%S")


def slugify(text: str) -> str:
    slug = _SLUG_RE.sub("-", text.lower()).strip("-")
    return slug[:64] or "instance"


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def write_json_atomic(path: Path, data: Any) -> None:
    """Write JSON via temp file + rename so a crash never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def human_size(num: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if abs(num) < 1024 or unit == "GiB":
            return f"{num:.1f} {unit}" if unit != "B" else f"{int(num)} B"
        num /= 1024
    return f"{num:.1f} GiB"


class LauncherError(Exception):
    """User-facing error; message is shown verbatim by CLI and GUI."""


# Variables that describe the *launcher's* own environment (a venv, or the launcher's AppImage)
# and must not leak into OBS or into AppImages the launcher runs.
LAUNCHER_ENV = (
    "VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH",
    "APPIMAGE", "APPDIR", "ARGV0", "OWD", "OBS_LAUNCHER_BUNDLE",
)


def child_env(base=None) -> dict:
    """Environment for processes the launcher starts (OBS, AppImage extraction).

    When the launcher runs from its own AppImage/bundle, AppRun sets OBS_LAUNCHER_BUNDLE to the
    bundle's root; any variable pointing inside it (e.g. SSL_CERT_FILE) is dropped too. OBS
    outlives the launcher, and an AppImage's mount disappears when the launcher exits.
    """
    import os
    env = dict(os.environ if base is None else base)
    bundle = env.get("OBS_LAUNCHER_BUNDLE", "")
    out = {}
    for k, v in env.items():
        if k in LAUNCHER_ENV:
            continue
        if bundle and bundle in v:
            continue
        out[k] = v
    return out
