#!/usr/bin/env bash
# Tier 3: compile OBS Studio from any GitHub ref into a portable AppDir.
#
# Env:
#   OBS_REPO             git URL (official repo or a fork)
#   OBS_FETCH_REF        refs/tags/<tag> | refs/pull/<n>/head | <branch> | <sha>
#   OBS_VERSION_LABEL    label reported by the launcher (also passed to OBS when it is X.Y.Z[-rcN])
#   OBS_OFFICIAL_RELEASE 1 when building an official release tag
#   BROWSER              1 = build obs-browser with the matching CEF, 0 = no browser
#   JOBS                 parallel compile jobs
#   HOST_UID/GID         (docker only) owner for /out
#
# Output: /out/AppDir (AppRun + opt/obs-launcher/...), /out/build-info.json
source /scripts/common.sh

SRC=/src
BUILD=/build
DEPS=/deps
APPDIR=/work/AppDir
# Install under a prefix that never exists on a host, so OBS's compiled-in absolute
# fallback paths can't pick up a system-wide OBS's plugins or data by accident.
PREFIX=/opt/obs-launcher
JOBS="${JOBS:-$(nproc)}"

. /etc/os-release
log "Tier 3 source build on ${PRETTY_NAME}: ${OBS_REPO} @ ${OBS_FETCH_REF} (browser=${BROWSER})"

apt-get update
apt_install_required ca-certificates curl git jq xz-utils bzip2 python3 patchelf binutils file \
    build-essential pkg-config ninja-build cmake gnupg

# ----------------------------------------------------------------------------- sources
log "Fetching sources"
git init -q "$SRC"
cd "$SRC"
git remote add origin "$OBS_REPO"
git fetch --depth 1 origin "$OBS_FETCH_REF"
git checkout -q FETCH_HEAD
git submodule update --init --recursive --depth 1 --jobs 8
COMMIT="$(git rev-parse HEAD)"
echo "commit: $COMMIT"

# ----------------------------------------------------------------------------- CMake version
need_cmake="$(grep -oP 'cmake_minimum_required\s*\(\s*VERSION\s+\K[0-9.]+' CMakeLists.txt | head -1)"
have_cmake="$(cmake --version | head -1 | grep -oP '[0-9]+\.[0-9]+(\.[0-9]+)?')"
if [[ -n "$need_cmake" ]] && ! printf '%s\n%s\n' "$need_cmake" "$have_cmake" | sort -V -C; then
    log "CMake ${have_cmake} < required ${need_cmake}; adding Kitware APT repository"
    curl -fsSL https://apt.kitware.com/keys/kitware-archive-latest.asc |
        gpg --dearmor -o /usr/share/keyrings/kitware-archive-keyring.gpg
    echo "deb [signed-by=/usr/share/keyrings/kitware-archive-keyring.gpg] https://apt.kitware.com/ubuntu/ ${VERSION_CODENAME} main" \
        > /etc/apt/sources.list.d/kitware.list
    apt-get update
    apt_install_required cmake
    cmake --version | head -1
fi

# ----------------------------------------------------------------------------- dependencies
log "Installing build dependencies"
apt_install_required \
    libglib2.0-dev extra-cmake-modules libcurl4-openssl-dev \
    libavcodec-dev libavdevice-dev libavfilter-dev libavformat-dev libavutil-dev \
    libswresample-dev libswscale-dev \
    libjansson-dev libx11-xcb-dev libwayland-dev libpipewire-0.3-dev libpulse-dev \
    libx264-dev libmbedtls-dev uthash-dev \
    libx11-dev libxcb-randr0-dev libxcb-shm0-dev libxcb-xinerama0-dev libxcb-composite0-dev \
    libxinerama-dev libxcb1-dev libxcb-xfixes0-dev libxss-dev libxkbcommon-dev \
    libxcomposite-dev libxdamage-dev libasound2-dev libfontconfig-dev libjack-jackd2-dev \
    libspeexdsp-dev libudev-dev libv4l-dev libva-dev libpci-dev libdrm-dev \
    nlohmann-json3-dev libwebsocketpp-dev libasio-dev \
    qt6-base-dev qt6-base-private-dev libqt6svg6-dev qt6-wayland \
    swig python3-dev libluajit-5.1-dev
apt_install_optional \
    libgles2-mesa-dev libgles-dev libgl1-mesa-dev libgl-dev libegl-dev libglvnd-dev \
    libfreetype-dev libfreetype6-dev libsndio-dev libatk1.0-dev libatk-bridge2.0-dev \
    libnss3-dev libcups2-dev libxrandr-dev libgbm-dev libxshmfence-dev \
    libsimde-dev libqrcodegencpp-dev libvpl-dev libvpl2 libffmpeg-nvenc-dev \
    librist-dev libsrt-openssl-dev libvlc-dev libfdk-aac-dev libcmocka-dev \
    qt6-wayland-dev qt6-qpa-plugins qt6-image-formats-plugins qt6-svg-plugins \
    libqt6opengl6-dev qt6-base-dev-tools libdatachannel-dev

echo "FFmpeg libavcodec $(pkg-config --modversion libavcodec 2>/dev/null || echo '?'), Qt $(pkg-config --modversion Qt6Core 2>/dev/null || echo '?')"

onoff() { if "$@"; then echo ON; else echo OFF; fi; }
ENABLE_VLC=$(onoff have_pkg libvlc-dev)
ENABLE_QSV=$(onoff have_pkg libvpl-dev)
ENABLE_NVENC=$(onoff have_pkg libffmpeg-nvenc-dev)
ENABLE_MPEGTS=$(onoff bash -c 'dpkg -s librist-dev >/dev/null 2>&1 && dpkg -s libsrt-openssl-dev >/dev/null 2>&1')
ENABLE_FDK=$(onoff have_pkg libfdk-aac-dev)
ENABLE_WEBRTC=$(onoff have_pkg libdatachannel-dev)

# ----------------------------------------------------------------------------- CEF
CEF_ARGS=()
CEF_VERSION=""
if [[ "$BROWSER" == "1" ]]; then
    log "Resolving Chromium Embedded Framework version"
    read -r CEF_VERSION CEF_REVISION CEF_HASH CEF_BASEURL < <(python3 - <<'PY'
import json, re, pathlib
src = pathlib.Path("/src")
def emit(d):
    if not d: return False
    rev = d.get("revision")
    if isinstance(rev, dict):
        rev = rev.get("ubuntu-x86_64") or rev.get("linux-x86_64")
    hashes = d.get("hashes") or {}
    h = hashes.get("ubuntu-x86_64") or hashes.get("linux-x86_64") or "-"
    print(d["version"], rev or "-", h, d.get("baseUrl") or "https://cdn-fastly.obsproject.com/downloads")
    return True
done = False
# OBS 33+: CMakePresets.json -> configurePresets[name=dependencies]
p = src / "CMakePresets.json"
if p.exists():
    for c in json.loads(p.read_text()).get("configurePresets", []):
        if c.get("name") == "dependencies":
            done = emit(c.get("vendor", {}).get("obsproject.com/obs-studio", {}).get("dependencies", {}).get("cef"))
# OBS 30-32: buildspec.json
if not done and (src / "buildspec.json").exists():
    done = emit(json.loads((src / "buildspec.json").read_text()).get("dependencies", {}).get("cef"))
# OBS <= 29: CI workflow variables
if not done:
    for wf in sorted((src / ".github").rglob("*.y*ml")):
        m = re.search(r"CEF_BUILD_VERSION_LINUX\s*:\s*['\"]?(\d+)", wf.read_text(errors="ignore")) \
            or re.search(r"CEF_BUILD_VERSION\s*:\s*['\"]?(\d+)", wf.read_text(errors="ignore"))
        if m:
            print(m.group(1), "-", "-", "https://cdn-fastly.obsproject.com/downloads"); done = True; break
if not done:
    print("- - - -")
PY
)
    [[ "$CEF_VERSION" != "-" && -n "$CEF_VERSION" ]] || die "Could not determine the CEF version for this OBS source tree"
    echo "CEF ${CEF_VERSION} (revision ${CEF_REVISION})"

    mkdir -p "$DEPS"
    candidates=()
    [[ "$CEF_REVISION" != "-" ]] && candidates+=("cef_binary_${CEF_VERSION}_linux_x86_64_v${CEF_REVISION}.tar.xz")
    candidates+=("cef_binary_${CEF_VERSION}_linux_x86_64.tar.xz" "cef_binary_${CEF_VERSION}_linux64.tar.bz2")
    cef_file=""
    for f in "${candidates[@]}"; do
        echo "trying ${CEF_BASEURL}/${f}"
        if curl -fL --retry 3 -o "$DEPS/$f" "${CEF_BASEURL}/${f}"; then
            cef_file="$f"; break
        fi
    done
    [[ -n "$cef_file" ]] || die "No CEF archive found for version ${CEF_VERSION}"
    if [[ "$CEF_HASH" != "-" && "$cef_file" == "${candidates[0]}" ]]; then
        echo "${CEF_HASH}  $DEPS/$cef_file" | sha256sum -c - || die "CEF checksum mismatch"
    fi
    mkdir -p "$DEPS/cef"
    tar --strip-components 1 -xf "$DEPS/$cef_file" -C "$DEPS/cef"
    rm -f "$DEPS/$cef_file"
    CEF_ARGS=(-DENABLE_BROWSER=ON -DBUILD_BROWSER=ON -DCEF_ROOT_DIR="$DEPS/cef")
else
    CEF_ARGS=(-DENABLE_BROWSER=OFF -DBUILD_BROWSER=OFF)
fi

# ----------------------------------------------------------------------------- configure & build
VERSION_ARGS=()
if [[ "$OBS_VERSION_LABEL" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-(rc|beta)[0-9]+)?$ ]]; then
    VERSION_ARGS=(-DOBS_VERSION_OVERRIDE="$OBS_VERSION_LABEL")
fi

log "Configuring"
cmake -S "$SRC" -B "$BUILD" -G Ninja -Wno-dev \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_INSTALL_PREFIX="$PREFIX" \
    -DCMAKE_INSTALL_LIBDIR=lib \
    -DCMAKE_COMPILE_WARNING_AS_ERROR=OFF \
    -DENABLE_CCACHE=OFF \
    -DQT_VERSION=6 \
    -DLINUX_PORTABLE=OFF -DENABLE_PORTABLE_CONFIG=OFF \
    -DENABLE_PIPEWIRE=ON -DENABLE_WAYLAND=ON \
    -DENABLE_AJA=OFF \
    -DENABLE_WEBRTC="$ENABLE_WEBRTC" \
    -DENABLE_VLC="$ENABLE_VLC" \
    -DENABLE_QSV11="$ENABLE_QSV" \
    -DENABLE_NATIVE_NVENC="$ENABLE_NVENC" \
    -DENABLE_NEW_MPEGTS_OUTPUT="$ENABLE_MPEGTS" \
    -DENABLE_LIBFDK="$ENABLE_FDK" \
    "${CEF_ARGS[@]}" "${VERSION_ARGS[@]}"

log "Compiling with ${JOBS} jobs"
cmake --build "$BUILD" --parallel "$JOBS"

log "Installing into AppDir"
DESTDIR="$APPDIR" cmake --install "$BUILD" --strip
[[ -x "$APPDIR$PREFIX/bin/obs" ]] || die "obs binary missing after install"

log "Deploying Qt plugins"
deploy_qt_plugins "$APPDIR$PREFIX/bin" "$APPDIR$PREFIX/plugins"

log "Bundling shared libraries (host graphics drivers excluded)"
python3 /scripts/bundle_appdir.py "$APPDIR" "$APPDIR$PREFIX/lib"
strip_appdir "$APPDIR$PREFIX/lib"

write_apprun "$APPDIR" "${PREFIX#/}/bin/obs"

browser=false
# OBS <= 32 installs plugins to lib/obs-plugins; OBS 33+ puts obs-browser in lib/obs-modules/core
compgen -G "$APPDIR$PREFIX/lib/obs-plugins/obs-browser.so" >/dev/null && browser=true
compgen -G "$APPDIR$PREFIX/lib/obs-modules/core/obs-browser.so" >/dev/null && browser=true
if [[ "$BROWSER" == "1" && "$browser" != "true" ]]; then
    die "Browser support was requested but obs-browser.so was not built"
fi
cat > /out/build-info.json <<EOF
{
  "commit": "${COMMIT}",
  "base": "${PRETTY_NAME}",
  "cef_version": "${CEF_VERSION}",
  "capabilities": {
    "browser": ${browser},
    "vaapi": true,
    "qsv": $([[ $ENABLE_QSV == ON ]] && echo true || echo false),
    "nvenc": $([[ $ENABLE_NVENC == ON ]] && echo true || echo false),
    "webrtc": $([[ $ENABLE_WEBRTC == ON ]] && echo true || echo false)
  },
  "notes": "Built from ${OBS_REPO} ${OBS_FETCH_REF} (${COMMIT:0:10}) on ${PRETTY_NAME}"
}
EOF

deliver "$APPDIR"
log "Tier 3 done"
