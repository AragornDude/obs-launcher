"""Parse what a user typed into a buildable source reference.

Accepted forms:
    33.0.1                                                     official release tag
    33.0.0-rc1 / 33.0.0-beta4                                  official pre-release tag
    https://github.com/obsproject/obs-studio/releases/tag/33.0.1
    https://github.com/<owner>/<repo>/tree/<branch-or-tag>
    https://github.com/<owner>/<repo>/commit/<sha>
    https://github.com/<owner>/<repo>/pull/<n>
    <40- or 7+-char hex sha>                                   commit in obsproject/obs-studio
    <owner>/<repo>@<ref>                                       shorthand for forks
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from .util import LauncherError

OFFICIAL_REPO = "https://github.com/obsproject/obs-studio.git"
RELEASE_RE = re.compile(r"^\d+\.\d+\.\d+(?:-(?:rc|beta)\d+)?$")
SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")
GH_URL_RE = re.compile(
    r"^https?://github\.com/(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?"
    r"(?:/(?P<kind>releases/tag|tree|commit|pull)/(?P<ref>[^?#]+?))?/?(?:[?#].*)?$"
)
SHORTHAND_RE = re.compile(r"^(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+)@(?P<ref>\S+)$")
_LABEL_CLEAN = re.compile(r"[^A-Za-z0-9._+-]+")


@dataclass
class SourceSpec:
    repo_url: str
    ref: str           # tag / branch / sha / PR number
    kind: str          # "tag" | "branch" | "commit" | "pr"
    label: str         # version label used for versions/<label>-<variant>
    official_release: bool

    @property
    def fetch_ref(self) -> str:
        if self.kind == "tag":
            return f"refs/tags/{self.ref}"
        if self.kind == "pr":
            return f"refs/pull/{self.ref}/head"
        return self.ref

    @property
    def major(self) -> Optional[int]:
        m = re.match(r"^(\d+)\.", self.ref if self.kind == "tag" else self.label)
        return int(m.group(1)) if m else None


def _clean(text: str) -> str:
    return _LABEL_CLEAN.sub("-", text).strip("-")[:60]


def _is_official(owner: str, repo: str) -> bool:
    return owner.lower() == "obsproject" and repo.lower() == "obs-studio"


def parse(spec: str) -> SourceSpec:
    s = spec.strip()
    if not s:
        raise LauncherError("Empty version / source.")

    if RELEASE_RE.match(s):
        return SourceSpec(OFFICIAL_REPO, s, "tag", s, True)

    if SHA_RE.match(s):
        return SourceSpec(OFFICIAL_REPO, s, "commit", f"git-{s[:10]}", False)

    m = SHORTHAND_RE.match(s)
    if m:
        owner, repo, ref = m["owner"], m["repo"], m["ref"]
        url = f"https://github.com/{owner}/{repo}.git"
        if SHA_RE.match(ref):
            return SourceSpec(url, ref, "commit", _clean(f"{owner}-git-{ref[:10]}"), False)
        official = _is_official(owner, repo)
        if official and RELEASE_RE.match(ref):
            return SourceSpec(url, ref, "tag", ref, True)
        return SourceSpec(url, ref, "branch", _clean(f"{owner}-{ref}"), False)

    m = GH_URL_RE.match(s)
    if m:
        owner, repo, kind, ref = m["owner"], m["repo"], m["kind"], m["ref"]
        url = f"https://github.com/{owner}/{repo}.git"
        official = _is_official(owner, repo)
        prefix = "" if official else f"{owner}-"
        if kind is None:
            raise LauncherError(
                "A repository URL needs a ref: paste a release, tree, commit or pull-request URL."
            )
        if kind == "releases/tag":
            label = ref if official else _clean(prefix + ref)
            return SourceSpec(url, ref, "tag", label, official and bool(RELEASE_RE.match(ref)))
        if kind == "commit":
            return SourceSpec(url, ref, "commit", _clean(f"{prefix}git-{ref[:10]}"), False)
        if kind == "pull":
            n = ref.split("/")[0]
            if not n.isdigit():
                raise LauncherError(f"Bad pull request reference: {ref}")
            return SourceSpec(url, n, "pr", _clean(f"{prefix}pr{n}"), False)
        if kind == "tree":
            if official and RELEASE_RE.match(ref):
                return SourceSpec(url, ref, "tag", ref, True)
            return SourceSpec(url, ref, "branch", _clean(prefix + ref), False)

    raise LauncherError(
        f"Don't know how to build {spec!r}. Use a version like 33.0.1, a commit sha, "
        "owner/repo@ref, or a github.com release/tree/commit/pull URL."
    )
