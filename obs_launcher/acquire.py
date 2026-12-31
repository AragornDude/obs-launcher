"""Three-tier version acquisition waterfall.

    Tier 1  pre-built AppImage from the manifest  -> download, verify, --appimage-extract
    Tier 2  ppa:obsproject/obs-studio repack       -> ephemeral container (browser variant only)
    Tier 3  source build of any GitHub ref         -> ephemeral container

Every tier ends in the same normalized versions/<version>-<variant>/squashfs-root/AppRun.
"""

from __future__ import annotations

import shutil
from typing import Iterable, Optional

from . import manifest, paths, source_spec
from .config import Config
from .download import download
from .jobs import Job
from .util import LauncherError
from .versions import (
    InstalledVersion,
    VersionMeta,
    commit_appdir,
    extract_appimage,
    get_installed,
    list_installed,
    validate_runtime,
    variant_for,
    version_key,
)

ALL_TIERS = (1, 2, 3)


def resolve_spec(text: str) -> source_spec.SourceSpec:
    """Parse user input; also accept labels of installed runtimes (e.g. "pr12345"),
    recovering their source from meta.json so the other variant can be built too."""
    try:
        return source_spec.parse(text)
    except LauncherError:
        for iv in list_installed():
            if iv.meta.version == text and iv.meta.source_url:
                try:
                    spec = source_spec.parse(iv.meta.source_url)
                except LauncherError:
                    continue
                spec.label = text
                return spec
        raise


def label_for(text: str) -> str:
    """Version label an instance should store for this input."""
    text = text.strip()
    if any(iv.meta.version == text for iv in list_installed()):
        return text
    return resolve_spec(text).label


def install_tier1(cfg: Config, job: Job, version: str, browser: bool) -> InstalledVersion:
    variant = variant_for(browser)
    entry = manifest.find(version, cfg)
    if entry is None:
        raise LauncherError(f"OBS {version} is not in the Tier 1 manifest.")
    candidates = entry.candidates(variant)
    if not candidates:
        raise LauncherError(f"The manifest has no {variant} AppImage for {version}.")

    errors = []
    for art in candidates:
        job.check_cancel()
        job.log(f"[Tier 1] {version} {variant} from {art.provider or art.url}")
        staging = paths.downloads_dir() / f"tier1-{version_key(version, browser)}"
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True)
        try:
            appimage = staging / "obs.AppImage"
            digest = download(art.url, appimage, art.sha256 or None, log=job.log, cancel=job.cancel_event)
            appdir = extract_appimage(appimage, staging, job.log, job.cancel_event)
            appimage.unlink()  # the raw archive is not kept; squashfs-root is the runtime
            problems = validate_runtime(appdir, browser)
            if problems:
                raise LauncherError("unusable runtime: " + "; ".join(problems))
            meta = VersionMeta(
                version=version,
                variant=variant,
                source_tier="tier1",
                provider=art.provider,
                source_url=art.url,
                sha256=digest,
                capabilities={"browser": browser},
            )
            iv = commit_appdir(appdir, meta)
            job.log(f"Installed runtime {iv.key} -> {iv.path}")
            return iv
        except LauncherError as exc:
            if job.cancelled:
                raise
            errors.append(f"{art.provider or art.url}: {exc}")
            job.log(f"[Tier 1] candidate failed: {exc}")
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    raise LauncherError("All Tier 1 candidates failed:\n  " + "\n  ".join(errors))


def ensure_runtime(
    cfg: Config,
    job: Job,
    spec_text: str,
    browser: bool,
    tiers: Iterable[int] = ALL_TIERS,
    force: bool = False,
) -> InstalledVersion:
    """Resolve `spec_text` (version, tag, URL, sha ...) to an installed runtime, installing if needed."""
    from .builders import tiers as builders  # lazy: avoids importing container code for Tier 1

    tiers = tuple(tiers)
    spec_text = spec_text.strip()
    if not force:
        existing = get_installed(spec_text, browser)
        if existing:
            job.log(f"{existing.key} is already installed.")
            return existing
    spec = resolve_spec(spec_text)
    label = spec.label

    if not force:
        existing = get_installed(label, browser)
        if existing:
            job.log(f"{existing.key} is already installed.")
            return existing

    errors: list[str] = []

    def attempt(tier: int, fn) -> Optional[InstalledVersion]:
        job.check_cancel()
        try:
            return fn()
        except LauncherError as exc:
            if job.cancelled:
                raise
            errors.append(f"Tier {tier}: {exc}")
            job.log(f"[Tier {tier}] unavailable: {exc}")
            return None

    if spec.official_release:
        if 1 in tiers:
            iv = attempt(1, lambda: install_tier1(cfg, job, label, browser))
            if iv:
                return iv
        if 2 in tiers and cfg.tier2_enabled:
            if browser:
                iv = attempt(2, lambda: builders.build_tier2(cfg, job, label))
                if iv:
                    return iv
            else:
                job.log("[Tier 2] skipped: PPA builds always include the browser.")
    if 3 in tiers and cfg.tier3_enabled:
        iv = attempt(3, lambda: builders.build_tier3(cfg, job, spec, browser))
        if iv:
            return iv
    elif not spec.official_release:
        errors.append("Non-release sources can only be built with Tier 3, which is disabled.")

    raise LauncherError(
        f"Could not acquire {version_key(label, browser)}:\n  " + "\n  ".join(errors or ["no tiers enabled"])
    )


def switch_runtime(
    cfg: Config,
    job: Job,
    instance_id: str,
    spec_text: Optional[str] = None,
    browser: Optional[bool] = None,
    tiers: Iterable[int] = ALL_TIERS,
):
    """On-the-fly version / browser toggle: install the target variant if missing, then swap the pointer.

    User data in instances/<id>/ is never touched.
    """
    from . import instances

    inst = instances.load(instance_id)
    target_spec = spec_text or inst.obs_version
    target_browser = inst.browser_support if browser is None else browser
    if not target_spec:
        raise LauncherError("No OBS version specified.")
    iv = ensure_runtime(cfg, job, target_spec, target_browser, tiers)
    inst = instances.load(instance_id)  # reload: may have been edited while we were building
    inst.obs_version = iv.meta.version
    inst.browser_support = iv.browser
    inst.use_system_obs = False
    instances.update(inst)
    job.log(f"Instance {inst.id} now uses {iv.key}")
    return inst
