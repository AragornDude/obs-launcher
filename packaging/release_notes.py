#!/usr/bin/env python3
"""Print GitHub release notes for a version: its CHANGELOG.md section plus install instructions."""
import re
import sys
from pathlib import Path

version = sys.argv[1]
changelog = (Path(__file__).resolve().parent.parent / "CHANGELOG.md").read_text()
m = re.search(rf"^## {re.escape(version)}\b.*?$\n(.*?)(?=^## |\Z)", changelog, re.S | re.M)
section = m.group(1).strip() if m else "See CHANGELOG.md."

print(f"""{section}

## Downloads

| File | For |
|---|---|
| `obs-launcher-{version}-x86_64.AppImage` | any distro: `chmod +x` it and run it (no install). Updates with AppImageUpdate / Gear Lever |
| `obs-launcher-{version}-linux-x86_64.tar.gz` | any distro: extract, then `./install.sh` (installs to `~/.local`, no sudo) |
| `obs-launcher_{version}-1_amd64.deb` | Debian, Ubuntu, Mint, Pop!_OS: `sudo apt install ./obs-launcher_{version}-1_amd64.deb` |
| `obs-launcher-{version}-1.x86_64.rpm` | Fedora, openSUSE: `sudo dnf install ./obs-launcher-{version}-1.x86_64.rpm` |
| `obs-launcher-{version}-1-x86_64.pkg.tar.zst` | Arch, EndeavourOS, Manjaro: `sudo pacman -U obs-launcher-{version}-1-x86_64.pkg.tar.zst` |

All builds are self-contained (Python and Qt included) and need x86-64 Linux with glibc 2.28 or newer.
Building OBS versions from source or from the PPA also needs `docker` or `podman`. `SHA256SUMS`
lists the checksums.

*Not affiliated with the OBS Project.*""")
