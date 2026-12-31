"""Per-instance OBS plugins: install from .deb / .zip / .tar.* / .so, list, remove.

OBS (Linux, 28+) loads user plugins from  $XDG_CONFIG_HOME/obs-studio/plugins/<name>/
    bin/64bit/<name>.so      the module; the file name MUST equal the folder name
    data/                    locale, effects, images (optional)
Each instance has its own XDG_CONFIG_HOME, so plugins are per instance.

Packages are unpacked into a temp dir (never "installed" on the host). OBS modules are recognised
by content, not by path: an x86-64 ELF shared object that exports obs_module_load. The package's
layout then decides where its data folder is:
    native  .../<name>/bin/64bit/<name>.so  + .../<name>/data       (zips from GitHub releases)
    system  .../obs-plugins/<name>.so       + .../share/obs/obs-plugins/<name>/   (.deb, make install)
    bare    <name>.so                       + sibling data/ or <name>/ (loose archives)
Archives inside archives (a .deb in a .zip, ...) are unpacked too.

Nothing in a package is executed. Dependencies are checked by reading DT_NEEDED from the ELF file
and looking for each library in the plugin's own folder, the instance's OBS runtime and the host.
"""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import tarfile
import tempfile
import zipfile
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

from .instances import Instance
from .util import LauncherError, now_iso, read_json, write_json_atomic

META_FILE = ".obs-launcher-plugin.json"
TAR_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2", ".tar.zst", ".tzst")
PACKAGE_SUFFIXES = (".deb", ".zip", *TAR_SUFFIXES, ".so")
FILE_FILTER = "OBS plugin packages (*.deb *.zip *.tar *.tar.gz *.tgz *.tar.xz *.txz *.tar.bz2 *.tar.zst *.so)"
MAX_NESTING = 3
EM_X86_64 = 0x3E


# --------------------------------------------------------------------------- ELF helpers

def _elf_header(path: Path) -> Optional[bytes]:
    try:
        with open(path, "rb") as fh:
            head = fh.read(64)
    except OSError:
        return None
    return head if len(head) == 64 and head[:4] == b"\x7fELF" else None


def elf_machine(path: Path) -> Optional[int]:
    head = _elf_header(path)
    if head is None:
        return None
    endian = "<" if head[5] == 1 else ">"
    return struct.unpack_from(endian + "H", head, 18)[0]


def is_obs_module(path: Path) -> bool:
    """An OBS module exports obs_module_load; the symbol name is in .dynstr, so a byte scan finds it."""
    if _elf_header(path) is None:
        return False
    try:
        return b"obs_module_load" in path.read_bytes()
    except OSError:
        return False


def elf_needed(path: Path) -> list[str]:
    """DT_NEEDED entries of a 64-bit little-endian ELF, read from the section headers."""
    try:
        data = path.read_bytes()
    except OSError:
        return []
    if data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return []
    try:
        shoff, = struct.unpack_from("<Q", data, 0x28)
        shentsize, shnum = struct.unpack_from("<HH", data, 0x3A)
        sections = [struct.unpack_from("<IIQQQQIIQQ", data, shoff + i * shentsize) for i in range(shnum)]
        needed = []
        for _name, sh_type, _f, _a, off, size, link, _i, _al, entsize in sections:
            if sh_type != 6:  # SHT_DYNAMIC
                continue
            stroff = sections[link][4]
            for pos in range(off, off + size, entsize or 16):
                tag, val = struct.unpack_from("<qQ", data, pos)
                if tag == 0:
                    break
                if tag == 1:  # DT_NEEDED
                    end = data.index(b"\0", stroff + val)
                    needed.append(data[stroff + val:end].decode(errors="replace"))
        return needed
    except (struct.error, IndexError, ValueError):
        return []


@lru_cache(maxsize=1)
def _host_lib_dirs() -> tuple[str, ...]:
    dirs = ["/usr/lib", "/usr/lib64", "/lib", "/lib64", "/usr/lib/x86_64-linux-gnu", "/lib/x86_64-linux-gnu",
            "/usr/local/lib"]
    conf = Path("/etc/ld.so.conf.d")
    if conf.is_dir():
        for f in sorted(conf.glob("*.conf")):
            try:
                for line in f.read_text().splitlines():
                    line = line.strip()
                    if line and not line.startswith(("#", "include")):
                        dirs.append(line)
            except OSError:
                pass
    return tuple(d for d in dict.fromkeys(dirs) if os.path.isdir(d))


@lru_cache(maxsize=8)
def _runtime_lib_dirs(runtime_root: str) -> tuple[str, ...]:
    root = Path(runtime_root)
    if not root.is_dir():
        return ()
    return tuple(sorted({str(p.parent) for p in root.rglob("*.so*") if p.is_file()}))


def runtime_root_for(inst: Instance) -> Optional[Path]:
    if inst.use_system_obs or not inst.obs_version:
        return None
    from . import versions
    iv = versions.get_installed(inst.obs_version, inst.browser_support)
    return (iv.path / "squashfs-root").resolve() if iv else None


def _obs_lib_dirs(inst: Instance) -> list[str]:
    """Where the instance's OBS keeps libobs: its runtime, or the host for System OBS."""
    root = runtime_root_for(inst)
    return list(_runtime_lib_dirs(str(root))) if root else list(_host_lib_dirs())


def missing_libraries(so: Path, inst: Instance) -> list[str]:
    root = runtime_root_for(inst)
    search = [str(so.parent), *(_runtime_lib_dirs(str(root)) if root else ()), *_host_lib_dirs()]
    return [lib for lib in elf_needed(so) if not any(os.path.exists(os.path.join(d, lib)) for d in search)]


def problems(so: Optional[Path], inst: Instance) -> list[str]:
    """Human-readable reasons the plugin is unlikely to load in this instance (empty = looks fine)."""
    if so is None:
        return ["Module file missing: expected bin/64bit/<folder name>.so"]
    out = []
    obs_dirs = _obs_lib_dirs(inst)
    for lib in elf_needed(so):
        # libobs.so.0 = OBS <= 29, libobs.so.30 = OBS 30+. A plugin linked against a libobs the
        # instance's OBS doesn't provide would pull a second libobs in from the host (or fail).
        if lib.startswith(("libobs.so.", "libobs-frontend-api.so.")):
            if not any(os.path.exists(os.path.join(d, lib)) for d in obs_dirs):
                out.append(f"Built for a different OBS version (needs {lib}, which this instance's OBS doesn't have)")
    missing = missing_libraries(so, inst)
    if missing:
        out.append("Missing libraries: " + ", ".join(missing))
    return out


# --------------------------------------------------------------------------- unpacking

def _is_tar(name: str) -> bool:
    return name.lower().endswith(TAR_SUFFIXES)


def _is_package(name: str) -> bool:
    low = name.lower()
    return low.endswith((".deb", ".zip")) or _is_tar(low)


def _safe_extract_zip(src: Path, dest: Path) -> None:
    root = dest.resolve()
    with zipfile.ZipFile(src) as zf:
        for info in zf.infolist():
            target = (dest / info.filename).resolve()
            if target != root and root not in target.parents:
                raise LauncherError(f"{src.name}: refusing unsafe path {info.filename!r}")
        zf.extractall(dest)
    # zip doesn't keep the exec bit portably; not needed for .so loading but keep files readable
    for p in dest.rglob("*"):
        if p.is_file():
            p.chmod(p.stat().st_mode | 0o644)


def _check_tar_members(tf: tarfile.TarFile, dest: Path, src: Path) -> None:
    root = dest.resolve()
    for m in tf.getmembers():
        target = (dest / m.name).resolve()
        if (target != root and root not in target.parents) or m.isdev() or \
                (m.issym() or m.islnk()) and (os.path.isabs(m.linkname) or ".." in Path(m.linkname).parts):
            raise LauncherError(f"{src.name}: refusing unsafe archive member {m.name!r}")


def _safe_extract_tar(src: Path, dest: Path) -> None:
    try:
        with tarfile.open(src, "r:*") as tf:
            if hasattr(tarfile, "data_filter"):
                tf.extractall(dest, filter="data")
            else:  # Python < 3.10.12 / 3.11.4: check members ourselves
                _check_tar_members(tf, dest, src)
                tf.extractall(dest)
        return
    except tarfile.CompressionError:
        pass
    except tarfile.TarError as exc:
        raise LauncherError(f"{src.name}: not a readable tar archive ({exc})") from exc
    # compression Python can't read here (e.g. zstd on older Pythons): fall back to bsdtar / tar
    for tool in (["bsdtar", "-xf"], ["tar", "-xf"]):
        if shutil.which(tool[0]):
            res = subprocess.run([*tool, str(src), "-C", str(dest), "--no-same-owner"],
                                 capture_output=True, text=True)
            if res.returncode == 0:
                return
    raise LauncherError(f"{src.name}: unsupported compression (install bsdtar/libarchive)")


def _extract_deb(src: Path, dest: Path) -> dict:
    """.deb = ar archive holding debian-binary, control.tar.*, data.tar.*. Returns control fields."""
    with open(src, "rb") as fh:
        if fh.read(8) != b"!<arch>\n":
            raise LauncherError(f"{src.name} is not a valid .deb package")
        control: dict = {}
        found_data = False
        while True:
            header = fh.read(60)
            if len(header) < 60:
                break
            name = header[:16].decode(errors="replace").strip().rstrip("/")
            size = int(header[48:58].decode().strip() or 0)
            body = fh.read(size)
            if size % 2:
                fh.read(1)
            if name.startswith(("data.tar", "control.tar")):
                member = dest / ("_" + name)
                member.write_bytes(body)
                if name.startswith("data.tar"):
                    _safe_extract_tar(member, dest)
                    found_data = True
                else:
                    cdir = dest / "_control"
                    cdir.mkdir()
                    _safe_extract_tar(member, cdir)
                    control = _parse_control(cdir / "control")
                    shutil.rmtree(cdir, ignore_errors=True)
                member.unlink()
        if not found_data:
            raise LauncherError(f"{src.name}: no data archive inside the .deb")
        return control


def _parse_control(path: Path) -> dict:
    fields = {}
    try:
        for line in path.read_text(errors="replace").splitlines():
            if ":" in line and not line.startswith((" ", "\t")):
                k, v = line.split(":", 1)
                fields[k.strip()] = v.strip()
    except OSError:
        pass
    return fields


# --------------------------------------------------------------------------- package inspection

@dataclass
class Candidate:
    name: str
    so: Path
    data: Optional[Path]
    native_root: Optional[Path]  # whole folder to copy for the native layout
    origin: str                  # file the plugin came from (for display)
    version: str = ""


@dataclass
class Package:
    """An unpacked package. Use as a context manager so the temp dir is removed."""
    source: Path
    tmp: Path
    candidates: list[Candidate] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


def open_package(path: Path) -> Package:
    path = Path(path).expanduser()
    if not path.is_file():
        raise LauncherError(f"File not found: {path}")
    if not path.name.lower().endswith(PACKAGE_SUFFIXES):
        raise LauncherError(f"{path.name}: unsupported file type. Use a .deb, .zip, .tar.* or .so file.")
    tmp = Path(tempfile.mkdtemp(prefix="obs-launcher-plugin-"))
    pkg = Package(source=path, tmp=tmp)
    try:
        _unpack_into(pkg, path, tmp / "root", depth=0, version="")
        if not pkg.candidates:
            pkg.notes.insert(0, _explain_nothing_found(tmp))
    except BaseException:
        pkg.close()
        raise
    return pkg


def _unpack_into(pkg: Package, src: Path, dest: Path, depth: int, version: str) -> None:
    dest.mkdir(parents=True)
    low = src.name.lower()
    if low.endswith(".so"):
        shutil.copy2(src, dest / src.name)
    elif low.endswith(".deb"):
        control = _extract_deb(src, dest)
        version = control.get("Version", version)
        if control.get("Architecture") not in (None, "amd64", "all"):
            pkg.notes.append(f"{src.name} is built for {control['Architecture']}, not x86-64 (amd64).")
    elif low.endswith(".zip"):
        _safe_extract_zip(src, dest)
    elif _is_tar(low):
        _safe_extract_tar(src, dest)

    found = _find_candidates(dest, src.name, version)
    known = {c.name for c in pkg.candidates}
    pkg.candidates += [c for c in found if c.name not in known]
    if found or depth >= MAX_NESTING:
        return
    # Nothing directly inside: look for packages within the package (e.g. a .deb inside a .zip).
    nested = sorted(p for p in dest.rglob("*") if p.is_file() and _is_package(p.name))
    for i, inner in enumerate(nested):
        _unpack_into(pkg, inner, dest.parent / f"{dest.name}.{i}", depth + 1, version)


def _find_candidates(root: Path, origin: str, version: str) -> list[Candidate]:
    out: dict[str, Candidate] = {}
    for so in sorted(root.rglob("*.so")):
        if not so.is_file() or so.is_symlink() or elf_machine(so) != EM_X86_64 or not is_obs_module(so):
            continue
        name = so.stem
        if name in out:
            continue
        if so.parent.name == "64bit" and so.parent.parent.name == "bin":
            native = so.parent.parent.parent
            data = native / "data" if (native / "data").is_dir() else None
            out[name] = Candidate(name, so, data, native, origin, version)
            continue
        data = None
        for d in root.rglob(f"obs-plugins/{name}"):
            if d.is_dir() and d.parent.parent.name == "obs":  # share/obs/obs-plugins/<name>
                data = d
                break
        if data is None:
            for d in (so.parent / "data", so.parent / name):
                if d.is_dir():
                    data = d
                    break
        out[name] = Candidate(name, so, data, None, origin, version)
    return list(out.values())


def _explain_nothing_found(tmp: Path) -> str:
    files = [p for p in tmp.rglob("*") if p.is_file()]
    if any(p.suffix.lower() == ".dll" for p in files):
        return "This package is a Windows build (.dll). Download the Linux / Ubuntu version instead."
    if any(p.suffix.lower() in (".dylib", ".pkg", ".plugin") or ".plugin/" in str(p) for p in files):
        return "This package is a macOS build. Download the Linux / Ubuntu version instead."
    other_arch = [p for p in files if p.suffix == ".so" and elf_machine(p) not in (None, EM_X86_64)]
    if other_arch:
        return "This package's plugin is built for a different CPU architecture (not x86-64)."
    if any(p.suffix == ".so" for p in files):
        return "The package contains libraries, but none of them is an OBS plugin (no obs_module_load)."
    return "No OBS plugin found in this package."


# --------------------------------------------------------------------------- installed plugins

@dataclass
class InstalledPlugin:
    name: str
    path: Path
    module: Optional[Path]
    version: str = ""
    source: str = ""
    installed_at: str = ""
    managed: bool = False  # installed through the launcher (has our metadata)

    @property
    def broken_layout(self) -> bool:
        return self.module is None


def list_installed(inst: Instance) -> list[InstalledPlugin]:
    root = inst.plugins_dir
    if not root.is_dir():
        return []
    out = []
    for d in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        so = d / "bin" / "64bit" / f"{d.name}.so"
        meta = read_json(d / META_FILE) or {}
        out.append(InstalledPlugin(
            name=d.name, path=d, module=so if so.is_file() else None,
            version=meta.get("version", ""), source=meta.get("source", ""),
            installed_at=meta.get("installed_at", ""), managed=bool(meta),
        ))
    return out


def install(pkg: Package, inst: Instance, names: Optional[Iterable[str]] = None) -> list[InstalledPlugin]:
    """Install the package's plugins (all, or only `names`), replacing same-named ones."""
    wanted = set(names) if names is not None else None
    chosen = [c for c in pkg.candidates if wanted is None or c.name in wanted]
    if not chosen:
        raise LauncherError("No OBS plugin to install." + (f" {pkg.notes[0]}" if pkg.notes else ""))
    inst.plugins_dir.mkdir(parents=True, exist_ok=True)
    done = []
    for c in chosen:
        staging = inst.plugins_dir / f".{c.name}.installing"
        shutil.rmtree(staging, ignore_errors=True)
        try:
            # native layout, unless the "folder" is just the top of an unpacked archive
            if c.native_root is not None and c.native_root.parent != pkg.tmp:
                shutil.copytree(c.native_root, staging, symlinks=True)
                # the module file must be named after its folder
                target = staging / "bin" / "64bit" / f"{c.name}.so"
                if not target.exists():
                    shutil.copy2(c.so, target)
            else:
                (staging / "bin" / "64bit").mkdir(parents=True)
                shutil.copy2(c.so, staging / "bin" / "64bit" / f"{c.name}.so")
                if c.data is not None:
                    shutil.copytree(c.data, staging / "data", symlinks=True)
            write_json_atomic(staging / META_FILE, {
                "name": c.name, "version": c.version, "source": pkg.source.name,
                "origin": c.origin, "installed_at": now_iso(),
            })
            final = inst.plugins_dir / c.name
            if final.exists():
                shutil.rmtree(final)
            staging.rename(final)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        done.append(next(p for p in list_installed(inst) if p.name == c.name))
    return done


def remove(inst: Instance, name: str) -> None:
    target = inst.plugins_dir / name
    if not name or "/" in name or name.startswith(".") or not target.is_dir():
        raise LauncherError(f"Plugin {name!r} is not installed in {inst.name}.")
    shutil.rmtree(target)
