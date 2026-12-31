# Design notes

These are technical decisions that aren't obvious from the code. Most are things that looked
right on paper and failed on real hardware. Read them before changing GPU handling, the
builders or the bundler.

## Isolation

Every acquisition tier produces the same `versions/<label>-<variant>/squashfs-root/AppRun`, so
the rest of the launcher doesn't care where a runtime came from. Instances never write into a
runtime. Each instance runs OBS with its own `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and
`XDG_CACHE_HOME`, plus `--multi`. That lets instances run side by side, and switching an
instance's OBS version keeps its scenes, profiles and plugins.

OBS 31+ writes absolute paths into `global.ini` under `[Locations]`. A copied config would keep
using the source's scenes and profiles. So clones, and every launch, repoint locations that
belong to another instance or no longer exist. A foreign original is saved to
`imported-locations.json` first, so the path check can still map assets that sat next to the
original (possibly portable) OBS folder.

## GPU environment

* **No `DRI_PRIME=0`.** Mesa ≥ 24 rejects it ("Invalid value (0) for DRI_PRIME") and then fails to
  create an EGL display, which breaks CPU and iGPU modes. CPU mode leaves `DRI_PRIME` unset,
  and iGPU mode uses the PCI tag (`pci-0000_00_02_0`), which Mesa accepts.
* **No `GALLIUM_DRIVER=llvmpipe`.** Some runtimes ship only softpipe, and forcing llvmpipe makes
  EGL fail. `LIBGL_ALWAYS_SOFTWARE=1` picks the best software rasterizer available.
* **No pinned NVIDIA EGL vendor file for dGPU.** glvnd already tries NVIDIA first. Pinning it
  removes the Mesa fallback and breaks container-based runtimes, whose filesystem differs. dGPU
  mode uses the same variables as `prime-run`.
* **iGPU mode sets `LIBVA_DRIVER_NAME`.** Hybrid-NVIDIA desktops often export
  `LIBVA_DRIVER_NAME=nvidia` for the whole session. libva would then load the NVIDIA driver
  against the iGPU's render node, and VA-API fails. iGPU mode names the iGPU's driver
  (`iHD`/`i965`/`radeonsi`). `auto` deliberately leaves the session's environment alone.

## Builds and runtimes

* **OBS 33+ "lite" (no-browser) AppImages can't run.** OBS 33 compiles in a fixed list of
  "core" modules that includes `obs-browser` whenever the build enabled it. Repacks that strip
  `libcef` afterwards fail with "Failed to load core OBS modules". The manifest generator skips
  them. Tier 1 validates every extracted runtime and falls through to a Tier 3
  `ENABLE_BROWSER=OFF` build.
* **OBS 33 moved `obs-browser.so`** from `lib/obs-plugins/` to `lib/obs-modules/core/`. The
  Tier 2 and Tier 3 browser checks look in both.
* **CEF version lookup.** In OBS 33 the CEF version is in `CMakePresets.json`
  (`configurePresets[dependencies]`). Tier 3 reads `CMakePresets.json` first, then
  `buildspec.json` (30–32), then the CI workflow variables (≤ 29).
* **Base images by OBS major version.** OBS 31 needs FFmpeg ≥ 6.1 and OBS 33 needs FFmpeg ≥ 8.0.
  Tier 3 uses Ubuntu 22.04 for ≤ 30, 24.04 for 31–32 and 26.04 for 33+. Tier 2 uses the oldest
  Ubuntu series the PPA publishes the version for, which gives the widest host compatibility.
* **Own bundler instead of linuxdeploy.** `bundle_appdir.py` copies dependencies with `ldd`,
  never copies the host-owned stack (glibc, libstdc++, GL/EGL/Vulkan/VA-API/DRM, X11/Wayland,
  PipeWire/Pulse/JACK/ALSA, D-Bus, fonts), and sets `$ORIGIN`-relative RUNPATHs. Every ELF gets
  *every* library directory in the AppDir, because OBS `dlopen()`s siblings by bare name
  (libobs → `libobs-opengl.so.30`), and `dlopen` searches the caller's RUNPATH. There's no FUSE
  and no AppImage-in-container quirks.
* **Tier 3 installs under `/opt/obs-launcher` inside the AppDir.** OBS has compiled-in absolute
  fallback paths for plugins. A prefix that never exists on hosts stops a system-wide OBS's
  plugins from being loaded by mistake.
* **Shared JuNest driver cache.** ivan-hc runtimes copy the host NVIDIA libraries (~1.5 GB) into
  `$XDG_CACHE_HOME/junest_shared`. Each instance's copy is a symlink to one shared directory.

## Plugins

Packages are never installed on the host, and nothing in them is executed by the launcher. A
`.deb` is read as an `ar` archive in Python. OBS modules are recognised by content: an x86-64
ELF exporting `obs_module_load`. Dependencies are checked by reading `DT_NEEDED` directly, not
with `ldd`. OBS 30+ ships `libobs.so.0` as an alias of `libobs.so.30`, so plugins built for
older OBS usually still resolve.
