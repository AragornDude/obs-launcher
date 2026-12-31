"""Isolated user workspaces under instances/<id>/."""

from __future__ import annotations

import configparser
import json
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from . import paths
from .util import ID_RE, LauncherError, now_iso, read_json, slugify, write_json_atomic

GPU_MODES = ("auto", "cpu", "igpu", "dgpu")
DEFAULT_WEBSOCKET_PORT = 4455


@dataclass
class Instance:
    id: str
    name: str
    obs_version: Optional[str] = None
    use_system_obs: bool = False
    browser_support: bool = True
    gpu_mode: str = "auto"
    custom_env: dict = field(default_factory=dict)
    launch_args: list = field(default_factory=list)
    created_at: str = field(default_factory=now_iso)
    last_launched_at: Optional[str] = None

    # ---- paths
    @property
    def dir(self) -> Path:
        return paths.instances_dir() / self.id

    @property
    def config_dir(self) -> Path:
        return self.dir / "config"

    @property
    def data_dir(self) -> Path:
        return self.dir / "data"

    @property
    def cache_dir(self) -> Path:
        return self.dir / "cache"

    @property
    def logs_dir(self) -> Path:
        return self.dir / "logs"

    @property
    def obs_config_dir(self) -> Path:
        return self.config_dir / "obs-studio"

    @property
    def plugins_dir(self) -> Path:
        return self.obs_config_dir / "plugins"

    @property
    def pid_file(self) -> Path:
        return self.dir / "run.pid"

    def ensure_dirs(self) -> None:
        for d in (self.config_dir, self.data_dir, self.cache_dir, self.logs_dir, self.plugins_dir):
            d.mkdir(parents=True, exist_ok=True)

    def save(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        write_json_atomic(self.dir / "instance.json", asdict(self))

    def runtime_label(self) -> str:
        if self.use_system_obs:
            return "System OBS"
        return self.obs_version or "(no version)"


def _validate(inst: Instance) -> None:
    if not ID_RE.match(inst.id):
        raise LauncherError(
            f"Invalid instance id {inst.id!r}: lowercase letters, digits, '.', '_', '-' only."
        )
    if inst.gpu_mode not in GPU_MODES:
        raise LauncherError(f"Invalid gpu_mode {inst.gpu_mode!r}; choose one of {', '.join(GPU_MODES)}.")
    if not isinstance(inst.launch_args, list) or not all(isinstance(a, str) for a in inst.launch_args):
        raise LauncherError("launch_args must be a list of strings.")
    if not isinstance(inst.custom_env, dict):
        raise LauncherError("custom_env must be an object of string values.")
    inst.custom_env = {str(k): str(v) for k, v in inst.custom_env.items()}


def load(instance_id: str) -> Instance:
    raw = read_json(paths.instances_dir() / instance_id / "instance.json")
    if not isinstance(raw, dict):
        raise LauncherError(f"No such instance: {instance_id}")
    known = {k: v for k, v in raw.items() if k in Instance.__dataclass_fields__}
    known["id"] = instance_id  # directory name is authoritative
    inst = Instance(**known)
    _validate(inst)
    return inst


def list_all() -> list[Instance]:
    root = paths.instances_dir()
    if not root.is_dir():
        return []
    out = []
    for entry in sorted(root.iterdir()):
        if (entry / "instance.json").is_file():
            try:
                out.append(load(entry.name))
            except (LauncherError, json.JSONDecodeError, TypeError):
                continue
    return out


def unique_id(base: str) -> str:
    base = slugify(base)
    candidate, n = base, 2
    while (paths.instances_dir() / candidate).exists():
        candidate = f"{base}-{n}"
        n += 1
    return candidate


def create(
    name: str,
    instance_id: Optional[str] = None,
    obs_version: Optional[str] = None,
    use_system_obs: bool = False,
    browser_support: bool = True,
    gpu_mode: str = "auto",
    launch_args: Optional[list] = None,
    custom_env: Optional[dict] = None,
    use_default: bool = False,
) -> Instance:
    """Create an instance. use_default=True seeds it with the saved default settings (if any)."""
    instance_id = instance_id or unique_id(name)
    if (paths.instances_dir() / instance_id).exists():
        raise LauncherError(f"Instance {instance_id!r} already exists.")
    inst = Instance(
        id=instance_id,
        name=name,
        obs_version=obs_version,
        use_system_obs=use_system_obs,
        browser_support=browser_support,
        gpu_mode=gpu_mode,
        launch_args=list(launch_args or []),
        custom_env=dict(custom_env or {}),
    )
    _validate(inst)
    inst.ensure_dirs()
    inst.save()
    if use_default:
        from . import defaults
        if defaults.get() is not None:
            try:
                defaults.apply_to(inst)
            except BaseException:
                shutil.rmtree(inst.dir, ignore_errors=True)
                raise
    return inst


def update(inst: Instance) -> Instance:
    _validate(inst)
    inst.save()
    return inst


def delete(instance_id: str) -> None:
    from . import runner

    inst = load(instance_id)
    if runner.is_running(inst):
        raise LauncherError(f"Instance {instance_id} is running; stop it first.")
    shutil.rmtree(inst.dir)


def open_folder(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    xdg_open(path)


def xdg_open(path: Path) -> None:
    try:
        subprocess.Popen(
            ["xdg-open", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise LauncherError(f"xdg-open not found; folder is at {path}") from exc


# --------------------------------------------------------------------------- cloning

def clone(src_id: str, new_name: str, new_id: Optional[str] = None, bump_websocket_port: bool = True) -> tuple[Instance, Optional[tuple[int, int]]]:
    """Copy config/ + instance.json into a new instance.

    Returns (new_instance, (old_port, new_port) or None).
    """
    src = load(src_id)
    new_id = new_id or unique_id(new_name)
    if (paths.instances_dir() / new_id).exists():
        raise LauncherError(f"Instance {new_id!r} already exists.")
    dst = Instance(**{**asdict(src), "id": new_id, "name": new_name, "created_at": now_iso(), "last_launched_at": None})
    _validate(dst)
    dst.dir.mkdir(parents=True)
    try:
        if src.config_dir.exists():
            shutil.copytree(src.config_dir, dst.config_dir, symlinks=True)
        dst.ensure_dirs()
        dst.save()
        fix_locations(dst)
        port_change = bump_ws_port(dst) if bump_websocket_port else None
    except BaseException:
        shutil.rmtree(dst.dir, ignore_errors=True)
        raise
    return dst, port_change


def _ws_json_path(inst: Instance) -> Path:
    return inst.obs_config_dir / "plugin_config" / "obs-websocket" / "config.json"


def _ws_ini_paths(inst: Instance) -> list[Path]:
    # OBS 28-30 kept obs-websocket settings in global.ini; 31+ uses user.ini.
    return [inst.obs_config_dir / "global.ini", inst.obs_config_dir / "user.ini"]


def get_ws_port(inst: Instance) -> Optional[int]:
    data = read_json(_ws_json_path(inst))
    if isinstance(data, dict) and "server_port" in data:
        try:
            return int(data["server_port"])
        except (TypeError, ValueError):
            pass
    for ini in _ws_ini_paths(inst):
        cp = _read_ini(ini)
        if cp is not None and cp.has_option("OBSWebSocket", "ServerPort"):
            try:
                return int(cp.get("OBSWebSocket", "ServerPort"))
            except ValueError:
                pass
    return None


def bump_ws_port(inst: Instance, only_if_taken: bool = False) -> Optional[tuple[int, int]]:
    """Give `inst` an obs-websocket port no other instance uses.

    Only touches settings that already exist: a fresh instance with no websocket
    config yet will be assigned the default by OBS on first launch.
    """
    current = get_ws_port(inst)
    if current is None:
        return None
    used = {p for other in list_all() if other.id != inst.id for p in [get_ws_port(other)] if p}
    if only_if_taken and current not in used:
        return None
    new = current + 1
    while new in used:
        new += 1
    if new > 65535:
        raise LauncherError("No free WebSocket port found.")
    ws = _ws_json_path(inst)
    data = read_json(ws)
    if isinstance(data, dict):
        data["server_port"] = new
        write_json_atomic(ws, data)
    for ini in _ws_ini_paths(inst):
        _replace_ini_value(ini, "OBSWebSocket", "ServerPort", str(new))
    return current, new


def _read_ini(path: Path) -> Optional[configparser.RawConfigParser]:
    if not path.exists():
        return None
    cp = configparser.RawConfigParser(strict=False, interpolation=None)
    cp.optionxform = str  # OBS keys are case-sensitive
    try:
        # OBS writes a UTF-8 BOM on some versions
        cp.read(path, encoding="utf-8-sig")
    except configparser.Error:
        return None
    return cp


def _replace_ini_value(path: Path, section: str, key: str, value: str) -> None:
    """Edit a single key in place, preserving the file's formatting (OBS is picky about ini layout)."""
    if not path.exists():
        return
    lines = path.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    in_section, changed = False, False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_section = stripped[1:-1] == section
            continue
        if in_section and stripped.split("=", 1)[0].strip() == key and "=" in stripped:
            nl = "\n" if line.endswith("\n") else ""
            lines[i] = f"{key}={value}{nl}"
            changed = True
    if changed:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text("".join(lines), encoding="utf-8")
        os.replace(tmp, path)


def _rewrite_ini_lines(path: Path, fn) -> bool:
    """fn(section, line) -> replacement line (str) or None to drop it. Preserves everything else."""
    if not path.exists():
        return False
    text = path.read_text(encoding="utf-8-sig")
    out, section, changed = [], None, False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1]
        new = fn(section, line)
        if new != line:
            changed = True
        if new is not None:
            out.append(new)
    if changed:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text("".join(out), encoding="utf-8")
        os.replace(tmp, path)
    return changed


def strip_ini_section(path: Path, section: str) -> bool:
    """Remove a whole [section] (header + body)."""
    return _rewrite_ini_lines(path, lambda sec, line: None if sec == section else line)


def strip_ini_keys(path: Path, section: str, keys) -> bool:
    keys = set(keys)

    def fn(sec, line):
        if sec == section and "=" in line and not line.lstrip().startswith(("[", ";", "#")):
            if line.split("=", 1)[0].strip() in keys:
                return None
        return line
    return _rewrite_ini_lines(path, fn)


def fix_locations(inst: Instance) -> bool:
    """OBS 31+ stores absolute paths in global.ini [Locations]. A copied config (clone, an
    instance folder moved or restored by hand) would keep reading and writing the *source's*
    scenes and profiles. Point every location that isn't inside this instance back at it."""
    own = inst.config_dir.resolve()
    instances_root = paths.instances_dir().resolve()

    def fn(sec, line):
        if sec != "Locations" or "=" not in line:
            return line
        key, value = line.split("=", 1)
        value = value.strip()
        try:
            p = Path(value).resolve()
        except (OSError, RuntimeError):
            return line
        if not value or p == own or own in p.parents:
            return line
        # Only repoint paths that belong to another instance or no longer exist; a location the
        # user deliberately set elsewhere is left alone.
        if not (instances_root in p.parents or not p.exists()):
            return line
        if instances_root not in p.parents:
            # Imported from another machine/install: remember where it lived, so the path check
            # can map assets that sat next to the original (e.g. portable) OBS folder.
            foreign[key.strip()] = value
        nl = "\n" if line.endswith("\n") else ""
        return f"{key.strip()}={own}{nl}"
    foreign: dict[str, str] = {}
    changed = _rewrite_ini_lines(inst.obs_config_dir / "global.ini", fn)
    if foreign:
        saved = read_json(imported_locations_file(inst)) or {}
        write_json_atomic(imported_locations_file(inst), {**foreign, **saved})  # keep the first-seen originals
    return changed


def imported_locations_file(inst: Instance) -> Path:
    return inst.dir / "imported-locations.json"
