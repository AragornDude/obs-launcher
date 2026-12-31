"""GPU / CPU isolation matrix.

Modes inject environment variables only; nothing is patched in the OBS binaries.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

VENDORS = {"0x10de": "nvidia", "0x1002": "amd", "0x8086": "intel"}
_GLVND_EGL_DIRS = (Path("/usr/share/glvnd/egl_vendor.d"), Path("/etc/glvnd/egl_vendor.d"))

MODE_LABELS = {
    "auto": "Auto (host default)",
    "cpu": "CPU only (software)",
    "igpu": "Integrated GPU",
    "dgpu": "Discrete GPU",
}


@dataclass
class Gpu:
    card: str
    vendor: str
    boot_vga: bool  # True for the GPU driving the boot display (usually the iGPU on laptops)
    pci_slot: str = ""  # e.g. 0000:00:02.0

    @property
    def mesa_tag(self) -> str:
        """Value Mesa accepts for DRI_PRIME to pick exactly this device (Mesa rejects DRI_PRIME=0)."""
        return "pci-" + self.pci_slot.replace(":", "_").replace(".", "_")


def detect_gpus() -> list[Gpu]:
    gpus = []
    for card in sorted(Path("/sys/class/drm").glob("card[0-9]*")):
        if "-" in card.name:  # connectors like card1-eDP-1
            continue
        try:
            vendor_id = (card / "device" / "vendor").read_text().strip()
        except OSError:
            continue
        try:
            boot_vga = (card / "device" / "boot_vga").read_text().strip() == "1"
        except OSError:
            boot_vga = False
        try:
            slot = (card / "device").resolve().name
        except OSError:
            slot = ""
        gpus.append(Gpu(card.name, VENDORS.get(vendor_id, vendor_id), boot_vga, slot))
    return gpus


def find_igpu(gpus: list[Gpu] | None = None) -> Gpu | None:
    """Best guess at the integrated GPU: Intel first, else the non-NVIDIA boot display device."""
    gpus = detect_gpus() if gpus is None else gpus
    for g in gpus:
        if g.vendor == "intel":
            return g
    non_nv = [g for g in gpus if g.vendor != "nvidia"]
    for g in non_nv:
        if g.boot_vga:
            return g
    return non_nv[0] if non_nv else None


def _egl_vendor_json(name: str) -> str | None:
    for d in _GLVND_EGL_DIRS:
        for f in sorted(d.glob(f"*_{name}.json")):
            return str(f)
    return None


def resolve_dgpu_vendor(preference: str = "auto") -> str:
    if preference in ("nvidia", "amd"):
        return preference
    gpus = detect_gpus()
    if any(g.vendor == "nvidia" for g in gpus) or Path("/proc/driver/nvidia").exists():
        return "nvidia"
    return "amd"


def _va_driver_dirs() -> list[Path]:
    custom = os.environ.get("LIBVA_DRIVERS_PATH", "")
    dirs = [Path(d) for d in custom.split(":") if d]
    return dirs + [Path(d) for d in ("/usr/lib/dri", "/usr/lib/x86_64-linux-gnu/dri", "/usr/lib64/dri")]


def va_driver_for(vendor: str) -> Optional[str]:
    """libva driver name for a GPU vendor: iHD (or legacy i965) for Intel, radeonsi for AMD."""
    if vendor == "amd":
        return "radeonsi"
    if vendor == "intel":
        for name in ("iHD", "i965"):
            if any((d / f"{name}_drv_video.so").exists() for d in _va_driver_dirs()):
                return name
        return "iHD"
    return None


def env_for_mode(mode: str, dgpu_vendor: str = "auto") -> dict[str, str]:
    """Environment variables for a GPU mode. Empty string values are meaningful (e.g. CUDA_VISIBLE_DEVICES="")."""
    if mode == "auto":
        return {}

    mesa_egl = _egl_vendor_json("mesa")

    if mode == "cpu":
        # NB: no DRI_PRIME here - Mesa >= 24 rejects DRI_PRIME=0 and then fails to create an EGL display.
        # No GALLIUM_DRIVER either: some runtimes ship only softpipe, and forcing llvmpipe
        # makes EGL fail outright. LIBGL_ALWAYS_SOFTWARE picks the best software rasterizer present.
        env = {
            "LIBGL_ALWAYS_SOFTWARE": "1",
            "__GLX_VENDOR_LIBRARY_NAME": "mesa",
            "__NV_PRIME_RENDER_OFFLOAD": "0",
            # Hide NVENC (CUDA) and VA-API/QSV so only software encoders (x264) remain.
            "CUDA_VISIBLE_DEVICES": "",
            "LIBVA_DRIVER_NAME": "dummy",
        }
        if mesa_egl:
            env["__EGL_VENDOR_LIBRARY_FILENAMES"] = mesa_egl
        return env

    if mode == "igpu":
        env = {
            "__NV_PRIME_RENDER_OFFLOAD": "0",
            "__GLX_VENDOR_LIBRARY_NAME": "mesa",
            # Keep NVENC off the table so encoding also stays on the iGPU (VA-API / QSV).
            "CUDA_VISIBLE_DEVICES": "",
        }
        igpu = find_igpu()
        if igpu and igpu.pci_slot:
            env["DRI_PRIME"] = igpu.mesa_tag
        # Hybrid-NVIDIA setups often export LIBVA_DRIVER_NAME=nvidia session-wide; libva would then
        # load nvidia_drv_video against the iGPU's render node and VA-API fails. Name the iGPU's driver.
        va = va_driver_for(igpu.vendor) if igpu else None
        if va:
            env["LIBVA_DRIVER_NAME"] = va
        if mesa_egl:
            env["__EGL_VENDOR_LIBRARY_FILENAMES"] = mesa_egl
        return env

    if mode == "dgpu":
        if resolve_dgpu_vendor(dgpu_vendor) == "nvidia":
            # Same variables as prime-run. glvnd already tries NVIDIA's EGL first and it accepts
            # the display when offload is requested; pinning __EGL_VENDOR_LIBRARY_FILENAMES to NVIDIA
            # only removes the Mesa fallback and turns a soft failure into "Failed to initialize video".
            return {
                "__NV_PRIME_RENDER_OFFLOAD": "1",
                "__GLX_VENDOR_LIBRARY_NAME": "nvidia",
                "__VK_LAYER_NV_optimus": "NVIDIA_only",
            }
        return {"DRI_PRIME": "1"}

    raise ValueError(f"unknown gpu mode {mode!r}")
