#!/usr/bin/env bash
# Cut a release:  packaging/release.sh <version> [--local]
#
#   1. checks the tree is clean and on main, and CHANGELOG.md has a "## <version>" section
#   2. sets the version in pyproject.toml, obs_launcher/__init__.py and the AppStream metainfo,
#      and dates the changelog heading
#   3. runs the unit tests and a full local build (packaging/build.sh all) as a check
#   4. commits "Release v<version>", tags v<version>, pushes main and the tag
#      -> the release workflow builds every format and attaches it to the GitHub release
#   --local  also uploads the locally built files right away (if GitHub Actions is unavailable)
#   RELEASE_TRAILER="Co-Authored-By: ..."  optional trailer line for the release commit
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

VERSION="${1:-}"; LOCAL="${2:-}"
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "usage: packaging/release.sh X.Y.Z [--local]"
TAG="v$VERSION"
TODAY="$(date -u +%Y-%m-%d)"

[[ -z "$(git status --porcelain)" ]] || die "working tree not clean; commit or stash first"
[[ "$(git branch --show-current)" == "main" ]] || die "releases are cut from main"
git rev-parse -q --verify "refs/tags/$TAG" >/dev/null && die "tag $TAG already exists"
grep -qE "^## $VERSION( |$)" CHANGELOG.md || die "CHANGELOG.md has no '## $VERSION' section; write the notes first"

echo "==> Setting version $VERSION"
sed -i "s/^version = \".*\"/version = \"$VERSION\"/" pyproject.toml
sed -i "s/^__version__ = \".*\"/__version__ = \"$VERSION\"/" obs_launcher/__init__.py
sed -i -E "s/^## $VERSION( \(unreleased\))?$/## $VERSION ($TODAY)/" CHANGELOG.md
META=packaging/share/io.github.AragornDude.ObsLauncher.metainfo.xml
if grep -q "<release version=\"$VERSION\"" "$META"; then
    sed -i "s|<release version=\"$VERSION\" date=\"[^\"]*\"/>|<release version=\"$VERSION\" date=\"$TODAY\"/>|" "$META"
else
    sed -i "s|<releases>|<releases>\n    <release version=\"$VERSION\" date=\"$TODAY\"/>|" "$META"
fi

echo "==> Unit tests"
python3 -m unittest discover -s tests

echo "==> Local build (sanity check)"
rm -rf build/AppDir
packaging/build.sh all

git add -A
if ! git diff --cached --quiet; then
    git commit -q -m "Release $TAG" ${RELEASE_TRAILER:+-m "$RELEASE_TRAILER"}
fi
git tag -a "$TAG" -m "OBS Launcher $VERSION"
echo "==> Pushing main and $TAG (GitHub Actions builds and publishes the release)"
git push origin main "$TAG"

if [[ "$LOCAL" == "--local" ]]; then
    packaging/build.sh publish
fi
echo
echo "Done. Watch the build: gh run watch --repo AragornDude/obs-launcher"
echo "Release page:         https://github.com/AragornDude/obs-launcher/releases/tag/$TAG"
