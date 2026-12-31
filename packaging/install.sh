#!/bin/sh
# Install OBS Launcher from the release tarball. User-scoped by default (no sudo).
#
#   ./install.sh                  installs into ~/.local
#   sudo ./install.sh --prefix /usr/local     system-wide
#
# Files: <prefix>/lib/obs-launcher/ (the app), <prefix>/bin/obs-launcher (symlink),
# the desktop entry, icon and AppStream metadata under <prefix>/share.
# Your instances live in ~/.local/share/obs-launcher and are never touched by install/uninstall.
set -eu
APP_ID="io.github.AragornDude.ObsLauncher"
PREFIX="${HOME}/.local"
while [ $# -gt 0 ]; do
    case "$1" in
        --prefix) PREFIX="$2"; shift 2 ;;
        --prefix=*) PREFIX="${1#--prefix=}"; shift ;;
        -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done
SRC="$(cd "$(dirname "$0")" && pwd)"
[ -x "$SRC/app/AppRun" ] || { echo "error: run install.sh from the extracted release folder" >&2; exit 1; }

LIBDIR="$PREFIX/lib/obs-launcher"
echo "Installing OBS Launcher into $PREFIX"
rm -rf "$LIBDIR.new"
mkdir -p "$PREFIX/lib" "$PREFIX/bin"
cp -a "$SRC/app" "$LIBDIR.new"
rm -rf "$LIBDIR"
mv "$LIBDIR.new" "$LIBDIR"
ln -sfn "$LIBDIR/AppRun" "$PREFIX/bin/obs-launcher"

install -Dm 644 "$SRC/share/icons/hicolor/scalable/apps/$APP_ID.svg" \
    "$PREFIX/share/icons/hicolor/scalable/apps/$APP_ID.svg"
install -Dm 644 "$SRC/share/metainfo/$APP_ID.metainfo.xml" "$PREFIX/share/metainfo/$APP_ID.metainfo.xml"
# Absolute Exec path: the desktop session's PATH may not include $PREFIX/bin.
mkdir -p "$PREFIX/share/applications"
sed "s|^Exec=obs-launcher|Exec=$PREFIX/bin/obs-launcher|" "$SRC/share/applications/$APP_ID.desktop" \
    > "$PREFIX/share/applications/$APP_ID.desktop"
chmod 644 "$PREFIX/share/applications/$APP_ID.desktop"

command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$PREFIX/share/applications" || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q -t "$PREFIX/share/icons/hicolor" 2>/dev/null || true

echo "Installed: $PREFIX/bin/obs-launcher"
case ":$PATH:" in
    *":$PREFIX/bin:"*) ;;
    *) echo
       echo "Note: $PREFIX/bin is not in your PATH, so the 'obs-launcher' command won't be found."
       echo "Add this to your shell profile (e.g. ~/.bashrc or ~/.profile):"
       echo "    export PATH=\"$PREFIX/bin:\$PATH\"" ;;
esac
echo "Start it from your application menu (OBS Launcher) or run: obs-launcher"
