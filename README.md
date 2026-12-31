# OBS Launcher

Run several OBS Studio setups side by side on Linux, each completely isolated, in the spirit of
Prism Launcher. Each **instance** has its own OBS version, scenes, profiles, plugins and GPU
choice. Your system OBS and `~/.config/obs-studio` are never touched.

> **Not affiliated with the OBS Project.** OBS Launcher is an independent tool that downloads,
> builds and starts [OBS Studio](https://obsproject.com). "OBS" and "OBS Studio" are trademarks
> of the OBS Project.

**Status: early release (0.1).** Tested on Arch Linux (Hyprland/Wayland) on an Intel + NVIDIA
hybrid laptop. Other distributions, desktops and GPU setups should work but are less tested.
Bug reports are welcome.

## Features

- **Isolated instances.** Each instance runs with its own config, data and cache folders. Run
  several at once, clone them, or switch an instance to another OBS version while keeping its
  scenes and plugins.
- **Any OBS version.** OBS Launcher gets each version the fastest way available:
  1. a pre-built AppImage, checked against its SHA-256 hash;
  2. a repack of the official Ubuntu PPA, built in a throwaway container;
  3. a build from source in a throwaway container, for any tag, beta, commit, branch, fork or
     pull request on GitHub. These builds can include or leave out the browser source (CEF).
- **GPU per instance:** `auto`, `cpu` (software rendering, x264 only), `igpu` (render and VA-API
  on the integrated GPU) or `dgpu` (render and NVENC or VA-API on the discrete GPU, PRIME offload).
- **Plugin manager.** Add a plugin's Linux `.deb`, `.zip` or `.tar.*` (a `.deb` inside a
  `.zip` works too) to one instance. Nothing is installed system-wide. Missing libraries and
  OBS-version mismatches are flagged.
- **Default settings.** Save one instance's settings (everything in OBS's Settings window) as the
  starting point for new instances. Scenes aren't copied.
- **Path check for imported configs.** Before launch, the launcher finds recording folders and
  scene files that don't exist on this computer and offers fixes. For example, it rewrites
  `/home/olduser/...` or a portable OBS folder from another computer.
- **Build console.** Live logs for downloads and builds, with cancel and copy.
- **Everything is scriptable** through the `obs-launcher` command line.

## Install

Download from the [latest release](https://github.com/AragornDude/obs-launcher/releases/latest).
Every format is self-contained (Python and Qt included) and runs on x86-64 Linux with glibc 2.28
or newer.

| Format | How |
|---|---|
| **AppImage** (any distro) | `chmod +x obs-launcher-*-x86_64.AppImage`, then run it. Running it with no arguments opens the app; with arguments it's the CLI. Symlink it into `~/.local/bin/obs-launcher` to use it as a command. Updates with [AppImageUpdate](https://github.com/AppImageCommunity/AppImageUpdate) or [Gear Lever](https://flathub.org/apps/it.mijorus.gearlever). |
| **Tarball** (any distro) | Extract it, then run `./install.sh`. This installs to `~/.local` without sudo (`--prefix /usr/local` with sudo for system-wide). `./uninstall.sh` removes it. |
| **Debian / Ubuntu** | `sudo apt install ./obs-launcher_*_amd64.deb` |
| **Fedora / openSUSE** | `sudo dnf install ./obs-launcher-*.x86_64.rpm` |
| **Arch / Manjaro** | `sudo pacman -U obs-launcher-*-x86_64.pkg.tar.zst` |

Building OBS versions from source or from the Ubuntu PPA (Tiers 2 and 3) also needs `docker` or
`podman`. Downloading pre-built OBS versions doesn't need either.

Uninstalling the launcher never deletes your instances. They stay in
`~/.local/share/obs-launcher` until you delete that folder.

### From source

Needs Python 3.10 or newer:

```sh
git clone https://github.com/AragornDude/obs-launcher
cd obs-launcher
python3 -m venv .venv
.venv/bin/pip install '.[gui]'
.venv/bin/obs-launcher gui
```

The command-line core uses only the Python standard library. Without the `gui` extra you get
everything except the desktop app.

## Using it

In the desktop app, click **New Instance**, give it a name, pick an OBS version and GPU mode,
and click **Launch**. The version is downloaded or built in the background, and the **Build
Console** shows progress. Each instance card has **Edit**, **Plugins**, **Paths** and a **⋯** menu
with clone, folders, logs and default settings.

The same from the command line:

```sh
obs-launcher version available                        # versions with pre-built downloads
obs-launcher instance create "Main Broadcast" --version 33.0.1 --install
obs-launcher instance launch main-broadcast
obs-launcher instance clone main-broadcast "Backup"   # obs-websocket port 4455 → 4456
obs-launcher instance set backup --gpu igpu           # applies on next launch
obs-launcher instance set backup --version 32.2.2 --install   # swap OBS version; scenes stay
obs-launcher version build https://github.com/obsproject/obs-studio/pull/12345 --no-browser
obs-launcher plugin add main-broadcast ~/Downloads/some-plugin-x86_64-linux-gnu.deb
obs-launcher instance check main-broadcast --fix      # repair paths from another computer
obs-launcher info                                     # GPUs, container runtime, data folder
```

`version install` and `version build` accept a version (`33.0.1`, `33.0.0-beta4`), any
`github.com/<owner>/<repo>/{releases/tag,tree,commit,pull}/…` URL, `owner/repo@ref`, or a
commit hash. Run `obs-launcher --help` for everything.

## Where things live

```
~/.local/share/obs-launcher/            ($XDG_DATA_HOME, or $OBS_LAUNCHER_HOME)
├── config.json                         launcher settings
├── versions/<version>-<variant>/       OBS runtimes (read-only once installed)
├── defaults/                           saved default settings for new instances
└── instances/<id>/
    ├── instance.json                   version, GPU mode, launch args, extra env
    ├── config/obs-studio/              OBS's config: scenes, profiles, plugins/
    ├── data/  cache/                   OBS's data and cache folders
    └── logs/                           the launcher's log of each OBS session
```

Each instance folder is self-contained: back it up, copy it or delete it as a whole.

## More detail

### GPU modes

| Mode | What it sets | Result |
|---|---|---|
| auto | nothing | your session's default |
| cpu | `LIBGL_ALWAYS_SOFTWARE=1`, hides CUDA and VA-API | software rendering, x264 only |
| igpu | `DRI_PRIME=<iGPU PCI tag>`, iGPU's `LIBVA_DRIVER_NAME`, hides CUDA | render + VA-API/QSV on the iGPU |
| dgpu | NVIDIA: the `prime-run` variables. AMD: `DRI_PRIME=1` | render + encode on the discrete GPU |

An instance's extra environment variables are applied last and can override any of these.

**VA-API in source-built and PPA runtimes uses your system's VA driver** (`intel-media-driver` for
Intel, Mesa for AMD). If OBS logs `VAAPI: Failed to initialize display`, install that driver.
The VLC source likewise needs VLC installed on the system.

### Default settings

On any instance, choose **⋯ → Set settings as default for new instances**
(`obs-launcher instance set-default <id>`). New instances then start with a copy of:
- `global.ini` and `user.ini`: app settings, theme and window layout;
- the active profile: Output, Video, Audio, Stream (**including the stream key**), Hotkeys;
- plugin settings such as obs-websocket.

Scene collections, other profiles and plugins aren't copied. Untick **Start from default
settings** in the New Instance dialog (or pass `instance create --blank`) to start from OBS's
own defaults.

### Plugins

The **Plugins** button opens the plugin manager. It unpacks the package in a temporary folder
and finds the OBS module by its contents. It copies the module and its data into the instance's
`config/obs-studio/plugins/<name>/`. Windows and macOS builds are recognised and refused with
an explanation. Plugins that ship extra helper libraries in their package may show as having
missing libraries. Clones copy plugins; default settings don't.

### Path check

A config from another computer still points at that computer's folders. A missing recording
folder makes OBS stop with *"There is not sufficient disk space to continue recording"*, even
when recording to a URL. Before each launch, and from the **Paths** button, the launcher checks
every profile's recording folders and every file used by scenes. For each missing path it tries
these rewrites and keeps the first that exists:
1. folder mappings you add;
2. the original OBS folder → this instance's folder (copy a portable install's asset folders
   into the instance folder and they're found);
3. the old home folder → yours.

Scene collections are backed up before any change.

### Manifest of pre-built versions

`obs_launcher/data/versions.json` lists the pre-built AppImages (from
[pkgforge-dev](https://github.com/pkgforge-dev) and [ivan-hc](https://github.com/ivan-hc)).
Regenerate it from their GitHub releases:

```sh
GITHUB_TOKEN=… python3 tools/gen_manifest.py -o obs_launcher/data/versions.json
```

To use your own manifest, host it anywhere, set `"manifest_url"` in `config.json`, and run
`obs-launcher manifest refresh`.

## Development

```sh
python3 -m venv .venv && .venv/bin/pip install -e '.[gui]'
.venv/bin/python -m unittest discover -s tests
packaging/build.sh            # build every release format into dist/
packaging/release.sh X.Y.Z    # bump, tag and push; GitHub Actions publishes the release
```

Set `OBS_LAUNCHER_HOME=/some/folder` to keep test data away from your real instances.
[docs/design.md](docs/design.md) explains the non-obvious decisions: GPU variables, builders,
the bundler and plugin handling.

## License

OBS Launcher is free software under the [GNU General Public License v3.0 or later](LICENSE).
OBS Studio and the AppImages it downloads are separate projects under their own licenses.
