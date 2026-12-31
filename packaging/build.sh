#!/usr/bin/env bash
# Build OBS Launcher's Linux release artifacts.
#
#   packaging/build.sh [all|appdir|appimage|tarball|native|checksums|publish]...
#
#   appdir     self-contained app folder: portable Python 3.12 + PySide6 + obs_launcher
#   appimage   dist/obs-launcher-<ver>-x86_64.AppImage (+ .zsync for AppImageUpdate / Gear Lever)
#   tarball    dist/obs-launcher-<ver>-linux-x86_64.tar.gz with install.sh / uninstall.sh
#   native     dist/*.deb, *.rpm, *.pkg.tar.zst via nfpm (app in /opt/obs-launcher)
#   checksums  dist/SHA256SUMS
#   publish    upload dist/* to the GitHub release v<ver> (creates it if needed; needs `gh`)
#   all        appimage tarball native checksums   (default)
#
# Every format packages the same app folder, so there are no per-distro dependency names.
# Only glibc >= 2.28 and the usual desktop libraries (GL, xkbcommon, fontconfig) come from the
# system. The version comes from pyproject.toml. Downloaded tools are pinned and checksummed.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKG="$ROOT/packaging"
BUILD="$ROOT/build"
DIST="$ROOT/dist"
CACHE="${OBS_LAUNCHER_PKG_CACHE:-$ROOT/build/.tools}"
APPDIR="$BUILD/AppDir"
APP_ID="io.github.AragornDude.ObsLauncher"
REPO="AragornDude/obs-launcher"

PY_URL="https://github.com/niess/python-appimage/releases/download/python3.12/python3.12.15-cp312-cp312-manylinux_2_28_x86_64.AppImage"
PY_SHA="929ce69b45955bfc74af81fd65a65c3ad240593c99b3574466a94ebf0f987ebf"
PY_BIN="opt/python3.12/bin/python3.12"
APPIMAGETOOL_URL="https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage"
APPIMAGETOOL_SHA="ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"
NFPM_URL="https://github.com/goreleaser/nfpm/releases/download/v2.49.2/nfpm_2.49.2_Linux_x86_64.tar.gz"
NFPM_SHA="494554fc9105c0bcea5c5e8e6cb9b4ac155ff5b22f27501c9e9e8d8803ca1c15"

log() { printf '\n==> %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/pyproject.toml" | head -1)"
[[ -n "$VERSION" ]] || die "could not read version from pyproject.toml"
INIT_VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/obs_launcher/__init__.py")"
[[ "$VERSION" == "$INIT_VERSION" ]] || die "pyproject.toml ($VERSION) and obs_launcher/__init__.py ($INIT_VERSION) disagree"
export APPIMAGE_EXTRACT_AND_RUN=1   # run AppImage tools without FUSE (CI, containers)

fetch() {  # fetch <url> <sha256> <dest>
    local url=$1 sha=$2 dest=$3
    if [[ -f "$dest" ]] && echo "$sha  $dest" | sha256sum -c --status; then return; fi
    mkdir -p "$(dirname "$dest")"
    log "Downloading $(basename "$url")"
    curl -fsSL --retry 3 -o "$dest.part" "$url"
    echo "$sha  $dest.part" | sha256sum -c --status || die "checksum mismatch for $url"
    mv "$dest.part" "$dest"
}

tool_appimagetool() {
    fetch "$APPIMAGETOOL_URL" "$APPIMAGETOOL_SHA" "$CACHE/appimagetool.AppImage"
    chmod +x "$CACHE/appimagetool.AppImage"
    echo "$CACHE/appimagetool.AppImage"
}

tool_nfpm() {
    if [[ ! -x "$CACHE/nfpm" ]] || ! echo "$NFPM_SHA  $CACHE/nfpm.tar.gz" | sha256sum -c --status 2>/dev/null; then
        fetch "$NFPM_URL" "$NFPM_SHA" "$CACHE/nfpm.tar.gz"
        tar -xzf "$CACHE/nfpm.tar.gz" -C "$CACHE" nfpm
    fi
    echo "$CACHE/nfpm"
}

# --------------------------------------------------------------------------- app folder
build_appdir() {
    [[ -f "$APPDIR/.built-$VERSION" ]] && { log "AppDir for $VERSION already built"; return; }
    log "Building app folder for OBS Launcher $VERSION"
    fetch "$PY_URL" "$PY_SHA" "$CACHE/python.AppImage"
    chmod +x "$CACHE/python.AppImage"
    rm -rf "$APPDIR" "$BUILD/squashfs-root"
    mkdir -p "$BUILD"
    (cd "$BUILD" && "$CACHE/python.AppImage" --appimage-extract >/dev/null)
    mv "$BUILD/squashfs-root" "$APPDIR"
    # Drop python-appimage's own launcher, desktop entry and icons.
    rm -f "$APPDIR"/AppRun "$APPDIR"/*.desktop "$APPDIR"/*.png "$APPDIR"/.DirIcon
    rm -rf "$APPDIR/usr/share/applications" "$APPDIR/usr/share/metainfo" "$APPDIR/usr/share/icons"

    log "Building the obs_launcher wheel"
    rm -rf "$BUILD/wheel"
    "$APPDIR/$PY_BIN" -m pip wheel --quiet --no-deps --wheel-dir "$BUILD/wheel" "$ROOT"
    local wheel
    wheel="$(ls "$BUILD"/wheel/obs_launcher-"$VERSION"-*.whl)"

    log "Installing obs_launcher + PySide6 into the app folder"
    PIP_DISABLE_PIP_VERSION_CHECK=1 "$APPDIR/$PY_BIN" -I -m pip install --quiet --no-cache-dir \
        --no-warn-script-location "${wheel}[gui]"
    # Trim what a GUI app never uses.
    local site
    site="$("$APPDIR/$PY_BIN" -I -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
    rm -rf "$site"/PySide6/{examples,glue,include,typesystems,scripts} \
           "$site"/PySide6/Qt/{qml,translations/qtwebengine*} \
           "$site"/PySide6/{assistant,designer,linguist,lrelease,lupdate,qmllint,qmlformat,qmlls,uic,rcc} \
           "$APPDIR"/opt/python3.12/lib/python3.12/{test,idlelib,tkinter,turtledemo} \
           "$APPDIR"/usr/share/tcltk 2>/dev/null || true
    find "$APPDIR" -name __pycache__ -prune -exec rm -rf {} +
    "$APPDIR/$PY_BIN" -I -m compileall -q -j 0 "$APPDIR/opt/python3.12/lib" >/dev/null || true

    install -m 755 "$PKG/AppRun" "$APPDIR/AppRun"
    install -m 644 "$PKG/share/$APP_ID.desktop" "$APPDIR/$APP_ID.desktop"
    install -m 644 "$PKG/share/$APP_ID.svg" "$APPDIR/$APP_ID.svg"
    ln -sf "$APP_ID.svg" "$APPDIR/.DirIcon"
    install -Dm 644 "$PKG/share/$APP_ID.metainfo.xml" "$APPDIR/usr/share/metainfo/$APP_ID.appdata.xml"
    install -Dm 644 "$ROOT/LICENSE" "$APPDIR/LICENSE"

    log "Smoke test"
    env -i HOME="$BUILD" PATH=/usr/bin:/bin OBS_LAUNCHER_HOME="$BUILD/smoke-home" \
        "$APPDIR/AppRun" --version
    env -i HOME="$BUILD" PATH=/usr/bin:/bin QT_QPA_PLATFORM=offscreen \
        "$APPDIR/$PY_BIN" -I -c 'from PySide6.QtWidgets import QApplication; QApplication([]); print("PySide6 OK")'
    rm -rf "$BUILD/smoke-home"
    touch "$APPDIR/.built-$VERSION"
    du -sh "$APPDIR" | awk '{print "app folder size: " $1}'
}

# --------------------------------------------------------------------------- formats
build_appimage() {
    build_appdir
    local tool out="obs-launcher-$VERSION-x86_64.AppImage"
    tool="$(tool_appimagetool)"
    mkdir -p "$DIST"
    log "Packing $out"
    (cd "$DIST" && ARCH=x86_64 "$tool" --no-appstream \
        -u "gh-releases-zsync|${REPO%%/*}|${REPO##*/}|latest|obs-launcher-*-x86_64.AppImage.zsync" \
        "$APPDIR" "$DIST/$out" >"$BUILD/appimagetool.log" 2>&1) \
        || { cat "$BUILD/appimagetool.log"; die "appimagetool failed"; }
    chmod +x "$DIST/$out"
    "$DIST/$out" --version
}

build_tarball() {
    build_appdir
    local name="obs-launcher-$VERSION" stage="$BUILD/tarball"
    log "Packing $name-linux-x86_64.tar.gz"
    rm -rf "$stage" && mkdir -p "$stage/$name/share"
    cp -a "$APPDIR" "$stage/$name/app"
    rm -f "$stage/$name/app/.built-"*
    install -Dm 644 "$PKG/share/$APP_ID.desktop"      "$stage/$name/share/applications/$APP_ID.desktop"
    install -Dm 644 "$PKG/share/$APP_ID.svg"          "$stage/$name/share/icons/hicolor/scalable/apps/$APP_ID.svg"
    install -Dm 644 "$PKG/share/$APP_ID.metainfo.xml" "$stage/$name/share/metainfo/$APP_ID.metainfo.xml"
    install -m 755 "$PKG/install.sh" "$PKG/uninstall.sh" "$stage/$name/"
    install -m 644 "$ROOT/README.md" "$ROOT/LICENSE" "$ROOT/CHANGELOG.md" "$stage/$name/"
    mkdir -p "$DIST"
    tar -C "$stage" --owner=0 --group=0 -czf "$DIST/$name-linux-x86_64.tar.gz" "$name"
}

build_native() {
    build_appdir
    local nfpm
    nfpm="$(tool_nfpm)"
    mkdir -p "$DIST"
    # nfpm doesn't expand variables in file paths: fill them in ourselves.
    sed -e "s|\${APPDIR}|$APPDIR|g" -e "s|\${VERSION}|$VERSION|g" "$PKG/nfpm.yaml" > "$BUILD/nfpm.yaml"
    for packager in deb rpm archlinux; do
        log "Packing $packager"
        (cd "$ROOT" && "$nfpm" package --config "$BUILD/nfpm.yaml" --packager "$packager" --target "$DIST/" >&2)
    done
}

write_checksums() {
    log "Writing SHA256SUMS"
    (cd "$DIST" && rm -f SHA256SUMS && sha256sum -- * > SHA256SUMS && cat SHA256SUMS)
}

publish() {
    command -v gh >/dev/null || die "gh (GitHub CLI) is required to publish"
    local tag="v$VERSION"
    [[ -n "$(ls -A "$DIST" 2>/dev/null)" ]] || die "dist/ is empty; build first"
    if ! gh release view "$tag" --repo "$REPO" >/dev/null 2>&1; then
        log "Creating release $tag"
        local notes="$BUILD/release-notes.md"
        python3 "$PKG/release_notes.py" "$VERSION" > "$notes"
        gh release create "$tag" --repo "$REPO" --title "OBS Launcher $VERSION" --notes-file "$notes" --verify-tag
    fi
    log "Uploading to $tag"
    gh release upload "$tag" --repo "$REPO" --clobber "$DIST"/*
}

# --------------------------------------------------------------------------- main
steps=("$@")
[[ ${#steps[@]} -eq 0 ]] && steps=(all)
for step in "${steps[@]}"; do
    case "$step" in
        all)       rm -rf "$DIST"; build_appimage; build_tarball; build_native; write_checksums ;;
        appdir)    build_appdir ;;
        appimage)  build_appimage ;;
        tarball)   build_tarball ;;
        native)    build_native ;;
        checksums) write_checksums ;;
        publish)   publish ;;
        clean)     rm -rf "$BUILD" "$DIST" ;;
        *) die "unknown step: $step (all|appdir|appimage|tarball|native|checksums|publish|clean)" ;;
    esac
done
