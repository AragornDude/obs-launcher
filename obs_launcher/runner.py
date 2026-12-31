"""Process spawning with XDG isolation, GPU env injection and per-launch logs."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import gpu, instances, versions
from .config import Config
from .instances import Instance
from .util import LauncherError, now_iso, timestamp_for_filename

MAX_LOGS = 50

# Variables from the launcher's own process that must not leak into OBS.
_STRIP_ENV = (
    "VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH",
    "APPIMAGE", "APPDIR", "ARGV0", "OWD",
)


@dataclass
class LaunchPlan:
    executable: Path
    argv: list[str]
    env: dict[str, str]
    injected: dict[str, str]  # only what the launcher set (for display / logs)


def resolve_executable(inst: Instance, cfg: Config) -> Path:
    if inst.use_system_obs:
        exe = Path(cfg.system_obs_path)
        if not exe.exists():
            found = shutil.which("obs")
            if not found:
                raise LauncherError(
                    f"System OBS not found at {cfg.system_obs_path} or on PATH. "
                    "Install OBS or pick a launcher-managed version."
                )
            exe = Path(found)
        return exe
    if not inst.obs_version:
        raise LauncherError(f"Instance {inst.id} has no OBS version selected.")
    iv = versions.get_installed(inst.obs_version, inst.browser_support)
    if iv is None:
        raise LauncherError(
            f"Runtime {versions.version_key(inst.obs_version, inst.browser_support)} is not installed. "
            f"Install it with: obs-launcher version install {inst.obs_version}"
            + ("" if inst.browser_support else " --no-browser")
        )
    return iv.apprun


def _share_junest_driver_cache(inst: Instance, exe: Path) -> None:
    """ivan-hc "archimage" runtimes (JuNest) copy the host NVIDIA driver libraries into
    $XDG_CACHE_HOME/junest_shared on every new cache dir. With per-instance caches that would be
    one multi-hundred-MB copy per instance, so point them all at one shared directory instead.
    CEF locks and everything else in the cache stay per-instance."""
    if not (exe.parent / ".junest").exists():
        return
    from . import paths

    shared = paths.data_root() / "shared-cache" / "junest_shared"
    shared.mkdir(parents=True, exist_ok=True)
    link = inst.cache_dir / "junest_shared"
    if link.is_symlink():
        if link.resolve() == shared.resolve():
            return
        link.unlink()
    elif link.exists():
        shutil.rmtree(link, ignore_errors=True)
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(shared, target_is_directory=True)


def build_plan(inst: Instance, cfg: Config, extra_args: Optional[list[str]] = None) -> LaunchPlan:
    exe = resolve_executable(inst, cfg)
    injected = {
        "XDG_CONFIG_HOME": str(inst.config_dir),
        "XDG_DATA_HOME": str(inst.data_dir),
        "XDG_CACHE_HOME": str(inst.cache_dir),
    }
    injected.update(gpu.env_for_mode(inst.gpu_mode, cfg.dgpu_vendor))
    if not inst.use_system_obs:
        injected["APPDIR"] = str(exe.parent)
    injected.update(inst.custom_env)

    env = {k: v for k, v in os.environ.items() if k not in _STRIP_ENV}
    env.update(injected)

    args = list(inst.launch_args)
    if "--multi" not in args:
        args.insert(0, "--multi")
    args += list(extra_args or [])
    return LaunchPlan(executable=exe, argv=[str(exe), *args], env=env, injected=injected)


# --------------------------------------------------------------------------- pid tracking

def _proc_start_time(pid: int) -> Optional[str]:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # comm may contain spaces/parens; fields after the last ')' are well-formed.
    rest = stat.rsplit(")", 1)[1].split()
    return rest[19] if len(rest) > 19 else None  # field 22 = starttime


def _write_pid(inst: Instance, pid: int) -> None:
    start = _proc_start_time(pid) or ""
    inst.pid_file.write_text(f"{pid} {start}\n")


def running_pid(inst: Instance) -> Optional[int]:
    try:
        parts = inst.pid_file.read_text().split()
    except OSError:
        return None
    if not parts:
        return None
    pid = int(parts[0])
    start = parts[1] if len(parts) > 1 else None
    current = _proc_start_time(pid)
    if current is None or (start and current != start):
        inst.pid_file.unlink(missing_ok=True)
        return None
    # Zombie (exited child of this launcher not yet reaped)?
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        if state == "Z":
            return None
    except OSError:
        return None
    return pid


def is_running(inst: Instance) -> bool:
    return running_pid(inst) is not None


# --------------------------------------------------------------------------- launch / stop

def _rotate_logs(logs_dir: Path) -> None:
    logs = sorted(logs_dir.glob("*.log"))
    for old in logs[:-MAX_LOGS]:
        old.unlink(missing_ok=True)


def launch(inst: Instance, cfg: Config, extra_args: Optional[list[str]] = None) -> tuple[subprocess.Popen, Path]:
    """Start OBS detached from the launcher. Returns (process, log_path)."""
    if is_running(inst):
        raise LauncherError(f"Instance {inst.id} is already running (pid {running_pid(inst)}).")
    inst.ensure_dirs()
    from .instances import fix_locations
    relocated = fix_locations(inst)
    plan = build_plan(inst, cfg, extra_args)
    if not inst.use_system_obs:
        _share_junest_driver_cache(inst, plan.executable)
    log_path = inst.logs_dir / f"{timestamp_for_filename()}.log"
    with open(log_path, "w", encoding="utf-8") as fh:
        fh.write(f"# obs-launcher session {now_iso()}\n")
        fh.write(f"# instance: {inst.id} ({inst.name})\n")
        fh.write(f"# command: {' '.join(plan.argv)}\n")
        if relocated:
            fh.write("# note: global.ini [Locations] pointed outside this instance; repointed to its own config\n")
        for k, v in plan.injected.items():
            fh.write(f"# env: {k}={v}\n")
        fh.write("#\n")
        fh.flush()
        try:
            proc = subprocess.Popen(
                plan.argv,
                env=plan.env,
                cwd=str(plan.executable.parent),  # OBS resolves some data paths relative to cwd
                stdin=subprocess.DEVNULL,
                stdout=fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # survives the launcher closing
            )
        except OSError as exc:
            raise LauncherError(f"Failed to start {plan.executable}: {exc}") from exc
    _write_pid(inst, proc.pid)
    inst.last_launched_at = now_iso()
    instances.update(inst)
    _rotate_logs(inst.logs_dir)
    return proc, log_path


def stop(inst: Instance, force: bool = False, timeout: float = 10.0) -> bool:
    pid = running_pid(inst)
    if pid is None:
        return False
    sig = signal.SIGKILL if force else signal.SIGTERM
    try:
        os.killpg(pid, sig)  # AppRun wrappers spawn children; signal the whole session
    except ProcessLookupError:
        pass
    except PermissionError:
        os.kill(pid, sig)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _proc_start_time(pid) is None:
            break
        try:
            os.waitpid(pid, os.WNOHANG)  # reap if it is our child
        except ChildProcessError:
            pass
        if running_pid(inst) is None:
            break
        time.sleep(0.2)
    else:
        return False
    inst.pid_file.unlink(missing_ok=True)
    return True


def latest_log(inst: Instance) -> Optional[Path]:
    logs = sorted(inst.logs_dir.glob("*.log"))
    return logs[-1] if logs else None


def obs_log_dir(inst: Instance) -> Path:
    """OBS's own log directory (Help -> Log Files) inside the isolated config."""
    return inst.obs_config_dir / "logs"
