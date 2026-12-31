#!/bin/sh
# Remove OBS Launcher installed by install.sh. Use the same --prefix you installed with.
# Your instances and downloaded OBS versions (~/.local/share/obs-launcher) are kept.
set -eu
APP_ID="io.github.AragornDude.ObsLauncher"
PREFIX="${HOME}/.local"
while [ $# -gt 0 ]; do
    case "$1" in
        --prefix) PREFIX="$2"; shift 2 ;;
        --prefix=*) PREFIX="${1#--prefix=}"; shift ;;
        -h|--help) sed -n '2,4p' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done
link="$PREFIX/bin/obs-launcher"
if [ -L "$link" ] && [ "$(readlink "$link")" = "$PREFIX/lib/obs-launcher/AppRun" ]; then rm -f "$link"; fi
rm -rf "$PREFIX/lib/obs-launcher"
rm -f "$PREFIX/share/applications/$APP_ID.desktop" \
      "$PREFIX/share/icons/hicolor/scalable/apps/$APP_ID.svg" \
      "$PREFIX/share/metainfo/$APP_ID.metainfo.xml"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$PREFIX/share/applications" || true
echo "OBS Launcher removed from $PREFIX."
echo "Your instances and OBS versions are still in ${XDG_DATA_HOME:-$HOME/.local/share}/obs-launcher (delete that folder to remove them)."
