# Changelog

## 0.1.0 (unreleased)

First public release.

- Isolated OBS instances (own config, data and cache; `--multi`), with clone, edit, delete and
  per-instance launch arguments and environment variables.
- Getting OBS versions in three tiers: pre-built AppImages (SHA-256 verified), Ubuntu PPA
  repacks in a container, and source builds of any GitHub tag, commit, branch, fork or pull
  request in a container, with or without the browser source.
- Per-instance GPU modes: auto, cpu, igpu, dgpu (NVIDIA PRIME offload / AMD `DRI_PRIME`).
- Desktop app (PySide6) with instance cards, a build console (cancel, copy log), version
  manager and dialogs. The full `obs-launcher` command line covers the same features.
- Plugin manager: install from `.deb`, `.zip`, `.tar.*` or `.so` (nested packages too), remove,
  and dependency/OBS-version checks.
- Default settings for new instances, taken from an existing instance's settings and active
  profile.
- Path check before launch: finds missing recording folders and scene files from configs made
  on another computer and offers fixes (folder mappings, portable-install remapping, old home
  folder).
- Release formats: AppImage (with zsync updates), tarball with `install.sh`, and `.deb`, `.rpm`
  and Arch packages. All are self-contained (bundled Python and Qt).
