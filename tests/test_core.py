"""Unit tests for the headless core. Run: python3 -m unittest discover -s tests"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


class TempHome(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(os.environ, {"OBS_LAUNCHER_HOME": self._tmp.name})
        self._env.start()
        from obs_launcher import paths
        paths.ensure_layout()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()


class SourceSpecTests(unittest.TestCase):
    def parse(self, s):
        from obs_launcher.source_spec import parse
        return parse(s)

    def test_release_tag(self):
        s = self.parse("33.0.1")
        self.assertEqual((s.kind, s.ref, s.label, s.official_release, s.major), ("tag", "33.0.1", "33.0.1", True, 33))
        self.assertEqual(s.fetch_ref, "refs/tags/33.0.1")

    def test_release_url(self):
        s = self.parse("https://github.com/obsproject/obs-studio/releases/tag/33.0.1")
        self.assertEqual((s.kind, s.label, s.official_release), ("tag", "33.0.1", True))

    def test_beta(self):
        s = self.parse("33.0.0-beta4")
        self.assertTrue(s.official_release)
        self.assertEqual(s.major, 33)

    def test_pr(self):
        s = self.parse("https://github.com/obsproject/obs-studio/pull/12345/files")
        self.assertEqual((s.kind, s.ref, s.label, s.fetch_ref), ("pr", "12345", "pr12345", "refs/pull/12345/head"))
        self.assertFalse(s.official_release)

    def test_fork_tree(self):
        s = self.parse("https://github.com/someone/obs-studio/tree/feature/x")
        self.assertEqual(s.repo_url, "https://github.com/someone/obs-studio.git")
        self.assertEqual((s.kind, s.ref, s.label), ("branch", "feature/x", "someone-feature-x"))

    def test_commit(self):
        s = self.parse("https://github.com/obsproject/obs-studio/commit/abcdef1234567890")
        self.assertEqual((s.kind, s.label), ("commit", "git-abcdef1234"))
        self.assertEqual(self.parse("abcdef1").kind, "commit")

    def test_shorthand(self):
        s = self.parse("someone/obs-studio@my-branch")
        self.assertEqual((s.kind, s.label), ("branch", "someone-my-branch"))

    def test_rejects_bare_repo(self):
        from obs_launcher.util import LauncherError
        with self.assertRaises(LauncherError):
            self.parse("https://github.com/obsproject/obs-studio")


class GpuTests(unittest.TestCase):
    def test_auto_is_empty(self):
        from obs_launcher.gpu import env_for_mode
        self.assertEqual(env_for_mode("auto"), {})

    def test_cpu_hides_hw_encoders_and_never_sets_dri_prime_zero(self):
        from obs_launcher.gpu import env_for_mode
        env = env_for_mode("cpu")
        self.assertEqual(env["LIBGL_ALWAYS_SOFTWARE"], "1")
        self.assertEqual(env["CUDA_VISIBLE_DEVICES"], "")
        self.assertEqual(env["LIBVA_DRIVER_NAME"], "dummy")
        self.assertNotEqual(env.get("DRI_PRIME"), "0")
        self.assertNotIn("GALLIUM_DRIVER", env)

    def test_igpu_uses_pci_tag(self):
        from obs_launcher import gpu
        fake = [gpu.Gpu("card0", "nvidia", False, "0000:01:00.0"), gpu.Gpu("card1", "intel", True, "0000:00:02.0")]
        with mock.patch.object(gpu, "detect_gpus", return_value=fake):
            env = gpu.env_for_mode("igpu")
        self.assertEqual(env["DRI_PRIME"], "pci-0000_00_02_0")
        self.assertEqual(env["CUDA_VISIBLE_DEVICES"], "")
        # must override a session-wide LIBVA_DRIVER_NAME=nvidia
        self.assertIn(env["LIBVA_DRIVER_NAME"], ("iHD", "i965"))

    def test_dgpu_vendor(self):
        from obs_launcher import gpu
        self.assertEqual(gpu.env_for_mode("dgpu", "amd"), {"DRI_PRIME": "1"})
        nv = gpu.env_for_mode("dgpu", "nvidia")
        self.assertEqual(nv["__NV_PRIME_RENDER_OFFLOAD"], "1")
        self.assertNotIn("__EGL_VENDOR_LIBRARY_FILENAMES", nv)


class ConfigTests(TempHome):
    def test_tier3_image(self):
        from obs_launcher.config import Config
        c = Config.load()
        self.assertEqual(c.tier3_image_for(28), "ubuntu:22.04")
        self.assertEqual(c.tier3_image_for(30), "ubuntu:22.04")
        self.assertEqual(c.tier3_image_for(31), "ubuntu:24.04")
        self.assertEqual(c.tier3_image_for(32), "ubuntu:24.04")
        self.assertEqual(c.tier3_image_for(33), "ubuntu:26.04")
        self.assertEqual(c.tier3_image_for(None), "ubuntu:26.04")


class InstanceTests(TempHome):
    def test_create_and_plan(self):
        from obs_launcher import instances, runner, versions
        from obs_launcher.config import Config
        from obs_launcher.util import LauncherError

        inst = instances.create("Main Broadcast", obs_version="33.0.1", gpu_mode="cpu", launch_args=["--verbose"])
        self.assertEqual(inst.id, "main-broadcast")
        self.assertTrue(inst.plugins_dir.is_dir())
        with self.assertRaises(LauncherError):
            runner.build_plan(inst, Config.load())  # runtime not installed

        appdir = Path(os.environ["OBS_LAUNCHER_HOME"]) / "stage" / "squashfs-root"
        appdir.mkdir(parents=True)
        (appdir / "AppRun").write_text("#!/bin/sh\n")
        versions.commit_appdir(appdir, versions.VersionMeta("33.0.1", "browser", "test"))
        plan = runner.build_plan(inst, Config.load(), ["--startrecording"])
        self.assertEqual(plan.argv[1:], ["--multi", "--verbose", "--startrecording"])
        self.assertEqual(plan.env["XDG_CONFIG_HOME"], str(inst.config_dir))
        self.assertEqual(plan.env["XDG_CACHE_HOME"], str(inst.cache_dir))
        self.assertEqual(plan.env["LIBGL_ALWAYS_SOFTWARE"], "1")

    def test_clone_bumps_ports_in_json_and_ini(self):
        from obs_launcher import instances
        a = instances.create("A")
        ws = a.obs_config_dir / "plugin_config" / "obs-websocket" / "config.json"
        ws.parent.mkdir(parents=True)
        ws.write_text(json.dumps({"server_port": 4455, "server_enabled": True}))
        (a.obs_config_dir / "user.ini").write_text("[General]\nX=1\n\n[OBSWebSocket]\nServerPort=4455\nServerEnabled=true\n")
        (a.cache_dir / "junk").write_text("x")

        b, change = instances.clone("a", "B")
        self.assertEqual(change, (4455, 4456))
        self.assertEqual(instances.get_ws_port(b), 4456)
        self.assertIn("ServerPort=4456", (b.obs_config_dir / "user.ini").read_text())
        self.assertIn("X=1", (b.obs_config_dir / "user.ini").read_text())
        self.assertFalse((b.cache_dir / "junk").exists())

        c, change = instances.clone("a", "C")
        self.assertEqual(change, (4455, 4457))  # 4456 is taken by B
        _, none = instances.clone("a", "D", bump_websocket_port=False)
        self.assertIsNone(none)


class ValidateRuntimeTests(unittest.TestCase):
    def test_lite_with_core_browser_is_rejected(self):
        from obs_launcher.versions import validate_runtime
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "AppRun").write_text("")
            core = root / "usr/lib/obs-modules/core"
            core.mkdir(parents=True)
            (core / "obs-browser.so").write_text("")
            self.assertTrue(validate_runtime(root, browser=False))
            self.assertTrue(validate_runtime(root, browser=True))  # no libcef either
            (core / "libcef.so").write_text("")
            self.assertEqual(validate_runtime(root, browser=True), [])


class ResolveSpecTests(TempHome):
    def test_installed_tier3_label_resolves_via_meta(self):
        from obs_launcher import acquire, versions
        appdir = Path(os.environ["OBS_LAUNCHER_HOME"]) / "stage" / "squashfs-root"
        appdir.mkdir(parents=True)
        (appdir / "AppRun").write_text("#!/bin/sh\n")
        versions.commit_appdir(appdir, versions.VersionMeta(
            "pr12345", "nobrowser", "tier3",
            source_url="https://github.com/obsproject/obs-studio/pull/12345"))
        self.assertEqual(acquire.label_for("pr12345"), "pr12345")
        spec = acquire.resolve_spec("pr12345")
        self.assertEqual((spec.kind, spec.ref, spec.label), ("pr", "12345", "pr12345"))
        self.assertEqual(acquire.label_for("33.0.1"), "33.0.1")


GLOBAL_INI = """[General]
MaxLogs=10
InstallGUID=abc123
BrowserHWAccel=false

[Video]
Renderer=OpenGL

[Locations]
Configuration={cfg}
SceneCollections={cfg}
Profiles={cfg}
"""

USER_INI = """[General]
ConfirmOnExit=false

[Basic]
Profile=Gaming
ProfileDir=Gaming
SceneCollection=Main
SceneCollectionFile=Main.json
ConfigOnNewProfile=true

[OBSWebSocket]
ServerPort=4455
"""


class DefaultsTests(TempHome):
    def make_source(self):
        from obs_launcher import instances
        src = instances.create("Source")
        d = src.obs_config_dir
        (d / "global.ini").write_text(GLOBAL_INI.format(cfg=src.config_dir))
        (d / "user.ini").write_text(USER_INI)
        (d / "basic" / "scenes").mkdir(parents=True)
        (d / "basic" / "scenes" / "Main.json").write_text("{}")
        (d / "basic" / "profiles" / "Gaming").mkdir(parents=True)
        (d / "basic" / "profiles" / "Gaming" / "basic.ini").write_text("[General]\nName=Gaming\n\n[Video]\nOutputCX=852\nOutputCY=480\n")
        (d / "basic" / "profiles" / "Gaming" / "recordEncoder.json").write_text("{}")
        (d / "basic" / "profiles" / "Other").mkdir(parents=True)
        (d / "basic" / "profiles" / "Other" / "basic.ini").write_text("[General]\nName=Other\n")
        (d / "plugin_config" / "obs-websocket").mkdir(parents=True)
        (d / "plugin_config" / "obs-websocket" / "config.json").write_text(json.dumps({"server_port": 4455}))
        (d / "plugin_config" / "obs-browser" / "Cache").mkdir(parents=True)
        (d / "plugin_config" / "obs-browser" / "Cache" / "big").write_text("x")
        return src

    def test_round_trip(self):
        from obs_launcher import defaults, instances
        self.assertIsNone(defaults.get())
        src = self.make_source()
        info = defaults.save_from(src)
        self.assertEqual(info.source_id, "source")

        new = instances.create("New", use_default=True)
        d = new.obs_config_dir
        g, u = (d / "global.ini").read_text(), (d / "user.ini").read_text()
        self.assertIn("BrowserHWAccel=false", g)
        self.assertNotIn("[Locations]", g)
        self.assertNotIn(str(src.config_dir), g)
        self.assertNotIn("InstallGUID", g)
        self.assertIn("ConfirmOnExit=false", u)
        self.assertIn("ConfigOnNewProfile=true", u)
        self.assertIn("ProfileDir=Gaming", u)            # active profile carried over
        self.assertNotIn("SceneCollection", u)
        self.assertIn("OutputCX=852", (d / "basic/profiles/Gaming/basic.ini").read_text())
        self.assertTrue((d / "basic/profiles/Gaming/recordEncoder.json").exists())
        self.assertFalse((d / "basic/profiles/Other").exists())    # only the active profile
        self.assertFalse((d / "basic/scenes").exists())            # never scenes
        self.assertFalse((d / "plugin_config" / "obs-browser").exists())  # no CEF cache
        # source still owns 4455, so the new instance moved
        self.assertEqual(instances.get_ws_port(new), 4456)

        blank = instances.create("Blank", use_default=False)
        self.assertFalse((blank.obs_config_dir / "global.ini").exists())

        self.assertTrue(defaults.clear())
        self.assertIsNone(defaults.get())
        plain = instances.create("Plain", use_default=True)  # no default -> nothing applied
        self.assertFalse((plain.obs_config_dir / "global.ini").exists())

    def test_keeps_port_when_free(self):
        from obs_launcher import defaults, instances
        src = self.make_source()
        defaults.save_from(src)
        instances.delete("source")
        new = instances.create("New", use_default=True)
        self.assertEqual(instances.get_ws_port(new), 4455)

    def test_clone_and_launch_repoint_locations(self):
        from obs_launcher import instances
        src = self.make_source()
        b, _ = instances.clone("source", "B")
        g = (b.obs_config_dir / "global.ini").read_text()
        self.assertIn(f"Configuration={b.config_dir.resolve()}", g)
        self.assertNotIn(str(src.config_dir), g)
        # a deliberately custom, existing location outside instances/ is left alone
        custom = Path(os.environ["OBS_LAUNCHER_HOME"]) / "elsewhere"
        custom.mkdir()
        (b.obs_config_dir / "global.ini").write_text(f"[Locations]\nProfiles={custom}\n")
        self.assertFalse(instances.fix_locations(b))


def _build_fake_module(dirpath: Path, name: str) -> Path:
    """A real x86-64 shared object exporting obs_module_load (needs a C compiler)."""
    import shutil, subprocess
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        raise unittest.SkipTest("no C compiler")
    src = dirpath / f"{name}.c"
    src.write_text("#include <stdio.h>\nint obs_module_load(void){puts(\"x\");return 1;}\n")  # real libc use, so DT_NEEDED survives --as-needed
    out = dirpath / f"{name}.so"
    subprocess.run([cc, "-shared", "-fPIC", "-o", str(out), str(src)], check=True)
    return out


def _make_deb(path: Path, files: dict, control: str):
    """Write a .deb (ar: debian-binary, control.tar.gz, data.tar.zst) without dpkg."""
    import io, tarfile
    def tar_bytes(entries, mode):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode=mode) as tf:
            for arc, data in entries.items():
                info = tarfile.TarInfo(arc); info.size = len(data); info.mode = 0o644
                tf.addfile(info, io.BytesIO(data))
        return buf.getvalue()
    members = [("debian-binary", b"2.0\n"),
               ("control.tar.gz", tar_bytes({"./control": control.encode()}, "w:gz")),
               ("data.tar.zst", tar_bytes(files, "w:zst")) if HAS_ZST else ("data.tar.xz", tar_bytes(files, "w:xz"))]
    with open(path, "wb") as fh:
        fh.write(b"!<arch>\n")
        for name, data in members:
            fh.write(f"{name:<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}`\n".encode())
            fh.write(data)
            if len(data) % 2:
                fh.write(b"\n")


HAS_ZST = "zst" in getattr(__import__("tarfile").TarFile, "OPEN_METH", {})


class PluginTests(TempHome):
    def setUp(self):
        super().setUp()
        from obs_launcher import instances
        self.inst = instances.create("Plug")
        self.work = Path(os.environ["OBS_LAUNCHER_HOME"]) / "work"
        self.work.mkdir()
        self.so = _build_fake_module(self.work, "fake-filter")
        self.so_bytes = self.so.read_bytes()

    def install_file(self, path):
        from obs_launcher import plugins
        with plugins.open_package(path) as pkg:
            self.assertEqual([c.name for c in pkg.candidates], ["fake-filter"], pkg.notes)
            return plugins.install(pkg, self.inst)

    def assert_layout(self, with_data=True):
        root = self.inst.plugins_dir / "fake-filter"
        self.assertEqual((root / "bin/64bit/fake-filter.so").read_bytes(), self.so_bytes)
        self.assertEqual((root / "data/locale/en-US.ini").exists(), with_data)

    def deb(self, name="fake.deb"):
        p = self.work / name
        _make_deb(p, {
            "./usr/lib/x86_64-linux-gnu/obs-plugins/fake-filter.so": self.so_bytes,
            "./usr/lib/x86_64-linux-gnu/libhelper.so.1": b"not elf",
            "./usr/share/obs/obs-plugins/fake-filter/locale/en-US.ini": b"Name=Fake\n",
        }, "Package: fake-filter\nVersion: 1.2.3\nArchitecture: amd64\n")
        return p

    def test_deb(self):
        done = self.install_file(self.deb())
        self.assert_layout()
        self.assertEqual(done[0].version, "1.2.3")

    def test_deb_inside_zip(self):
        import zipfile
        deb = self.deb()
        z = self.work / "release.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.write(deb, "fake-filter-1.2.3-x86_64-linux-gnu.deb")
            zf.writestr("README.txt", "hi")
        self.install_file(z)
        self.assert_layout()

    def test_native_zip_with_mismatched_folder(self):
        import zipfile
        z = self.work / "native.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("obs-fake/bin/64bit/fake-filter.so", self.so_bytes)
            zf.writestr("obs-fake/data/locale/en-US.ini", "Name=Fake\n")
        self.install_file(z)
        self.assert_layout()

    def test_tar_zst_system_layout_and_bare_so(self):
        import tarfile
        ext, mode = (".tar.zst", "w:zst") if HAS_ZST else (".tar.xz", "w:xz")
        t = self.work / f"fake{ext}"
        with tarfile.open(t, mode) as tf:
            tf.add(self.so, "lib/obs-plugins/fake-filter.so")
        self.install_file(t)
        self.assert_layout(with_data=False)
        self.install_file(self.so)  # a loose .so replaces it
        self.assert_layout(with_data=False)

    def test_windows_zip_is_explained(self):
        import zipfile
        from obs_launcher import plugins
        z = self.work / "win.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("obs-plugins/64bit/fake-filter.dll", "MZ")
        with plugins.open_package(z) as pkg:
            self.assertEqual(pkg.candidates, [])
            self.assertIn("Windows", pkg.notes[0])

    def test_list_remove_and_missing_libs(self):
        from obs_launcher import plugins
        self.install_file(self.deb())
        (self.inst.plugins_dir / "hand-made").mkdir()
        rows = {p.name: p for p in plugins.list_installed(self.inst)}
        self.assertTrue(rows["fake-filter"].managed)
        self.assertTrue(rows["hand-made"].broken_layout)
        self.assertEqual(plugins.missing_libraries(rows["fake-filter"].module, self.inst), [])
        self.assertIn("libc.so.6", plugins.elf_needed(rows["fake-filter"].module))
        plugins.remove(self.inst, "fake-filter")
        self.assertFalse((self.inst.plugins_dir / "fake-filter").exists())
        from obs_launcher.util import LauncherError
        with self.assertRaises(LauncherError):
            plugins.remove(self.inst, "../x")


class PathCheckTests(TempHome):
    def setUp(self):
        super().setUp()
        from obs_launcher import instances
        self.inst = instances.create("Imported")
        self.base = Path(os.environ["OBS_LAUNCHER_HOME"])
        d = self.inst.obs_config_dir
        # profile pointing at a folder that only existed on the old machine
        prof = d / "basic/profiles/Stream"
        prof.mkdir(parents=True)
        (prof / "basic.ini").write_text(
            "[General]\nName=Stream\n\n[SimpleOutput]\nFilePath=/home/OldUser/Videos\n\n"
            "[AdvOut]\nRecFilePath=/nonexistent/old/recordings\nFFFilePath=\n")
        # global.ini from a portable install at /mnt/old/obs-portable (OBS 31+)
        (d / "global.ini").write_text(
            "[General]\nMaxLogs=10\n\n[Locations]\nConfiguration=/mnt/old/obs-portable/config\n"
            "Profiles=/mnt/old/obs-portable/config\n")
        # assets: one next to the portable OBS, one in the old home, one gone, one device, one URL
        (self.inst.dir / "assets").mkdir()
        (self.inst.dir / "assets/logo.png").write_text("png")
        scenes = {"name": "Show", "sources": [
            {"name": "Logo", "id": "image_source", "settings": {"file": "/mnt/old/obs-portable/assets/logo.png"}},
            {"name": "Clip", "id": "ffmpeg_source", "settings": {"local_file": "/home/OldUser/clip.mp4"}},
            {"name": "Gone", "id": "image_source", "settings": {"file": "/somewhere/else/x.png"}},
            {"name": "Cam", "id": "v4l2_input", "settings": {"device_id": "/dev/video9"}},
            {"name": "Page", "id": "browser_source",
             "settings": {"url": "file:///mnt/old/obs-portable/assets/page%20one.html"}},
        ]}
        (self.inst.dir / "assets/page one.html").write_text("<p>")
        (d / "basic/scenes").mkdir(parents=True)
        self.scene_file = d / "basic/scenes/Show.json"
        self.scene_file.write_text(json.dumps(scenes))

    def test_scan_proposes_fixes(self):
        self._scan_checked()

    def _scan_checked(self):
        from obs_launcher import pathcheck
        fake_home = self.base / "home-me"
        (fake_home / "Videos").mkdir(parents=True)
        (fake_home / "clip.mp4").write_text("mp4")
        with mock.patch.object(Path, "home", return_value=fake_home), \
                mock.patch.object(pathcheck, "videos_dir", return_value=fake_home / "Videos"):
            r = pathcheck.scan(self.inst)
        by_old = {i.old: i for i in r.issues}
        self.assertEqual(set(by_old), {
            "/home/OldUser/Videos", "/nonexistent/old/recordings",
            "/mnt/old/obs-portable/assets/logo.png", "/home/OldUser/clip.mp4", "/somewhere/else/x.png",
            "/mnt/old/obs-portable/assets/page one.html"})                       # no /dev, no empty
        self.assertEqual(by_old["/home/OldUser/Videos"].proposed, str(fake_home / "Videos"))
        self.assertEqual(by_old["/nonexistent/old/recordings"].proposed, str(fake_home / "Videos"))  # fallback
        self.assertEqual(by_old["/mnt/old/obs-portable/assets/logo.png"].proposed, str(self.inst.dir / "assets/logo.png"))
        self.assertEqual(by_old["/home/OldUser/clip.mp4"].proposed, str(fake_home / "clip.mp4"))
        self.assertIsNone(by_old["/somewhere/else/x.png"].proposed)
        self.assertIn("/mnt/old/obs-portable", r.old_roots)
        self.assertEqual(by_old["/mnt/old/obs-portable/assets/logo.png"].where, "Scenes “Show” · Logo")
        return r

    def test_apply_and_ignore_and_mapping(self):
        from obs_launcher import instances, pathcheck
        r = self._scan_checked()
        n = pathcheck.apply(self.inst, [(i, i.proposed) for i in r.fixable])
        self.assertEqual(n, 5)
        data = json.loads(self.scene_file.read_text())
        self.assertEqual(data["sources"][0]["settings"]["file"], str(self.inst.dir / "assets/logo.png"))
        self.assertEqual(data["sources"][4]["settings"]["url"],
                         "file://" + str(self.inst.dir / "assets/page%20one.html"))
        self.assertTrue(list(self.scene_file.parent.glob("Show.json.before-pathfix-*")))
        ini = (self.inst.obs_config_dir / "basic/profiles/Stream/basic.ini").read_text()
        self.assertNotIn("/home/OldUser", ini)

        # a user mapping resolves the remaining file; ignoring hides it instead
        (self.base / "found").mkdir()
        (self.base / "found/x.png").write_text("png")
        pathcheck.add_mapping(self.inst, "/somewhere/else", str(self.base / "found"))
        left = pathcheck.scan(self.inst).issues
        self.assertEqual([(i.old, i.proposed) for i in left], [("/somewhere/else/x.png", str(self.base / "found/x.png"))])
        pathcheck.ignore(self.inst, ["/somewhere/else/x.png"])
        r2 = pathcheck.scan(self.inst)
        self.assertEqual((r2.issues, r2.ignored), ([], 1))

    def test_launch_repoint_remembers_original_locations(self):
        from obs_launcher import instances, pathcheck
        instances.fix_locations(self.inst)
        saved = json.loads(instances.imported_locations_file(self.inst).read_text())
        self.assertEqual(saved["Configuration"], "/mnt/old/obs-portable/config")
        # after the repoint the portable root is still known
        self.assertIn("/mnt/old/obs-portable", pathcheck.scan(self.inst).old_roots)


class ChildEnvTests(unittest.TestCase):
    def test_bundle_paths_and_launcher_vars_are_dropped(self):
        from obs_launcher.util import child_env
        env = child_env({
            "OBS_LAUNCHER_BUNDLE": "/tmp/.mount_obs-laXYZ",
            "SSL_CERT_FILE": "/tmp/.mount_obs-laXYZ/opt/certs.pem",
            "APPIMAGE": "/home/u/OBS-Launcher.AppImage", "APPDIR": "/tmp/.mount_obs-laXYZ",
            "VIRTUAL_ENV": "/x/.venv", "HOME": "/home/u", "WAYLAND_DISPLAY": "wayland-1",
        })
        self.assertEqual(env, {"HOME": "/home/u", "WAYLAND_DISPLAY": "wayland-1"})


if __name__ == "__main__":
    unittest.main()
