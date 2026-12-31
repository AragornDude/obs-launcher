#!/usr/bin/env bash
# Tier 2: repackage the official ppa:obsproject/obs-studio build into a portable AppDir.
#
# Env:
#   OBS_PKG_VERSION  exact Debian package version to install (e.g. 33.0.0-0obsproject3~resolute)
#   HOST_UID/GID     (docker only) owner for /out
#
# Output: /out/AppDir (AppRun + usr/...), /out/build-info.json
source /scripts/common.sh

APPDIR=/work/AppDir
. /etc/os-release
log "Tier 2 PPA repack on ${PRETTY_NAME} for obs-studio ${OBS_PKG_VERSION:-<latest>}"

apt-get update
apt_install_required ca-certificates software-properties-common gpg-agent python3 patchelf binutils file

log "Adding ppa:obsproject/obs-studio"
add-apt-repository -y ppa:obsproject/obs-studio
apt-get update

pkg="obs-studio"
[[ -n "${OBS_PKG_VERSION:-}" ]] && pkg="obs-studio=${OBS_PKG_VERSION}"
log "Installing ${pkg}"
apt_install_required "$pkg"
# Runtime Qt plugins (wayland/xcb/image formats) that OBS loads dynamically.
apt_install_optional qt6-wayland qt6-qpa-plugins qt6-image-formats-plugins qt6-svg-plugins \
    libqt6svg6 qt6-gtk-platformtheme

installed="$(dpkg-query -W -f='${Version}' obs-studio)"
log "Installed obs-studio ${installed}"

log "Copying package files into AppDir"
mkdir -p "$APPDIR"
dpkg -L obs-studio | while IFS= read -r f; do
    case "$f" in
        /usr/share/doc/*|/usr/share/man/*|/usr/share/lintian/*) continue ;;
    esac
    if [[ -f "$f" || -L "$f" ]]; then
        cp -a --parents "$f" "$APPDIR/"
    fi
done
[[ -x "$APPDIR/usr/bin/obs" ]] || die "obs binary missing after copy"

log "Deploying Qt plugins"
deploy_qt_plugins "$APPDIR/usr/bin" "$APPDIR/usr/plugins"

log "Bundling shared libraries (host graphics drivers excluded)"
python3 /scripts/bundle_appdir.py "$APPDIR" "$APPDIR/usr/lib"

write_apprun "$APPDIR" "usr/bin/obs"

browser=false
compgen -G "$APPDIR/usr/lib/*/obs-plugins/obs-browser.so" >/dev/null && browser=true
compgen -G "$APPDIR/usr/lib/*/obs-modules/core/obs-browser.so" >/dev/null && browser=true
compgen -G "$APPDIR/usr/lib/obs-modules/core/obs-browser.so" >/dev/null && browser=true
cat > /out/build-info.json <<EOF
{
  "package_version": "${installed}",
  "base": "${PRETTY_NAME}",
  "capabilities": {"browser": ${browser}},
  "notes": "Repackaged from ppa:obsproject/obs-studio ${installed} on ${PRETTY_NAME}"
}
EOF

deliver "$APPDIR"
log "Tier 2 done"
