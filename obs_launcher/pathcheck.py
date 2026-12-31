"""Find folders and files an instance's OBS config points at that don't exist on this machine.

Typical cause: a config brought over from another computer or from a portable OBS install, so
paths still say /home/<other-user>/... or /path/to/obs-portable/....

Checked:
    output   recording folders of every profile (basic/profiles/*/basic.ini):
             [SimpleOutput] FilePath, [AdvOut] RecFilePath, [AdvOut] FFFilePath.
             OBS checks free space on the recording folder even when recording to a URL, and a
             missing folder reads as 0 bytes free ("not sufficient disk space").
    asset    absolute file paths used by sources in every scene collection (basic/scenes/*.json):
             images, media files, slideshows, browser-source local files, LUTs, shaders, ...

For each missing path, rewrite rules are tried in order and the first one that produces a path
that exists here wins:
    1. folder mappings the user added (stored per instance)
    2. the original OBS folder -> this instance. The original location comes from global.ini
       [Locations] (OBS 31+), saved in imported-locations.json before the launcher repoints it,
       or from paths containing /config/obs-studio/. A portable root maps to the instance folder
       (so <old-root>/assets/x.png -> instances/<id>/assets/x.png), a standard ~/.config maps
       to the instance's config folder.
    3. the old home folder -> this user's home (/home/OtherName/... -> /home/me/...).
Recording folders that no rule can resolve get the user's Videos folder as the proposal.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from urllib.parse import quote, unquote

from .instances import Instance, _read_ini, _replace_ini_value, imported_locations_file
from .util import read_json, timestamp_for_filename, write_json_atomic

OUTPUT_KEYS = [
    ("SimpleOutput", "FilePath", "Recording path (Simple mode)"),
    ("AdvOut", "RecFilePath", "Recording path (Advanced mode)"),
    ("AdvOut", "FFFilePath", "Custom output (FFmpeg) path"),
]
SKIP_PREFIXES = ("/dev/", "/proc/", "/sys/", "/run/", "/tmp/")
HOME_RE = re.compile(r"^(/home/[^/]+)(?=/|$)")
STATE_FILE = "pathcheck.json"


@dataclass
class Issue:
    kind: str                 # "output" | "asset"
    file: Path                # basic.ini or scene collection json
    where: str                # e.g. "Profile “Test SRT” · Recording path (Advanced mode)"
    old: str                  # the missing path, as a filesystem path
    pointer: tuple = ()       # output: (section, key); asset: keys/indexes into the json
    file_url: bool = False    # value was stored as file:///...
    proposed: Optional[str] = None
    proposed_exists: bool = False
    rule: str = ""            # how the proposal was found

    @property
    def key(self) -> str:
        return self.old


@dataclass
class Rule:
    old: str
    new: str
    label: str


@dataclass
class Report:
    issues: list[Issue] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    old_roots: list[str] = field(default_factory=list)  # suggestions for "map a folder"
    ignored: int = 0

    @property
    def fixable(self) -> list[Issue]:
        return [i for i in self.issues if i.proposed]

    @property
    def unresolved(self) -> list[Issue]:
        return [i for i in self.issues if not i.proposed]


# --------------------------------------------------------------------------- per-instance state

def _state_path(inst: Instance) -> Path:
    return inst.dir / STATE_FILE


def load_state(inst: Instance) -> dict:
    data = read_json(_state_path(inst))
    if not isinstance(data, dict):
        data = {}
    data.setdefault("mappings", [])
    data.setdefault("ignored", [])
    return data


def save_state(inst: Instance, state: dict) -> None:
    write_json_atomic(_state_path(inst), state)


def add_mapping(inst: Instance, old: str, new: str) -> None:
    state = load_state(inst)
    old, new = old.rstrip("/") or "/", new.rstrip("/") or "/"
    state["mappings"] = [m for m in state["mappings"] if m[0] != old] + [[old, new]]
    save_state(inst, state)


def ignore(inst: Instance, paths: list[str]) -> None:
    state = load_state(inst)
    state["ignored"] = sorted(set(state["ignored"]) | set(paths))
    save_state(inst, state)


def clear_ignored(inst: Instance) -> None:
    state = load_state(inst)
    state["ignored"] = []
    save_state(inst, state)


# --------------------------------------------------------------------------- scanning

def videos_dir() -> Path:
    if shutil.which("xdg-user-dir"):
        try:
            out = subprocess.run(["xdg-user-dir", "VIDEOS"], capture_output=True, text=True, timeout=3).stdout.strip()
            if out and Path(out).is_dir() and Path(out) != Path.home():
                return Path(out)
        except (OSError, subprocess.SubprocessError):
            pass
    v = Path.home() / "Videos"
    return v if v.is_dir() else Path.home()


def _missing(path: str) -> bool:
    return not os.path.lexists(path)


def _profile_name(ini: Path) -> str:
    cp = _read_ini(ini)
    if cp is not None and cp.has_option("General", "Name"):
        return cp.get("General", "Name")
    return ini.parent.name


def _scan_outputs(inst: Instance) -> list[Issue]:
    out = []
    for ini in sorted((inst.obs_config_dir / "basic" / "profiles").glob("*/basic.ini")):
        cp = _read_ini(ini)
        if cp is None:
            continue
        pname = _profile_name(ini)
        for section, key, label in OUTPUT_KEYS:
            if not cp.has_option(section, key):
                continue
            value = cp.get(section, key).strip()
            if value and not os.path.isdir(value):
                out.append(Issue("output", ini, f"Profile “{pname}” · {label}", value, (section, key)))
    return out


def _as_path(value: str) -> tuple[Optional[str], bool]:
    if value.startswith("file:///"):
        return unquote(value[len("file://"):]), True
    if value.startswith("/") and not value.startswith("//") and "\n" not in value:
        return value, False
    return None, False


def _walk(obj, pointer: tuple, source: str, found: list):
    if isinstance(obj, dict):
        if isinstance(obj.get("name"), str) and ("id" in obj or "versioned_id" in obj):
            source = obj["name"]
        for k, v in obj.items():
            _walk(v, pointer + (k,), source, found)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _walk(v, pointer + (i,), source, found)
    elif isinstance(obj, str):
        path, is_url = _as_path(obj)
        if path and len(path) > 1 and not path.startswith(SKIP_PREFIXES) and _missing(path):
            found.append((pointer, source, path, is_url))


def _scan_assets(inst: Instance) -> list[Issue]:
    out = []
    for js in sorted((inst.obs_config_dir / "basic" / "scenes").glob("*.json")):
        try:
            data = json.loads(js.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        cname = data.get("name", js.stem) if isinstance(data, dict) else js.stem
        found: list = []
        _walk(data, (), "", found)
        for pointer, source, path, is_url in found:
            where = f"Scenes “{cname}”" + (f" · {source}" if source else "")
            out.append(Issue("asset", js, where, path, pointer, is_url))
    return out


# --------------------------------------------------------------------------- rules

def _foreign_locations(inst: Instance) -> list[str]:
    values = list((read_json(imported_locations_file(inst)) or {}).values())
    cp = _read_ini(inst.obs_config_dir / "global.ini")
    if cp is not None and cp.has_section("Locations"):
        own = str(inst.config_dir)
        values += [v for _, v in cp.items("Locations") if v and not v.startswith(own) and not os.path.isdir(v)]
    return list(dict.fromkeys(v.rstrip("/") for v in values if v.startswith("/")))


def build_rules(inst: Instance, issues: list[Issue]) -> tuple[list[Rule], list[str]]:
    rules: list[Rule] = []
    roots: list[str] = []
    for old, new in load_state(inst)["mappings"]:
        rules.append(Rule(old, new, "your folder mapping"))

    config_dirs = set(_foreign_locations(inst))
    for i in issues:
        if "/config/obs-studio/" in i.old:
            config_dirs.add(i.old.split("/config/obs-studio/", 1)[0] + "/config")
    for cfg in sorted(config_dirs, key=len, reverse=True):
        p = Path(cfg)
        if p.name == ".config":
            # standard install: ~/.config -> this instance's config folder
            rules.append(Rule(cfg, str(inst.config_dir), "original OBS config folder → this instance"))
        else:
            # portable install: <root>/config -> instances/<id>/config, <root> -> instances/<id>
            rules.append(Rule(cfg, str(inst.config_dir), "original OBS config folder → this instance"))
            rules.append(Rule(str(p.parent), str(inst.dir), "original OBS folder → this instance's folder"))
            roots.append(str(p.parent))

    home = str(Path.home())
    homes = {m.group(1) for i in issues for m in [HOME_RE.match(i.old)] if m and m.group(1) != home}
    for h in sorted(homes):
        rules.append(Rule(h, home, f"old home folder {h} → {home}"))
        roots.append(h)
    return rules, list(dict.fromkeys(roots))


def _apply_rule(path: str, rule: Rule) -> Optional[str]:
    old = rule.old.rstrip("/")
    if path == old:
        return rule.new
    if path.startswith(old + "/"):
        return rule.new.rstrip("/") + path[len(old):]
    return None


def _propose(issue: Issue, rules: list[Rule], fallback_dir: Path) -> None:
    first_candidate = None
    for rule in rules:
        cand = _apply_rule(issue.old, rule)
        if cand is None:
            continue
        first_candidate = first_candidate or (cand, rule)
        exists = os.path.isdir(cand) if issue.kind == "output" else os.path.lexists(cand)
        if exists:
            issue.proposed, issue.proposed_exists, issue.rule = cand, True, rule.label
            return
    if issue.kind == "output":
        issue.proposed, issue.proposed_exists, issue.rule = str(fallback_dir), True, "your Videos folder"


def scan(inst: Instance, include_ignored: bool = False) -> Report:
    issues = _scan_outputs(inst) + _scan_assets(inst)
    rules, roots = build_rules(inst, issues)
    fallback = videos_dir()
    for i in issues:
        _propose(i, rules, fallback)
    report = Report(rules=rules, old_roots=roots)
    ignored = set(load_state(inst)["ignored"])
    for i in issues:
        if not include_ignored and i.old in ignored:
            report.ignored += 1
        else:
            report.issues.append(i)
    return report


# --------------------------------------------------------------------------- fixing

def _set_pointer(data, pointer: tuple, value) -> None:
    obj = data
    for k in pointer[:-1]:
        obj = obj[k]
    obj[pointer[-1]] = value


def apply(inst: Instance, fixes: list[tuple[Issue, str]]) -> int:
    """Apply (issue, new_path) pairs. Scene collections get a timestamped backup first.
    Missing recording folders the user chose are created. Returns the number of values changed."""
    changed = 0
    by_json: dict[Path, list[tuple[Issue, str]]] = {}
    for issue, new in fixes:
        if not new:
            continue
        if issue.kind == "output":
            Path(new).mkdir(parents=True, exist_ok=True)
            section, key = issue.pointer
            _replace_ini_value(issue.file, section, key, new)
            changed += 1
        else:
            by_json.setdefault(issue.file, []).append((issue, new))
    for js, items in by_json.items():
        data = json.loads(js.read_text(encoding="utf-8"))
        for issue, new in items:
            value = "file://" + quote(new) if issue.file_url else new
            _set_pointer(data, issue.pointer, value)
            changed += 1
        backup = js.with_name(f"{js.name}.before-pathfix-{timestamp_for_filename()}")
        shutil.copy2(js, backup)
        tmp = js.with_suffix(js.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=4, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, js)
    return changed
