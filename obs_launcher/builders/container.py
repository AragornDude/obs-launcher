"""Ephemeral build containers (podman or docker) with streamed logs and cancellation."""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
from importlib import resources
from pathlib import Path

from ..config import Config
from ..jobs import Job
from ..util import LauncherError


def detect_runtime(cfg: Config) -> str:
    pref = cfg.container_runtime
    candidates = [pref] if pref in ("podman", "docker") else ["podman", "docker"]
    for name in candidates:
        path = shutil.which(name)
        if path:
            return path
    raise LauncherError(
        "No container runtime found. Install podman (recommended) or docker to use Tier 2/3 builds."
        if pref == "auto" else f"Configured container runtime {pref!r} is not installed."
    )


def scripts_dir() -> Path:
    return Path(str(resources.files("obs_launcher").joinpath("builders/scripts")))


def _is_podman(runtime: str) -> bool:
    return Path(runtime).name.startswith("podman")


def run_build(
    cfg: Config,
    job: Job,
    image: str,
    script: str,
    out_dir: Path,
    env: dict[str, str],
) -> None:
    """Run `bash /scripts/<script>` in a throw-away container; /out is bind-mounted to out_dir.

    The container is started with --rm so no build dependencies survive on the host.
    """
    runtime = detect_runtime(cfg)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"obs-launcher-build-{secrets.token_hex(4)}"
    full_env = dict(env)
    if not _is_podman(runtime):
        # Rootful docker writes files as root; the script chowns /out back to us at the end.
        full_env["HOST_UID"] = str(os.getuid())
        full_env["HOST_GID"] = str(os.getgid())

    cmd = [runtime, "run", "--rm", "--name", name, "--pull=missing"]
    if _is_podman(runtime):
        cmd += ["--security-opt", "label=disable"]  # SELinux hosts: allow the bind mounts
    cmd += ["-v", f"{scripts_dir()}:/scripts:ro", "-v", f"{out_dir}:/out"]
    for k, v in full_env.items():
        cmd += ["-e", f"{k}={v}"]
    cmd += [image, "bash", f"/scripts/{script}"]

    job.log(f"$ {Path(runtime).name} run --rm --name {name} ... {image} bash /scripts/{script}")

    def kill():
        subprocess.run([runtime, "kill", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    job.check_cancel()
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
        errors="replace",
        bufsize=1,
    )
    job.add_cancel_hook(kill)
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            job.log(line.rstrip("\n"))
        rc = proc.wait()
    finally:
        job.remove_cancel_hook(kill)
        if proc.poll() is None:
            kill()
            proc.wait()
    if job.cancelled:
        raise LauncherError("Cancelled.")
    if rc != 0:
        raise LauncherError(f"Container build failed (exit {rc}). See the build log above.")
