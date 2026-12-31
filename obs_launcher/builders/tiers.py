"""Tier 2 (PPA repack) and Tier 3 (source build) orchestration."""

from __future__ import annotations

import json
import os
import shutil
import urllib.parse
from pathlib import Path
from typing import Optional

from .. import paths
from ..config import Config
from ..download import fetch_bytes
from ..jobs import Job
from ..source_spec import SourceSpec
from ..util import LauncherError, read_json
from ..versions import InstalledVersion, VersionMeta, commit_appdir, variant_for
from .container import run_build

LAUNCHPAD_API = (
    "https://api.launchpad.net/1.0/~obsproject/+archive/ubuntu/obs-studio"
    "?ws.op=getPublishedSources&status=Published&exact_match=true&source_name=obs-studio"
)


def _staging(prefix: str) -> Path:
    d = paths.downloads_dir() / prefix
    _rm(d)
    d.mkdir(parents=True)
    return d


def _rm(d: Path) -> None:
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)


def _finish(job: Job, out: Path, meta: VersionMeta) -> InstalledVersion:
    appdir = out / "AppDir"
    if not (appdir / "AppRun").exists():
        raise LauncherError("Build finished but produced no AppDir/AppRun.")
    info = read_json(out / "build-info.json", default={}) or {}
    meta.capabilities = {"browser": meta.variant == "browser", **info.get("capabilities", {})}
    if info.get("notes"):
        meta.notes = info["notes"]
    iv = commit_appdir(appdir, meta)
    job.log(f"Installed runtime {iv.key} -> {iv.path}")
    return iv


# --------------------------------------------------------------------------- Tier 2

def ppa_series_for(version: str) -> Optional[tuple[str, str]]:
    """Return (series codename, full package version) of the OLDEST Ubuntu series whose PPA build
    is `version` - the oldest glibc gives the most portable runtime."""
    raw = json.loads(fetch_bytes(LAUNCHPAD_API))
    best = None
    for entry in raw.get("entries", []):
        pkg_ver = entry.get("source_package_version", "")
        upstream = pkg_ver.split("-0obsproject", 1)[0]
        if upstream != version:
            continue
        link = entry.get("distro_series_link", "").rstrip("/")
        series = link.rsplit("/", 1)[-1]
        try:
            ubuntu_ver = tuple(int(p) for p in json.loads(fetch_bytes(link)).get("version", "99").split("."))
        except Exception:
            ubuntu_ver = (99,)
        if best is None or ubuntu_ver < best[2]:
            best = (series, pkg_ver, ubuntu_ver)
    return (best[0], best[1]) if best else None


def build_tier2(cfg: Config, job: Job, version: str) -> InstalledVersion:
    job.log(f"[Tier 2] Looking up ppa:obsproject/obs-studio for OBS {version} ...")
    try:
        found = ppa_series_for(version)
    except Exception as exc:
        raise LauncherError(f"Launchpad lookup failed: {exc}") from exc
    if not found:
        raise LauncherError(f"The OBS PPA does not currently publish {version} for any Ubuntu series.")
    series, pkg_ver = found
    image = f"ubuntu:{series}"
    job.log(f"[Tier 2] PPA has {pkg_ver}; repackaging in {image}")
    out = _staging(f"tier2-{version}")
    try:
        run_build(cfg, job, image, "repack-ppa.sh", out, {"OBS_PKG_VERSION": pkg_ver})
        meta = VersionMeta(
            version=version,
            variant="browser",
            source_tier="tier2",
            provider=f"ppa:obsproject/obs-studio ({series})",
            source_url=f"ppa:obsproject/obs-studio={pkg_ver}",
        )
        return _finish(job, out, meta)
    finally:
        _rm(out)


# --------------------------------------------------------------------------- Tier 3

def build_tier3(cfg: Config, job: Job, spec: SourceSpec, browser: bool) -> InstalledVersion:
    image = cfg.tier3_image_for(spec.major)
    job.log(
        f"[Tier 3] Building {spec.repo_url} {spec.kind} {spec.ref} "
        f"({'with' if browser else 'without'} browser) in {image}"
    )
    job.log("[Tier 3] This typically takes 5-20 minutes.")
    out = _staging(f"tier3-{spec.label}-{variant_for(browser)}")
    try:
        env = {
            "OBS_REPO": spec.repo_url,
            "OBS_FETCH_REF": spec.fetch_ref,
            "OBS_VERSION_LABEL": spec.label,
            "OBS_OFFICIAL_RELEASE": "1" if spec.official_release else "0",
            "BROWSER": "1" if browser else "0",
            "JOBS": str(cfg.build_jobs or os.cpu_count() or 4),
        }
        run_build(cfg, job, image, "build-source.sh", out, env)
        meta = VersionMeta(
            version=spec.label,
            variant=variant_for(browser),
            source_tier="tier3",
            provider=f"source build ({image})",
            source_url=_source_url(spec),
        )
        return _finish(job, out, meta)
    finally:
        _rm(out)


def _source_url(spec: SourceSpec) -> str:
    base = spec.repo_url.removesuffix(".git")
    return {
        "tag": f"{base}/releases/tag/{urllib.parse.quote(spec.ref)}",
        "commit": f"{base}/commit/{spec.ref}",
        "pr": f"{base}/pull/{spec.ref}",
    }.get(spec.kind, f"{base}/tree/{spec.ref}")
