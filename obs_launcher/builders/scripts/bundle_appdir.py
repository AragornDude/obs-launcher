#!/usr/bin/env python3
"""Make an AppDir self-contained (runs INSIDE the build container).

    bundle_appdir.py <AppDir> <bundle-libdir>

* Walks every ELF file in the AppDir, resolves its shared-library dependencies
  with ldd, and copies anything not provided by the AppDir into <bundle-libdir>.
* Never bundles libraries that must come from the host:
    - glibc / the dynamic loader / libstdc++ / libgcc_s (host is always newer or equal,
      and host GPU drivers need the host's C++ runtime),
    - the graphics driver stack (libGL, libEGL, libGLX, libvulkan, libdrm, libva,
      libgbm, ...) so the runtime uses the host's NVIDIA / AMD / Intel drivers,
    - display & audio client libraries whose protocol must match the host daemons
      (X11/xcb, wayland, pipewire, pulse, jack, alsa, dbus) and the font stack.
* Rewrites RUNPATH of every ELF to $ORIGIN-relative paths so no LD_LIBRARY_PATH is needed.
"""

from __future__ import annotations

import fnmatch
import os
import shutil
import subprocess
import sys
from pathlib import Path

EXCLUDE = [
    # glibc & toolchain runtime
    "ld-linux*.so*", "libc.so*", "libm.so*", "libdl.so*", "libpthread.so*", "librt.so*",
    "libresolv.so*", "libutil.so*", "libnsl.so*", "libanl.so*", "libmvec.so*",
    "libBrokenLocale.so*", "libthread_db.so*", "libc_malloc_debug.so*", "libnss_*.so*",
    "libstdc++.so*", "libgcc_s.so*",
    # graphics drivers / GL dispatch
    "libGL.so*", "libGLX*.so*", "libGLdispatch.so*", "libOpenGL.so*", "libEGL*.so*",
    "libGLESv*.so*", "libglapi.so*", "libgbm.so*", "libvulkan.so*", "libdrm*.so*",
    "libva.so*", "libva-*.so*", "libvdpau*.so*", "libcuda*.so*", "libnvidia*.so*",
    "libnvcuvid*.so*", "libxshmfence.so*",
    # display server clients
    "libX11.so*", "libX11-xcb.so*", "libxcb.so*", "libxcb-*.so*", "libwayland-*.so*",
    # audio / session daemons (client must match host)
    "libasound.so*", "libpulse*.so*", "libpipewire-*.so*", "libjack*.so*", "libdbus-1.so*",
    # fonts (use host config + fonts)
    "libfontconfig.so*", "libfreetype.so*", "libharfbuzz.so*", "libexpat.so*",
]
NEVER_PATCH = {"chrome-sandbox"}


def is_elf(path: Path) -> bool:
    try:
        if path.is_symlink() or not path.is_file():
            return False
        with open(path, "rb") as fh:
            return fh.read(4) == b"\x7fELF"
    except OSError:
        return False


def excluded(soname: str) -> bool:
    return any(fnmatch.fnmatch(soname, pat) for pat in EXCLUDE)


def ldd(path: Path, search: str) -> list[tuple[str, str | None]]:
    env = dict(os.environ, LD_LIBRARY_PATH=search)
    res = subprocess.run(["ldd", str(path)], capture_output=True, text=True, env=env)
    deps = []
    for line in res.stdout.splitlines():
        line = line.strip()
        if "=>" not in line:
            continue
        name, rest = (p.strip() for p in line.split("=>", 1))
        if rest.startswith("not found"):
            deps.append((name, None))
        else:
            target = rest.split(" (", 1)[0].strip()
            deps.append((name, target or None))
    return deps


def main() -> int:
    appdir = Path(sys.argv[1]).resolve()
    libdir = Path(sys.argv[2]).resolve()
    libdir.mkdir(parents=True, exist_ok=True)

    elves = [p for p in appdir.rglob("*") if is_elf(p)]
    lib_dirs = sorted({str(p.parent) for p in elves if ".so" in p.name} | {str(libdir)})
    search = ":".join(lib_dirs)

    needs: dict[Path, set[Path]] = {}
    missing: dict[str, set[str]] = {}
    bundled: set[str] = set()
    queue = list(elves)
    seen: set[Path] = set()

    while queue:
        elf = queue.pop()
        if elf in seen:
            continue
        seen.add(elf)
        for soname, target in ldd(elf, search):
            if target is None:
                if not excluded(soname):
                    missing.setdefault(soname, set()).add(str(elf.relative_to(appdir)))
                continue
            tpath = Path(target).resolve()
            if appdir in tpath.parents:
                needs.setdefault(elf, set()).add(tpath.parent)
                continue
            if excluded(soname):
                continue
            dest = libdir / soname
            if not dest.exists():
                shutil.copy2(tpath, dest)
                os.chmod(dest, 0o755)
                bundled.add(soname)
                queue.append(dest)
            needs.setdefault(elf, set()).add(libdir)

    # Libraries also dlopen() siblings by bare soname (libobs -> libobs-opengl.so.30, plugins ->
    # helper libs). dlopen searches the *caller's* RUNPATH, so every ELF gets every directory in
    # the AppDir that holds shared libraries, not just the ones its DT_NEEDED entries resolved to.
    all_lib_dirs = {Path(d) for d in lib_dirs}
    all_lib_dirs |= {p.parent for p in appdir.rglob("lib*.so*") if p.is_file() or p.is_symlink()}
    all_lib_dirs.add(libdir)
    for elf in seen:
        if appdir in elf.parents or elf.parent == appdir:
            needs.setdefault(elf, set()).update(all_lib_dirs)

    patched = 0
    for elf, dirs in needs.items():
        if elf.name in NEVER_PATCH:
            continue
        entries = set()
        for d in dirs:
            rel = os.path.relpath(d, elf.parent)
            entries.add("$ORIGIN" if rel == "." else f"$ORIGIN/{rel}")
        rpath = ":".join(sorted(entries))
        res = subprocess.run(["patchelf", "--set-rpath", rpath, str(elf)], capture_output=True, text=True)
        if res.returncode != 0:
            print(f"warning: patchelf failed on {elf}: {res.stderr.strip()}")
        else:
            patched += 1

    print(f"bundle: {len(elves)} ELF files scanned, {len(bundled)} libraries bundled, {patched} RUNPATHs set")
    if missing:
        print("bundle: WARNING unresolved libraries (must exist on the host):")
        for soname, users in sorted(missing.items()):
            print(f"  {soname}  (needed by {', '.join(sorted(users)[:3])}{' ...' if len(users) > 3 else ''})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
