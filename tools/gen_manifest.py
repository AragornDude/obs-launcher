#!/usr/bin/env python3
"""Regenerate the Tier 1 versions.json manifest from upstream AppImage providers.

    python3 tools/gen_manifest.py > versions.json
    python3 tools/gen_manifest.py -o obs_launcher/data/versions.json

Providers:
  * pkgforge-dev/OBS-Studio-AppImage   -> "browser" (full build, primary)
  * ivan-hc/OBS-Studio-appimage (full) -> "browser" mirror
  * ivan-hc/OBS-Studio-appimage (lite) -> "nobrowser" (no libcef)

SHA256 comes from the GitHub release asset digest. Set GITHUB_TOKEN to avoid the
60 requests/hour anonymous rate limit.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import date

API = "https://api.github.com/repos/{repo}/releases?per_page=100&page={page}"
LITE_MAX_MAJOR_EXCLUSIVE = 33

PROVIDERS = [
    # (repo, provider id, variant, asset regex with a 'version' group)
    ("pkgforge-dev/OBS-Studio-AppImage", "pkgforge-dev", "browser",
     re.compile(r"^OBS_Studio-(?P<version>\d+\.\d+\.\d+)-\d+-anylinux-x86_64\.AppImage$")),
    ("ivan-hc/OBS-Studio-appimage", "ivan-hc-full", "browser",
     re.compile(r"^OBS-Studio_(?P<version>\d+\.\d+\.\d+)-\d+-archimage[\d.]*-full-x86_64\.AppImage$")),
    ("ivan-hc/OBS-Studio-appimage", "ivan-hc-lite", "nobrowser",
     re.compile(r"^OBS-Studio_(?P<version>\d+\.\d+\.\d+)-\d+-archimage[\d.]*-lite-x86_64\.AppImage$")),
]


def gh_get(url: str):
    headers = {"User-Agent": "obs-launcher-manifest-gen", "Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as resp:
        return json.load(resp)


def releases(repo: str, max_pages: int):
    for page in range(1, max_pages + 1):
        batch = gh_get(API.format(repo=repo, page=page))
        if not batch:
            return
        yield from batch


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--output", help="write to file instead of stdout")
    ap.add_argument("--pages", type=int, default=3, help="release pages (x100) to scan per repo")
    args = ap.parse_args()

    # version -> variant -> list of artifacts (newest build first per provider)
    found: dict[str, dict[str, list[dict]]] = {}
    release_dates: dict[str, str] = {}
    cache: dict[str, list] = {}

    for repo, provider, variant, pattern in PROVIDERS:
        if repo not in cache:
            print(f"scanning {repo} ...", file=sys.stderr)
            # "continuous" releases are overwritten in place, so their SHA256 would go stale.
            cache[repo] = [
                r for r in releases(repo, args.pages)
                if not r.get("draft") and r.get("tag_name") != "continuous"
            ]
        seen_versions: set[str] = set()
        # releases are returned newest first; keep only the newest build of each version per provider
        for rel in cache[repo]:
            for asset in rel.get("assets", []):
                m = pattern.match(asset["name"])
                if not m:
                    continue
                version = m.group("version")
                if version in seen_versions:
                    continue
                if provider == "ivan-hc-lite" and int(version.split(".")[0]) >= LITE_MAX_MAJOR_EXCLUSIVE:
                    # OBS 33+ treats obs-browser as a compiled-in core module; lite repacks strip
                    # libcef from a browser-enabled build, so OBS refuses to start. The launcher
                    # falls through to a Tier 3 ENABLE_BROWSER=OFF build instead.
                    continue
                seen_versions.add(version)
                digest = asset.get("digest") or ""
                art = {
                    "url": asset["browser_download_url"],
                    "provider": provider,
                    "sha256": digest.split(":", 1)[1] if digest.startswith("sha256:") else "",
                    "size": asset.get("size"),
                }
                found.setdefault(version, {}).setdefault(variant, []).append(art)
                pub = (rel.get("published_at") or "")[:10]
                if pub and (version not in release_dates or pub < release_dates[version]):
                    release_dates[version] = pub

    def vkey(v: str):
        return tuple(int(p) for p in v.split("."))

    versions = []
    for version in sorted(found, key=vkey, reverse=True):
        artifacts = {}
        for variant, cands in found[version].items():
            primary, *mirrors = cands
            entry = dict(primary)
            if mirrors:
                entry["mirrors"] = mirrors
            artifacts[variant] = entry
        versions.append({"version": version, "release_date": release_dates.get(version, ""), "artifacts": artifacts})

    manifest = {
        "schema_version": 1,
        "generated": date.today().isoformat(),
        "versions": versions,
    }
    text = json.dumps(manifest, indent=2) + "\n"
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"wrote {len(versions)} versions to {args.output}", file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            sys.exit("GitHub API rate limit hit; export GITHUB_TOKEN=<token> and retry.")
        raise
