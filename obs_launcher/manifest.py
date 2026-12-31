"""Tier 1 manifest (versions.json): remote URL -> local cache -> bundled fallback."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from importlib import resources
from typing import Optional

from . import paths
from .config import Config
from .download import fetch_bytes
from .util import LauncherError, read_json, write_json_atomic

SCHEMA_VERSION = 1


@dataclass
class Artifact:
    url: str
    provider: str = ""
    sha256: str = ""
    size: Optional[int] = None


@dataclass
class ManifestEntry:
    version: str
    release_date: str = ""
    # variant -> ordered list of candidate artifacts (primary first, then mirrors)
    artifacts: dict = field(default_factory=dict)

    def candidates(self, variant: str) -> list[Artifact]:
        return self.artifacts.get(variant, [])


def _parse(raw: dict) -> list[ManifestEntry]:
    if not isinstance(raw, dict) or raw.get("schema_version") != SCHEMA_VERSION:
        raise LauncherError("Unsupported manifest schema.")
    out = []
    for v in raw.get("versions", []):
        arts = {}
        for variant, spec in (v.get("artifacts") or {}).items():
            if not isinstance(spec, dict) or not spec.get("url"):
                continue
            cands = [Artifact(spec["url"], spec.get("provider", ""), spec.get("sha256", ""), spec.get("size"))]
            for m in spec.get("mirrors", []) or []:
                if isinstance(m, dict) and m.get("url"):
                    cands.append(Artifact(m["url"], m.get("provider", ""), m.get("sha256", ""), m.get("size")))
            arts[variant] = cands
        out.append(ManifestEntry(version=str(v["version"]), release_date=v.get("release_date", ""), artifacts=arts))
    return out


def bundled_raw() -> dict:
    with resources.files("obs_launcher").joinpath("data/versions.json").open("r", encoding="utf-8") as fh:
        return json.load(fh)


def refresh(cfg: Config) -> str:
    """Fetch the remote manifest into the cache. Returns a human-readable status."""
    if not cfg.manifest_url:
        write_json_atomic(paths.manifest_cache(), bundled_raw())
        return "No manifest_url configured; using the manifest bundled with the launcher."
    try:
        raw = json.loads(fetch_bytes(cfg.manifest_url))
        _parse(raw)  # validate before caching
    except Exception as exc:
        raise LauncherError(f"Could not refresh manifest from {cfg.manifest_url}: {exc}") from exc
    write_json_atomic(paths.manifest_cache(), raw)
    return f"Manifest refreshed from {cfg.manifest_url}"


def load(cfg: Optional[Config] = None) -> list[ManifestEntry]:
    raw = read_json(paths.manifest_cache())
    bundled = bundled_raw()
    if isinstance(raw, dict):
        try:
            entries = _parse(raw)
            # Bundled entries fill gaps in a stale cache (e.g. after a launcher upgrade).
            known = {e.version for e in entries}
            entries += [e for e in _parse(bundled) if e.version not in known]
            return _sorted(entries)
        except (LauncherError, KeyError, TypeError):
            pass
    return _sorted(_parse(bundled))


def _version_tuple(v: str):
    parts = []
    for p in v.replace("-", ".").split("."):
        parts.append((0, int(p)) if p.isdigit() else (-1, p))
    return parts


def _sorted(entries: list[ManifestEntry]) -> list[ManifestEntry]:
    return sorted(entries, key=lambda e: _version_tuple(e.version), reverse=True)


def find(version: str, cfg: Optional[Config] = None) -> Optional[ManifestEntry]:
    for e in load(cfg):
        if e.version == version:
            return e
    return None
