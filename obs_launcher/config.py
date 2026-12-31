"""Global launcher settings (config.json)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

from . import paths
from .util import read_json, write_json_atomic


def _default_tier3_images() -> list:
    # [minimum OBS major version, base image]. Highest matching entry wins.
    # OBS 31+ needs FFmpeg >= 6.1 (not in 22.04); OBS 33+ needs FFmpeg >= 8.0.
    return [[0, "ubuntu:22.04"], [31, "ubuntu:24.04"], [33, "ubuntu:26.04"]]


@dataclass
class Config:
    schema_version: int = 1
    # Remote manifest URL. None = use the cached copy / the manifest bundled with the launcher.
    manifest_url: Optional[str] = None
    # "auto" | "podman" | "docker"
    container_runtime: str = "auto"
    system_obs_path: str = "/usr/bin/obs"
    # Which vendor "dgpu" mode targets: "auto" | "nvidia" | "amd"
    dgpu_vendor: str = "auto"
    tier2_enabled: bool = True
    tier3_enabled: bool = True
    tier3_base_images: list = field(default_factory=_default_tier3_images)
    # Parallel compile jobs for Tier 3 (0 = all cores)
    build_jobs: int = 0

    @classmethod
    def load(cls) -> "Config":
        raw = read_json(paths.config_file(), default=None)
        cfg = cls()
        if isinstance(raw, dict):
            for key, value in raw.items():
                if hasattr(cfg, key):
                    setattr(cfg, key, value)
        else:
            cfg.save()  # materialise defaults so users can find & edit them
        return cfg

    def save(self) -> None:
        write_json_atomic(paths.config_file(), asdict(self))

    def tier3_image_for(self, major: Optional[int]) -> str:
        entries = sorted(self.tier3_base_images, key=lambda e: e[0])
        if major is None:
            return entries[-1][1]
        chosen = entries[0][1]
        for minimum, image in entries:
            if major >= minimum:
                chosen = image
        return chosen
