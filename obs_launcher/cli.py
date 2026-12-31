"""Command-line interface. `obs-launcher gui` opens the desktop app."""

from __future__ import annotations

import argparse
import os
import json
import shlex
import sys
from dataclasses import asdict
from pathlib import Path

from . import __version__, acquire, defaults, gpu, instances, manifest, pathcheck, paths, plugins, runner, versions
from .config import Config
from .jobs import Job
from .util import LauncherError, human_size


def _cfg() -> Config:
    paths.ensure_layout()
    return Config.load()


def _run_job(title: str, fn):
    job = Job(title)
    job.on_log(lambda _j, line: print(line, flush=True))
    try:
        return job.run(fn)
    except KeyboardInterrupt:
        job.cancel()
        raise LauncherError("Interrupted.")


def _parse_env(pairs: list[str]) -> dict:
    out = {}
    for p in pairs or []:
        if "=" not in p:
            raise LauncherError(f"--env expects KEY=VALUE, got {p!r}")
        k, v = p.split("=", 1)
        out[k] = v
    return out


def _tiers(text: str | None):
    if not text:
        return acquire.ALL_TIERS
    try:
        return tuple(int(t) for t in text.split(","))
    except ValueError as exc:
        raise LauncherError("--tiers expects e.g. 1,3") from exc


# --------------------------------------------------------------------------- instance commands

def cmd_instance_list(args, cfg):
    rows = instances.list_all()
    if args.json:
        print(json.dumps([asdict(i) | {"running": runner.is_running(i)} for i in rows], indent=2))
        return
    if not rows:
        print("No instances. Create one with: obs-launcher instance create \"My Instance\" --version 33.0.1")
        return
    for i in rows:
        status = "RUNNING" if runner.is_running(i) else "stopped"
        installed = i.use_system_obs or (i.obs_version and versions.get_installed(i.obs_version, i.browser_support))
        rt = i.runtime_label() + ("" if i.use_system_obs else (" +browser" if i.browser_support else " nobrowser"))
        warn = "" if installed else "  [runtime not installed]"
        print(f"{i.id:24} {status:8} {rt:28} gpu={i.gpu_mode:5} {i.name}{warn}")


def cmd_instance_create(args, cfg):
    inst = instances.create(
        name=args.name,
        instance_id=args.id,
        obs_version=None if args.system else args.version,
        use_system_obs=args.system,
        browser_support=not args.no_browser,
        gpu_mode=args.gpu,
        launch_args=shlex.split(args.args) if args.args else [],
        custom_env=_parse_env(args.env),
        use_default=not args.blank,
    )
    print(f"Created instance {inst.id} at {inst.dir}")
    info = defaults.get()
    if info and not args.blank:
        print(f"Applied default settings ({info.summary})")
    if args.install and inst.obs_version:
        _run_job(f"Install {inst.obs_version}", lambda job: acquire.switch_runtime(cfg, job, inst.id))
    elif inst.obs_version and not versions.get_installed(inst.obs_version, inst.browser_support):
        print(f"note: runtime not installed yet; run `obs-launcher version install {inst.obs_version}"
              f"{'' if inst.browser_support else ' --no-browser'}` or pass --install")


def _print_report(report) -> None:
    for i in report.issues:
        fix = f"-> {i.proposed}  ({i.rule})" if i.proposed else "-> not found (use --map OLD=NEW)"
        print(f"  [{i.kind}] {i.where}\n      {i.old}\n      {fix}")
    if report.ignored:
        print(f"  ({report.ignored} ignored path(s) not shown; --show-ignored)")


def cmd_instance_check(args, cfg):
    inst = instances.load(args.id)
    for m in args.map or []:
        if "=" not in m:
            raise LauncherError(f"--map needs OLD=NEW, got {m!r}")
        old, new = m.split("=", 1)
        pathcheck.add_mapping(inst, old, new)
    report = pathcheck.scan(inst, include_ignored=args.show_ignored)
    if not report.issues:
        print(f"{inst.name}: all folders and files found." + (f" ({report.ignored} ignored)" if report.ignored else ""))
        return
    print(f"{inst.name}: {len(report.issues)} missing folder(s)/file(s)")
    _print_report(report)
    if args.fix:
        if runner.is_running(inst):
            raise LauncherError("OBS is running for this instance; close it first (it rewrites its config on exit).")
        fixes = [(i, args.output_dir if (i.kind == "output" and args.output_dir) else i.proposed)
                 for i in report.issues if i.proposed or (i.kind == "output" and args.output_dir)]
        print(f"Fixed {pathcheck.apply(inst, fixes)} path(s).")
    elif report.fixable:
        print("Run again with --fix to apply the proposals.")


def cmd_plugin_list(args, cfg):
    inst = instances.load(args.id)
    rows = plugins.list_installed(inst)
    if not rows:
        print(f"No plugins in {inst.name} ({inst.plugins_dir})")
    for p in rows:
        issues = plugins.problems(p.module, inst)
        print(f"{p.name:<32} {p.version or '-':<12} {'OK' if not issues else 'WARNING: ' + '; '.join(issues)}")


def cmd_plugin_add(args, cfg):
    inst = instances.load(args.id)
    with plugins.open_package(Path(args.file)) as pkg:
        for note in pkg.notes:
            print(f"note: {note}")
        names = [c.name for c in pkg.candidates]
        existing = {p.name for p in plugins.list_installed(inst)} & set(names)
        if existing and not args.replace:
            raise LauncherError(f"Already installed: {', '.join(sorted(existing))}. Pass --replace to overwrite.")
        for p in plugins.install(pkg, inst):
            print(f"Installed {p.name} {p.version}".rstrip() + f" -> {p.path}")
            for issue in plugins.problems(p.module, inst):
                print(f"  warning: {issue}")
    if runner.is_running(inst):
        print("note: OBS is running; restart it to load the plugin")


def cmd_plugin_remove(args, cfg):
    inst = instances.load(args.id)
    plugins.remove(inst, args.name)
    print(f"Removed {args.name} from {inst.name}" + (" (restart OBS to unload it)" if runner.is_running(inst) else ""))


def cmd_defaults_set(args, cfg):
    inst = instances.load(args.id)
    if runner.is_running(inst):
        print("note: OBS is running; settings changed since it started are saved only when OBS exits")
    info = defaults.save_from(inst)
    print(f"Default settings saved ({info.summary})")


def cmd_defaults_show(args, cfg):
    info = defaults.get()
    print(f"Default settings: {info.summary}\n  {defaults.defaults_dir()}" if info else "No default settings saved.")


def cmd_defaults_clear(args, cfg):
    print("Default settings cleared." if defaults.clear() else "No default settings saved.")


def cmd_instance_show(args, cfg):
    inst = instances.load(args.id)
    data = asdict(inst)
    data["running_pid"] = runner.running_pid(inst)
    data["path"] = str(inst.dir)
    data["websocket_port"] = instances.get_ws_port(inst)
    try:
        plan = runner.build_plan(inst, cfg)
        data["launch_command"] = plan.argv
        data["injected_env"] = plan.injected
    except LauncherError as exc:
        data["launch_error"] = str(exc)
    print(json.dumps(data, indent=2))


def cmd_instance_set(args, cfg):
    inst = instances.load(args.id)
    if args.name:
        inst.name = args.name
    if args.gpu:
        inst.gpu_mode = args.gpu
    if args.args is not None:
        inst.launch_args = shlex.split(args.args)
    if args.env:
        inst.custom_env.update(_parse_env(args.env))
    for k in args.unset_env or []:
        inst.custom_env.pop(k, None)
    if args.system:
        inst.use_system_obs = True

    want_version = args.version
    want_browser = None if args.browser is None else args.browser
    runtime_change = want_version is not None or want_browser is not None
    if runtime_change and not args.system:
        target_ver = want_version or inst.obs_version
        target_browser = inst.browser_support if want_browser is None else want_browser
        if not target_ver:
            raise LauncherError("Instance has no version; pass --version.")
        label = acquire.label_for(target_ver)
        if versions.get_installed(label, target_browser):
            inst.obs_version, inst.browser_support, inst.use_system_obs = label, target_browser, False
            instances.update(inst)
            print(f"{inst.id}: now uses {versions.version_key(label, target_browser)} (already installed)")
            return
        if not args.install:
            instances.update(inst)
            raise LauncherError(
                f"{versions.version_key(label, target_browser)} is not installed. Re-run with --install "
                "to acquire it (the instance keeps its current runtime until that finishes)."
            )
        instances.update(inst)
        _run_job("Switch runtime", lambda job: acquire.switch_runtime(cfg, job, inst.id, target_ver, target_browser, _tiers(args.tiers)))
        return
    instances.update(inst)
    print(f"Updated {inst.id}")


def cmd_instance_clone(args, cfg):
    new, change = instances.clone(args.src, args.name, args.id, bump_websocket_port=not args.keep_port)
    print(f"Cloned {args.src} -> {new.id} ({new.dir})")
    if change:
        print(f"obs-websocket port {change[0]} -> {change[1]}")


def cmd_instance_delete(args, cfg):
    inst = instances.load(args.id)
    if not args.yes:
        reply = input(f"Delete instance {inst.id} and ALL its scenes/profiles at {inst.dir}? [y/N] ")
        if reply.strip().lower() not in ("y", "yes"):
            print("Aborted.")
            return
    instances.delete(inst.id)
    print(f"Deleted {inst.id}")


def cmd_instance_plugins(args, cfg):
    inst = instances.load(args.id)
    inst.plugins_dir.mkdir(parents=True, exist_ok=True)
    print(inst.plugins_dir)
    if not args.print_only:
        instances.open_folder(inst.plugins_dir)


def cmd_instance_launch(args, cfg):
    inst = instances.load(args.id)
    report = pathcheck.scan(inst)
    if report.issues:
        print(f"warning: {len(report.issues)} folder(s)/file(s) in this config don't exist here "
              f"(`obs-launcher i check {inst.id}` to review, --fix to repair):", file=sys.stderr)
        for i in report.issues[:5]:
            print(f"  {i.where}: {i.old}", file=sys.stderr)
    proc, log_path = runner.launch(inst, cfg, args.extra)
    print(f"Launched {inst.id} (pid {proc.pid}); log: {log_path}")
    if args.wait:
        rc = proc.wait()
        print(f"{inst.id} exited with code {rc}")


def cmd_instance_stop(args, cfg):
    inst = instances.load(args.id)
    if runner.stop(inst, force=args.force):
        print(f"Stopped {inst.id}")
    elif runner.is_running(inst):
        raise LauncherError(f"{inst.id} did not exit in time; retry with --force")
    else:
        print(f"{inst.id} is not running")


def cmd_instance_logs(args, cfg):
    inst = instances.load(args.id)
    path = runner.latest_log(inst)
    if args.obs:
        logs = sorted(runner.obs_log_dir(inst).glob("*.txt"))
        path = logs[-1] if logs else None
    if not path:
        print("No logs yet.")
        return
    if args.path:
        print(path)
    else:
        sys.stdout.write(path.read_text(errors="replace"))


# --------------------------------------------------------------------------- version commands

def cmd_version_list(args, cfg):
    rows = versions.list_installed()
    if not rows:
        print("No runtimes installed.")
    for iv in rows:
        m = iv.meta
        print(f"{iv.key:32} {m.source_tier:6} {m.provider:28} {m.installed_at}")


def cmd_version_available(args, cfg):
    installed = {iv.key for iv in versions.list_installed()}
    for e in manifest.load(cfg):
        cols = []
        for variant in versions.VARIANTS:
            cands = e.candidates(variant)
            if not cands:
                cols.append(f"{variant}: -")
                continue
            mark = "*" if f"{e.version}-{variant}" in installed else " "
            size = f" {human_size(cands[0].size)}" if cands[0].size else ""
            cols.append(f"{variant}{mark}: {cands[0].provider}{size}")
        print(f"{e.version:10} {e.release_date:10}  " + "   ".join(cols))
    print("\n* = installed. Anything else (betas, commits, forks) can be built with `version build`.")


def cmd_version_install(args, cfg):
    _run_job(
        f"Install {args.spec}",
        lambda job: acquire.ensure_runtime(cfg, job, args.spec, not args.no_browser, _tiers(args.tiers), args.force),
    )


def cmd_version_build(args, cfg):
    _run_job(
        f"Build {args.source}",
        lambda job: acquire.ensure_runtime(cfg, job, args.source, not args.no_browser, (3,), args.force),
    )


def cmd_version_import(args, cfg):
    versions.import_appimage(Path(args.appimage), args.version, not args.no_browser, print)


def cmd_version_remove(args, cfg):
    users = [i.id for i in instances.list_all()
             if not i.use_system_obs and i.obs_version and versions.version_key(i.obs_version, i.browser_support) == args.key]
    if users and not args.force:
        raise LauncherError(f"{args.key} is used by: {', '.join(users)}. Pass --force to remove anyway.")
    versions.remove_version(args.key)
    print(f"Removed {args.key}")


def cmd_manifest_refresh(args, cfg):
    print(manifest.refresh(cfg))


def cmd_info(args, cfg):
    print(f"obs-launcher {__version__}")
    print(f"data root:   {paths.data_root()}")
    print(f"config:      {paths.config_file()}")
    print(f"system OBS:  {cfg.system_obs_path}")
    try:
        from .builders.container import detect_runtime
        print(f"containers:  {detect_runtime(cfg)}")
    except LauncherError as exc:
        print(f"containers:  unavailable ({exc})")
    print("GPUs:")
    for g in gpu.detect_gpus():
        print(f"  {g.card}: {g.vendor}{' (boot display)' if g.boot_vga else ''}")
    print(f"dGPU mode targets: {gpu.resolve_dgpu_vendor(cfg.dgpu_vendor)}")
    for mode in instances.GPU_MODES:
        env = gpu.env_for_mode(mode, cfg.dgpu_vendor)
        print(f"  {mode:5} " + (" ".join(f"{k}={v!r}" for k, v in env.items()) or "(no variables)"))


def cmd_gui(args, cfg):
    try:
        from .gui.app import run
    except ImportError as exc:
        msg = str(exc)
        if ".so" in msg:
            # PySide6 is there but Qt can't load a system library (minimal installs, containers).
            lib = msg.split(":", 1)[0].strip()
            raise LauncherError(
                f"The GUI can't start: the system library {lib} is missing. Install your distribution's "
                f"package that provides it (desktop systems normally have it; e.g. "
                f"`apt-file search {lib}`, `dnf provides '*/{lib}'`, `pacman -F {lib}`).") from exc
        raise LauncherError(f"The GUI needs PySide6: pip install PySide6-Essentials ({exc})") from exc
    return run()


# --------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="obs-launcher", description="Isolated, portable OBS Studio instances.")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("gui", help="open the desktop app").set_defaults(fn=cmd_gui)
    sub.add_parser("info", help="paths, container runtime, GPU detection").set_defaults(fn=cmd_info)

    # instance
    ip = sub.add_parser("instance", aliases=["i"], help="manage instances").add_subparsers(dest="sub", required=True)
    x = ip.add_parser("list", aliases=["ls"]); x.add_argument("--json", action="store_true"); x.set_defaults(fn=cmd_instance_list)

    x = ip.add_parser("create", help="create an instance")
    x.add_argument("name")
    x.add_argument("--id")
    x.add_argument("--version", help="OBS version, tag, or GitHub URL")
    x.add_argument("--system", action="store_true", help="use the host's OBS (system_obs_path)")
    x.add_argument("--no-browser", action="store_true")
    x.add_argument("--gpu", choices=instances.GPU_MODES, default="auto")
    x.add_argument("--args", help="extra OBS launch args, e.g. \"--verbose --startrecording\"")
    x.add_argument("--env", action="append", metavar="KEY=VALUE")
    x.add_argument("--install", action="store_true", help="install the runtime now if missing")
    x.add_argument("--blank", action="store_true", help="don't apply the saved default settings")
    x.set_defaults(fn=cmd_instance_create)

    x = ip.add_parser("check", help="find recording folders / scene files that don't exist on this machine")
    x.add_argument("id")
    x.add_argument("--fix", action="store_true", help="apply the proposed fixes")
    x.add_argument("--map", action="append", metavar="OLD=NEW", help="remember a folder mapping, e.g. /home/old=/home/me")
    x.add_argument("--output-dir", help="recording folder to use instead of the proposal")
    x.add_argument("--show-ignored", action="store_true")
    x.set_defaults(fn=cmd_instance_check)

    x = ip.add_parser("set-default", help="save this instance's OBS settings (not scenes/profiles) as the default for new instances")
    x.add_argument("id"); x.set_defaults(fn=cmd_defaults_set)

    x = ip.add_parser("show"); x.add_argument("id"); x.set_defaults(fn=cmd_instance_show)

    x = ip.add_parser("set", help="edit settings (gpu/args take effect next launch)")
    x.add_argument("id")
    x.add_argument("--name")
    x.add_argument("--version")
    bg = x.add_mutually_exclusive_group()
    bg.add_argument("--browser", dest="browser", action="store_true", default=None)
    bg.add_argument("--no-browser", dest="browser", action="store_false")
    x.add_argument("--system", action="store_true")
    x.add_argument("--gpu", choices=instances.GPU_MODES)
    x.add_argument("--args", help="replace launch args (\"\" clears)")
    x.add_argument("--env", action="append", metavar="KEY=VALUE")
    x.add_argument("--unset-env", action="append", metavar="KEY")
    x.add_argument("--install", action="store_true", help="install a missing runtime, then switch")
    x.add_argument("--tiers", help="restrict acquisition tiers, e.g. 1,2")
    x.set_defaults(fn=cmd_instance_set)

    x = ip.add_parser("clone")
    x.add_argument("src"); x.add_argument("name"); x.add_argument("--id")
    x.add_argument("--keep-port", action="store_true", help="don't increment the obs-websocket port")
    x.set_defaults(fn=cmd_instance_clone)

    x = ip.add_parser("delete", aliases=["rm"]); x.add_argument("id"); x.add_argument("-y", "--yes", action="store_true"); x.set_defaults(fn=cmd_instance_delete)
    x = ip.add_parser("plugins", help="open the plugins folder"); x.add_argument("id"); x.add_argument("--print-only", action="store_true"); x.set_defaults(fn=cmd_instance_plugins)

    x = ip.add_parser("launch", aliases=["run"])
    x.add_argument("id")
    x.add_argument("--wait", action="store_true", help="block until OBS exits")
    x.add_argument("extra", nargs=argparse.REMAINDER, help="extra args after --")
    x.set_defaults(fn=cmd_instance_launch)

    x = ip.add_parser("stop"); x.add_argument("id"); x.add_argument("--force", action="store_true"); x.set_defaults(fn=cmd_instance_stop)
    x = ip.add_parser("logs"); x.add_argument("id"); x.add_argument("--obs", action="store_true", help="OBS's own log instead of captured stdout"); x.add_argument("--path", action="store_true"); x.set_defaults(fn=cmd_instance_logs)

    # version
    vp = sub.add_parser("version", aliases=["v"], help="manage OBS runtimes").add_subparsers(dest="sub", required=True)
    vp.add_parser("list", aliases=["ls"]).set_defaults(fn=cmd_version_list)
    vp.add_parser("available", help="versions in the Tier 1 manifest").set_defaults(fn=cmd_version_available)

    x = vp.add_parser("install", help="install via the 3-tier waterfall")
    x.add_argument("spec", help="33.0.1, a GitHub release/tree/commit/PR URL, owner/repo@ref, or a sha")
    x.add_argument("--no-browser", action="store_true")
    x.add_argument("--tiers", help="restrict tiers, e.g. 1 or 1,2")
    x.add_argument("--force", action="store_true", help="reinstall even if present")
    x.set_defaults(fn=cmd_version_install)

    x = vp.add_parser("build", help="Tier 3 source build only")
    x.add_argument("source"); x.add_argument("--no-browser", action="store_true"); x.add_argument("--force", action="store_true")
    x.set_defaults(fn=cmd_version_build)

    x = vp.add_parser("import", help="register a local AppImage")
    x.add_argument("appimage"); x.add_argument("--version", required=True); x.add_argument("--no-browser", action="store_true")
    x.set_defaults(fn=cmd_version_import)

    x = vp.add_parser("remove", aliases=["rm"]); x.add_argument("key", help="e.g. 33.0.1-browser"); x.add_argument("--force", action="store_true"); x.set_defaults(fn=cmd_version_remove)

    pp = sub.add_parser("plugin", aliases=["p"], help="per-instance OBS plugins").add_subparsers(dest="sub", required=True)
    x = pp.add_parser("list", aliases=["ls"]); x.add_argument("id"); x.set_defaults(fn=cmd_plugin_list)
    x = pp.add_parser("add", help="install from a .deb, .zip, .tar.* or .so (packages inside archives are found too)")
    x.add_argument("id"); x.add_argument("file"); x.add_argument("--replace", action="store_true")
    x.set_defaults(fn=cmd_plugin_add)
    x = pp.add_parser("remove", aliases=["rm"]); x.add_argument("id"); x.add_argument("name")
    x.set_defaults(fn=cmd_plugin_remove)

    dp = sub.add_parser("defaults", help="default settings for new instances").add_subparsers(dest="sub", required=True)
    dp.add_parser("show").set_defaults(fn=cmd_defaults_show)
    dp.add_parser("clear").set_defaults(fn=cmd_defaults_clear)

    mp = sub.add_parser("manifest").add_subparsers(dest="sub", required=True)
    mp.add_parser("refresh").set_defaults(fn=cmd_manifest_refresh)
    return p


def _fold_args_option(argv: list[str]) -> list[str]:
    """Let `--args "--verbose --startrecording"` work: argparse would read the value as an option."""
    out, i = [], 0
    while i < len(argv):
        if argv[i] == "--" :
            out += argv[i:]
            break
        if argv[i] == "--args" and i + 1 < len(argv):
            out.append(f"--args={argv[i + 1]}")
            i += 2
            continue
        out.append(argv[i])
        i += 1
    return out


def _gui_available() -> bool:
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return False
    import importlib.util
    return importlib.util.find_spec("PySide6") is not None


def main(argv=None) -> int:
    argv = _fold_args_option(list(sys.argv[1:] if argv is None else argv))
    if not argv:
        # Bare `obs-launcher` (or double-clicking the AppImage): open the app when we can.
        if _gui_available():
            argv = ["gui"]
        else:
            build_parser().print_help()
            return 0
    args = build_parser().parse_args(argv)
    if getattr(args, "extra", None) and args.extra[:1] == ["--"]:
        args.extra = args.extra[1:]
    try:
        cfg = _cfg()
        rc = args.fn(args, cfg)
        return rc if isinstance(rc, int) else 0
    except LauncherError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
