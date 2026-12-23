from __future__ import annotations

import importlib.util
import json
import plistlib
import re
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("argusai_release_build", REPO / "build.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


def options(monkeypatch, system="Linux", *extra, machine="x86_64", python_platform=None):
    monkeypatch.setattr(build.platform, "machine", lambda: machine)
    monkeypatch.setattr(build.sysconfig, "get_platform", lambda: python_platform or (
        "win-arm64" if machine.lower() in {"arm64", "aarch64"} else "win-amd64"
    ))
    return build.parse_args(list(extra), system=system)


def test_macos_bundle_declares_used_resources_and_preserves_identity(tmp_path):
    bundle = tmp_path / "ArgusAI.app"
    path = bundle / "Contents/Info.plist"
    path.parent.mkdir(parents=True)
    info = {"CFBundleIdentifier": "com.argusai.app", "CFBundleExecutable": "__main__", "CustomKey": True}
    path.write_bytes(plistlib.dumps(info))
    build.configure_macos_permissions(bundle)
    result = plistlib.loads(path.read_bytes())
    assert all(result[k] == v for k, v in info.items())
    for key in ("NSMicrophoneUsageDescription", "NSAppleEventsUsageDescription", "NSLocalNetworkUsageDescription", "NSDocumentsFolderUsageDescription", "NSDesktopFolderUsageDescription", "NSDownloadsFolderUsageDescription"):
        assert result[key].strip()
    assert "NSCameraUsageDescription" not in result
    entitlements = plistlib.loads((REPO / "scripts/macos/argusai.entitlements").read_bytes())
    assert entitlements["com.apple.security.device.audio-input"] is True
    assert entitlements["com.apple.security.automation.apple-events"] is True
    assert "com.apple.security.app-sandbox" not in entitlements


@pytest.mark.parametrize("system,mode,tag", [("Windows", "folder", "win-x64"), ("Darwin", "app", "macos-x64"), ("Linux", "folder", "linux-x64")])
def test_native_defaults(monkeypatch, system, mode, tag):
    args = options(monkeypatch, system)
    assert (args.mode, args.runtime_arch) == (mode, tag)
    flags = build.nuitka_args(args, win32_helper=Path("webview/platforms/win32.py"))
    assert "--include-package=websockets" in flags
    assert "--include-package=lark_oapi.core" in flags
    assert "--include-package=lark_oapi.ws" in flags
    assert "--include-package=qqbot_agent_sdk" in flags
    assert "--include-package=lark_oapi" not in flags
    assert "--nofollow-import-to=lark_oapi.api.*" in flags
    assert "--include-data-files=argusai/core/reverse/ghidra_scripts/*.py=argusai/core/reverse/ghidra_scripts/" in flags
    node = "node.exe" if system == "Windows" else "node"
    assert f"--noinclude-dlls=playwright/driver/{node}" in flags
    assert "--noinclude-data-files=argusai/webui/node_modules/*" in flags
    assert "--noinclude-data-files=argusai/webui/src/*" in flags
    assert not any(f"vendor/{name}" in flag for name in build.REMOVED_RUNTIMES for flag in flags if flag.startswith("--include"))
    if system == "Windows":
        assert "--windows-console-mode=hide" in flags
        assert "--disable-plugin=pywebview" in flags
        assert "--user-package-configuration-file=scripts/packaging/nuitka-package.config.yml" in flags
        assert f"--include-data-files={Path("webview/platforms/win32.py")}=webview/platforms/win32.py" in flags
        for module in ("winforms", "edgechromium", "webview2core", "mshtml"):
            assert f"--include-module=webview.platforms.{module}" in flags
    if system == "Darwin":
        assert "--disable-plugin=pywebview" not in flags
        assert not any("nuitka-package.config.yml" in flag for flag in flags)
        assert "--macos-create-app-bundle" in flags
        assert not any("include-data-dir=argusai/vendor" in flag for flag in flags)
        assert not any("include-raw-dir=argusai/vendor" in flag for flag in flags)
    else:
        assert "--include-raw-dir=argusai/vendor/sqlmap=argusai/vendor/sqlmap" in flags
        assert "--include-data-dir=argusai/vendor/sqlmap=argusai/vendor/sqlmap" not in flags
    linux_flags = {"--enable-plugin=gi", "--include-package=gi", "--include-package=cairo",
                   "--include-module=webview.platforms.gtk"}
    assert linux_flags.issubset(flags) if system == "Linux" else not linux_flags.intersection(flags)


@pytest.mark.parametrize("system,argv", [
    ("Linux", ["--dmg"]), ("Darwin", ["--nsis"]), ("Windows", ["--mode", "app"]),
    ("Darwin", ["--dmg", "--onefile"]), ("Darwin", ["--notarize"]),
    ("Linux", ["--jobs", "-1"]), ("Linux", ["--app-name", "../escape"]),
    ("Linux", ["--output-dir", "."]), ("Linux", ["--output-dir", "argusai/out"]),
    ("Linux", ["--output-dir", ".git/out"]), ("Linux", ["--arch", "arm64"]),
])
def test_invalid_builds_fail_before_side_effects(monkeypatch, system, argv):
    with pytest.raises(SystemExit):
        options(monkeypatch, system, *argv)


def test_compiler_controls(monkeypatch):
    args = options(monkeypatch, "Windows", "--onefile", "--jobs", "2", "--fast", "--console")
    flags = build.nuitka_args(args)
    assert "--onefile" in flags
    assert "--jobs=2" in flags
    assert "--onefile-no-compression" in flags
    assert "--windows-console-mode=force" in flags
    assert "--onefile-tempdir-spec={CACHE_DIR}/{COMPANY}/{PRODUCT}/{VERSION}" in flags


@pytest.mark.parametrize("system,machine,runtime", [
    ("Windows", "ARM64", "win-arm64"),
    ("Linux", "aarch64", "linux-arm64"),
])
def test_native_arm64_build_plan_uses_matching_abi(monkeypatch, system, machine, runtime):
    args = options(monkeypatch, system, "--arch", "arm64", machine=machine)
    assert args.target_arch == args.python_arch == "arm64"
    assert args.runtime_arch == runtime
    flags = build.nuitka_args(args)
    assert ("--msvc=latest" in flags) == (system == "Windows")
    runtime_flag = f"--include-data-files={build.WINDOWS_ARM_RUNTIME_CONFIG}={build.WINDOWS_ARM_RUNTIME_CONFIG}"
    assert (runtime_flag in flags) == (system == "Windows")
    assert "--mingw64" not in flags
    assert not any("innoextract/win-x64" in flag or "innoextract/linux-x64" in flag for flag in flags)


def test_windows_arm64_host_does_not_disguise_x64_python(monkeypatch):
    with pytest.raises(SystemExit):
        options(monkeypatch, "Windows", "--arch", "arm64", machine="ARM64", python_platform="win-amd64")
    args = options(monkeypatch, "Windows", machine="ARM64", python_platform="win-amd64")
    assert args.runtime_arch == "win-x64"
    assert args.python_arch == "x86_64"


def test_windows_32_bit_interpreter_is_rejected(monkeypatch):
    with pytest.raises(SystemExit):
        options(monkeypatch, "Windows", python_platform="win32")


@pytest.mark.parametrize("system", ["Windows", "Linux"])
def test_arm64_preparation_does_not_download_x64_vendor(monkeypatch, tmp_path, capsys, system):
    args = options(monkeypatch, system, "--skip-webui", machine="ARM64")
    args.output = tmp_path / "output"
    source = tmp_path / "source"
    monkeypatch.setattr(build, "ROOT", source)
    index = source / "argusai/webui/dist/index.html"
    index.parent.mkdir(parents=True)
    index.write_text("frontend fixture")
    from scripts import frontend_notices
    monkeypatch.setattr(frontend_notices, "check_notices", lambda path: None)
    monkeypatch.setattr(build, "prepare_legal", lambda args: None)
    monkeypatch.setattr(build, "check_linux_gui_backend", lambda: None)
    monkeypatch.setattr(build.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(build.shutil, "which", lambda name: f"/tools/{name}")
    monkeypatch.setattr(build, "run", lambda *a, **kw: pytest.fail("ARM64 downloaded an unsupported vendor archive"))
    helper = source / "webview/platforms/win32.py"
    helper.parent.mkdir(parents=True)
    helper.write_text("helper fixture")
    for name in build.WINDOWS_WEBVIEW_RESOURCES:
        resource = source / name
        resource.parent.mkdir(parents=True, exist_ok=True)
        resource.write_text("pywebview fixture")
    runtime_config = source / build.WINDOWS_ARM_RUNTIME_CONFIG
    runtime_config.parent.mkdir(parents=True, exist_ok=True)
    runtime_config.write_text('{"runtimeOptions": {}}')
    monkeypatch.setitem(build.sys.modules, "webview", SimpleNamespace(__file__=str(source / "webview/__init__.py")))
    result = build.prepare(args)
    assert result == (helper if system == "Windows" else None)
    assert args.output.is_dir()
    assert "no official portable ARM64 archive" in capsys.readouterr().out


def test_windows_arm64_preparation_requires_runtime_config(monkeypatch, tmp_path):
    args = options(monkeypatch, "Windows", machine="ARM64")
    monkeypatch.setattr(build, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="Windows ARM64 .NET runtime configuration"):
        build.prepare(args)


def test_windows_nsis_requirement_is_checked_before_compilation(monkeypatch, tmp_path):
    args = options(monkeypatch, "Windows", "--nsis", "--skip-webui")
    monkeypatch.setattr(build, "ROOT", tmp_path)
    monkeypatch.setattr(build.shutil, "which", lambda name: None)
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "program-files-x86"))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "program-files"))
    with pytest.raises(ValueError, match="Install NSIS 3"):
        build.prepare(args)


def populate_payload(path, args):
    for name in ["argusai/webui/dist/index.html", "argusai/webui/dist/THIRD_PARTY_NOTICES.txt", "argusai/vendor/sqlmap/sqlmap.py", *(f"argusai/gui/pet_assets/{name}" for name in build.PET_FILES), *(f"argusai/core/reverse/ghidra_scripts/{name}" for name in build.GHIDRA_SCRIPTS), *(f"argusai/legal/{name}" for name in build.LEGAL_FILES)]:
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("fixture")
    (path / "argusai/vendor/runners").mkdir(parents=True)
    if args.system == "Windows":
        (path / "WebView2Loader.dll").write_text("native loader fixture")
        for name in build.WINDOWS_WEBVIEW_RESOURCES:
            resource = path / name
            resource.parent.mkdir(parents=True, exist_ok=True)
            resource.write_text("pywebview fixture")
    elif args.system == "Linux":
        for name in build.LINUX_GTK_TYPELIBS:
            resource = path / "girepository" / f"{name}.typelib"
            resource.parent.mkdir(parents=True, exist_ok=True)
            resource.write_bytes(b"typelib fixture")
        for name in build.LINUX_GTK_NATIVE_MODULES:
            resource = path / f"{name}.so"
            resource.parent.mkdir(parents=True, exist_ok=True)
            resource.write_bytes(b"native extension fixture")


@pytest.mark.parametrize("suffix", [".so", ".cpython-312-aarch64-linux-gnu.so"])
def test_linux_payload_accepts_native_extension_abi_suffixes(monkeypatch, tmp_path, suffix):
    args = options(monkeypatch, "Linux")
    monkeypatch.setattr(build, "ROOT", tmp_path / "source")
    populate_payload(tmp_path, args)
    for module in build.LINUX_GTK_NATIVE_MODULES:
        source = tmp_path / f"{module}.so"
        source.rename(tmp_path / f"{module}{suffix}")
    build.verify_payload(tmp_path, args)


@pytest.mark.parametrize("resource", [
    *(f"{module}.so" for module in build.LINUX_GTK_NATIVE_MODULES),
    *(f"girepository/{name}.typelib" for name in build.LINUX_GTK_TYPELIBS),
])
@pytest.mark.parametrize("empty", [False, True])
def test_linux_payload_rejects_missing_gtk_bridge_or_typelib(monkeypatch, tmp_path, resource, empty):
    args = options(monkeypatch, "Linux")
    monkeypatch.setattr(build, "ROOT", tmp_path / "source")
    populate_payload(tmp_path, args)
    target = tmp_path / resource
    if empty:
        target.write_bytes(b"")
    else:
        target.unlink()
    with pytest.raises(ValueError, match=re.escape(resource.removesuffix(".so"))):
        build.verify_payload(tmp_path, args)


def test_linux_gui_preflight_checks_current_python_and_full_backend(monkeypatch):
    calls = []
    gi = SimpleNamespace(
        require_version=lambda name, version: calls.append((name, version)),
        require_foreign=lambda name: calls.append(("foreign", name)),
    )
    def load_module(name):
        calls.append(name)
        return gi if name == "gi" else object()
    monkeypatch.setattr(build.importlib, "import_module", load_module)
    build.check_linux_gui_backend()
    assert calls[:5] == ["gi", ("Gtk", "3.0"), ("WebKit2", "4.1"), ("Soup", "3.0"), ("foreign", "cairo")]
    assert {"gi._gi", "gi._gi_cairo", "cairo._cairo", "gi.repository.Gtk",
            "gi.repository.WebKit2", "gi.repository.Soup", "webview.platforms.gtk"}.issubset(calls)


@pytest.mark.parametrize("missing", ["gi", "gi._gi", "gi._gi_cairo", "cairo._cairo", "webview.platforms.gtk"])
def test_linux_gui_preflight_reports_missing_backend(monkeypatch, missing):
    gi = SimpleNamespace(require_version=lambda *_: None, require_foreign=lambda *_: None)
    def load_module(name):
        if name == missing:
            raise ImportError(f"No module named {name}")
        return gi if name == "gi" else object()
    monkeypatch.setattr(build.importlib, "import_module", load_module)
    with pytest.raises(ValueError, match="Linux GTK/WebKitGTK backend is unavailable") as exc:
        build.check_linux_gui_backend()
    assert build.sys.executable in str(exc.value)
    assert missing in str(exc.value)


def test_linux_preparation_checks_gui_before_legal_staging_or_compilation(monkeypatch, tmp_path):
    args = options(monkeypatch, "Linux", "--skip-webui")
    args.output = tmp_path / "output"
    monkeypatch.setattr(build, "ROOT", tmp_path)
    index = tmp_path / "argusai/webui/dist/index.html"
    index.parent.mkdir(parents=True)
    index.write_text("frontend fixture")
    from scripts import frontend_notices
    monkeypatch.setattr(frontend_notices, "check_notices", lambda _: None)
    monkeypatch.setattr(build.importlib.util, "find_spec", lambda _: object())
    monkeypatch.setattr(build.shutil, "which", lambda _: "/tools/patchelf")
    monkeypatch.setattr(build, "prepare_legal", lambda _: pytest.fail("backend failed after legal staging"))
    monkeypatch.setattr(build, "run", lambda *_a, **_k: pytest.fail("backend failed after subprocess"))
    def missing_backend():
        raise ValueError("Linux GTK backend missing")
    monkeypatch.setattr(build, "check_linux_gui_backend", missing_backend)
    with pytest.raises(ValueError, match="Linux GTK backend missing"):
        build.prepare(args)
    assert not args.output.exists()


def test_payload_rejects_missing_resources_and_bundled_runtime(monkeypatch, tmp_path):
    args = options(monkeypatch)
    monkeypatch.setattr(build, "ROOT", tmp_path / "source")
    with pytest.raises(ValueError, match="Missing packaged"):
        build.verify_payload(tmp_path, args)
    populate_payload(tmp_path, args)
    build.verify_payload(tmp_path, args)
    forbidden = tmp_path / "playwright/driver/node"
    forbidden.parent.mkdir(parents=True)
    forbidden.write_text("excluded binary")
    with pytest.raises(ValueError, match="excluded runtimes"):
        build.verify_payload(tmp_path, args)


def test_payload_requires_frontend_notices(monkeypatch, tmp_path):
    args = options(monkeypatch)
    monkeypatch.setattr(build, "ROOT", tmp_path / "source")
    populate_payload(tmp_path, args)
    (tmp_path / "argusai/webui/dist/THIRD_PARTY_NOTICES.txt").unlink()
    with pytest.raises(ValueError, match="THIRD_PARTY_NOTICES.txt"):
        build.verify_payload(tmp_path, args)


def test_windows_payload_requires_root_webview2_loader(monkeypatch, tmp_path):
    args = options(monkeypatch, "Windows")
    monkeypatch.setattr(build, "ROOT", tmp_path / "source")
    populate_payload(tmp_path, args)
    (tmp_path / "WebView2Loader.dll").unlink()
    with pytest.raises(ValueError, match="WebView2Loader.dll"):
        build.verify_payload(tmp_path, args)


@pytest.mark.parametrize("resource", build.WINDOWS_WEBVIEW_RESOURCES)
@pytest.mark.parametrize("empty", [False, True])
def test_windows_payload_requires_both_clr_sdk_pairs(monkeypatch, tmp_path, resource, empty):
    args = options(monkeypatch, "Windows")
    monkeypatch.setattr(build, "ROOT", tmp_path / "source")
    populate_payload(tmp_path, args)
    target = tmp_path / resource
    if empty:
        target.write_bytes(b"")
    else:
        target.unlink()
    with pytest.raises(ValueError, match=re.escape(resource)):
        build.verify_payload(tmp_path, args)


@pytest.mark.parametrize("resource", build.WINDOWS_WEBVIEW_RESOURCES)
@pytest.mark.parametrize("empty", [False, True])
def test_windows_preparation_rejects_incomplete_pywebview_sdk(monkeypatch, tmp_path, resource, empty):
    args = options(monkeypatch, "Windows", "--skip-webui", machine="ARM64")
    args.output = tmp_path / "output"
    source = tmp_path / "source"
    monkeypatch.setattr(build, "ROOT", source)
    index = source / "argusai/webui/dist/index.html"
    index.parent.mkdir(parents=True)
    index.write_text("frontend fixture")
    from scripts import frontend_notices
    monkeypatch.setattr(frontend_notices, "check_notices", lambda _path: None)
    monkeypatch.setattr(build, "prepare_legal", lambda _args: None)
    monkeypatch.setattr(build.importlib.util, "find_spec", lambda _name: object())
    monkeypatch.setattr(build.shutil, "which", lambda name: f"/tools/{name}")
    monkeypatch.setattr(build, "run", lambda *_args, **_kwargs: pytest.fail("unexpected subprocess"))
    helper = source / "webview/platforms/win32.py"
    helper.parent.mkdir(parents=True)
    helper.write_text("helper fixture")
    arm_config = source / build.WINDOWS_ARM_RUNTIME_CONFIG
    arm_config.parent.mkdir(parents=True, exist_ok=True)
    arm_config.write_text('{"runtimeOptions": {}}')
    for name in build.WINDOWS_WEBVIEW_RESOURCES:
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("SDK fixture")
    target = source / resource
    if empty:
        target.write_bytes(b"")
    else:
        target.unlink()
    monkeypatch.setitem(build.sys.modules, "webview", SimpleNamespace(__file__=str(source / "webview/__init__.py")))
    with pytest.raises(ValueError, match=re.escape(resource)):
        build.prepare(args)
    assert not args.output.exists()


@pytest.mark.parametrize("runtime,subdir", [("coreclr", ""), ("netfx", "net462")])
def test_real_pywebview_resolver_finds_matching_packaged_pair(monkeypatch, tmp_path, runtime, subdir):
    util = pytest.importorskip("webview.util")
    args = options(monkeypatch, "Windows")
    populate_payload(tmp_path, args)
    monkeypatch.setattr(util, "__file__", str(tmp_path / "webview/util.py"))
    monkeypatch.setattr(util.sys, "argv", [str(tmp_path / "ArgusAI.exe")])
    monkeypatch.setenv("PYTHONNET_RUNTIME", runtime)
    for name in ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll"):
        expected = tmp_path / "webview/lib" / subdir / name
        assert Path(util.interop_dll_path(name)) == expected
    if runtime == "netfx":
        # Flat CoreCLR SDK files must never mask a missing Framework pair.
        (tmp_path / "webview/lib/net462/Microsoft.Web.WebView2.Core.dll").unlink()
        with pytest.raises(FileNotFoundError, match="Microsoft.Web.WebView2.Core.dll"):
            util.interop_dll_path("Microsoft.Web.WebView2.Core.dll")


def test_payload_requires_gpl_and_dependency_notices(monkeypatch, tmp_path):
    args = options(monkeypatch)
    monkeypatch.setattr(build, "ROOT", tmp_path / "source")
    populate_payload(tmp_path, args)
    (tmp_path / "argusai/legal/python/manifest.json").unlink()
    with pytest.raises(ValueError, match="manifest.json"):
        build.verify_payload(tmp_path, args)


def test_windows_arm64_payload_requires_coreclr_runtime_config(monkeypatch, tmp_path):
    args = options(monkeypatch, "Windows", machine="ARM64")
    monkeypatch.setattr(build, "ROOT", tmp_path / "source")
    populate_payload(tmp_path, args)
    with pytest.raises(ValueError, match="windows-arm64.runtimeconfig.json"):
        build.verify_payload(tmp_path, args)
    runtime_config = tmp_path / build.WINDOWS_ARM_RUNTIME_CONFIG
    runtime_config.parent.mkdir(parents=True, exist_ok=True)
    runtime_config.write_text('{"runtimeOptions": {}}')
    build.verify_payload(tmp_path, args)


@pytest.mark.parametrize("mode", ["folder", "onefile"])
@pytest.mark.parametrize("machine,runtime", [("x86_64", "linux-x64"), ("aarch64", "linux-arm64")])
def test_linux_archive_and_onefile_cleanup(monkeypatch, tmp_path, mode, machine, runtime):
    args = options(monkeypatch, "Linux", "--mode", mode, machine=machine)
    args.output = tmp_path
    args.app_name = "ReleaseTool"
    monkeypatch.setattr(build, "ROOT", tmp_path / "source")
    dist = tmp_path / "__main__.dist"
    populate_payload(dist, args)
    binary = (tmp_path if mode == "onefile" else dist) / args.app_name
    binary.write_text("native executable fixture")
    binary.chmod(0o755)
    for suffix in (".build", ".onefile-build"):
        (tmp_path / ("__main__" + suffix)).mkdir()
    archive = build.finish(args)
    with tarfile.open(archive) as stream:
        members = stream.getnames()
        expected = f"{args.app_name}-{args.version}-{runtime}/{args.app_name}"
        assert expected in members
        assert stream.getmember(expected).mode & 0o111
        assert f"{args.app_name}-{args.version}-{runtime}/licenses/LICENSE" in members
        assert f"{args.app_name}-{args.version}-{runtime}/licenses/python/THIRD_PARTY_NOTICES.txt" in members
    if mode == "onefile":
        assert not dist.exists()
        assert not (tmp_path / "__main__.build").exists()
        assert binary.exists()
    else:
        assert (tmp_path / f"{args.app_name}.dist" / args.app_name).exists()


def test_cleanup_refuses_escape_and_symlink(tmp_path):
    outside = tmp_path / "source"
    outside.mkdir()
    output = tmp_path / "dist"
    output.mkdir()
    with pytest.raises(ValueError):
        build.remove_output(outside, output)
    assert outside.exists()


def test_dry_run_has_no_side_effects(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(build.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(build.platform, "system", lambda: "Linux")
    monkeypatch.setattr(build, "prepare", lambda args: pytest.fail("dry run prepared files"))
    monkeypatch.setattr(build, "run", lambda *args, **kwargs: pytest.fail("dry run ran a command"))
    output = tmp_path / "absent"
    assert build.main(["--dry-run", "--output-dir", str(output)]) == 0
    assert not output.exists()
    assert "Linux archive=True" in capsys.readouterr().out


def test_skipped_frontend_requires_existing_dist(monkeypatch, tmp_path):
    args = options(monkeypatch, "Linux", "--skip-webui")
    monkeypatch.setattr(build, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="webui/dist/index.html"):
        build.prepare(args)


def test_macos_signing_and_notarization_commands(monkeypatch, tmp_path):
    import json
    import subprocess

    args = options(
        monkeypatch, "Darwin",
        "--sign-identity", "Developer ID Application: Example",
        "--notarize", "--notary-profile", "test-profile",
        "--notary-keychain", "/tmp/ci-signing.keychain-db",
    )
    calls = []
    captured = []
    monkeypatch.setattr(build, "run", lambda command, **kwargs: calls.append([str(x) for x in command]))
    monkeypatch.setattr(build.time, "sleep", lambda _s: None)

    def fake_capture(command, **kwargs):
        cmd = [str(x) for x in command]
        captured.append(cmd)
        if cmd[0] == "codesign":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:3] == ["xcrun", "notarytool", "submit"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"id": "sub-1", "status": "In Progress"}), "")
        if cmd[:3] == ["xcrun", "notarytool", "info"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"id": "sub-1", "status": "Accepted"}), "")
        raise AssertionError(f"Unexpected capture command: {cmd}")

    monkeypatch.setattr(build, "run_capture", fake_capture)
    app = tmp_path / "ArgusAI.app"
    build.sign(app, args)
    build.notarize(app, args, poll_interval=0)
    assert "--options" in captured[0] and "runtime" in captured[0]
    assert "--entitlements" in captured[0]
    submit = next(command for command in captured if command[:3] == ["xcrun", "notarytool", "submit"])
    assert "test-profile" in submit and "--output-format" in submit and "--wait" not in submit
    assert "--keychain" in submit and "/tmp/ci-signing.keychain-db" in submit
    info = next(command for command in captured if command[:3] == ["xcrun", "notarytool", "info"])
    assert "sub-1" in info
    assert calls[-1] == ["xcrun", "stapler", "staple", str(app)]


def test_notarize_retries_transient_poll_error_without_resubmitting(monkeypatch, tmp_path):
    import json
    import subprocess

    args = options(
        monkeypatch, "Darwin",
        "--sign-identity", "Developer ID Application: Example",
        "--notarize", "--notary-profile", "test-profile",
        "--notary-keychain", "/tmp/ci-signing.keychain-db",
    )
    calls = []
    submits = 0
    infos = 0
    monkeypatch.setattr(build, "run", lambda command, **kwargs: calls.append([str(x) for x in command]))
    monkeypatch.setattr(build.time, "sleep", lambda _s: None)

    def fake_capture(command, **kwargs):
        nonlocal submits, infos
        cmd = [str(x) for x in command]
        if cmd[:3] == ["xcrun", "notarytool", "submit"]:
            submits += 1
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"id": "sub-2", "status": "In Progress"}), "")
        if cmd[:3] == ["xcrun", "notarytool", "info"]:
            infos += 1
            if infos == 1:
                return subprocess.CompletedProcess(
                    cmd, 1, "",
                    'Error: HTTPError(statusCode: nil, error: Error Domain=NSURLErrorDomain Code=-1009 "The Internet connection appears to be offline.")',
                )
            if infos == 2:
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"id": "sub-2", "status": "In Progress"}), "")
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"id": "sub-2", "status": "Accepted"}), "")
        raise AssertionError(f"Unexpected capture command: {cmd}")

    monkeypatch.setattr(build, "run_capture", fake_capture)
    app = tmp_path / "ArgusAI.app"
    build.notarize(app, args, poll_interval=0)
    assert submits == 1
    assert infos == 3
    assert calls[-1] == ["xcrun", "stapler", "staple", str(app)]


def test_notarize_fetches_log_on_invalid_submission(monkeypatch, tmp_path):
    import json
    import subprocess

    args = options(
        monkeypatch, "Darwin",
        "--sign-identity", "Developer ID Application: Example",
        "--notarize", "--notary-profile", "test-profile",
    )
    monkeypatch.setattr(build, "run", lambda command, **kwargs: None)
    monkeypatch.setattr(build.time, "sleep", lambda _s: None)
    logged = []

    def fake_capture(command, **kwargs):
        cmd = [str(x) for x in command]
        if cmd[:3] == ["xcrun", "notarytool", "submit"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"id": "sub-bad", "status": "In Progress"}), "")
        if cmd[:3] == ["xcrun", "notarytool", "info"]:
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"id": "sub-bad", "status": "Invalid"}), "")
        if cmd[:3] == ["xcrun", "notarytool", "log"]:
            logged.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, '{"issues":[{"message":"unsigned dylib"}]}', "")
        raise AssertionError(f"Unexpected capture command: {cmd}")

    monkeypatch.setattr(build, "run_capture", fake_capture)
    with pytest.raises(RuntimeError, match="unsigned dylib"):
        build.notarize(tmp_path / "ArgusAI.app", args, poll_interval=0)
    assert logged and "sub-bad" in logged[0]


def test_macos_app_copies_vendor_before_signing(monkeypatch, tmp_path):
    args = options(monkeypatch, "Darwin", "--dmg")
    args.output = tmp_path / "output"
    source = tmp_path / "source"
    monkeypatch.setattr(build, "ROOT", source)
    app = args.output / "__main__.app"
    resources = app / "Contents/Resources"
    populate_payload(resources, args)
    binary = app / "Contents/MacOS/__main__"
    binary.parent.mkdir(parents=True)
    binary.write_text("Mach-O fixture")
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": "__main__"}))
    for relative in ("runners/task.js", "sqlmap/sqlmap.py"):
        target = source / "argusai/vendor" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("retained vendor fixture")
    calls = []
    def sign_app(path, args):
        info = plistlib.loads((path / "Contents/Info.plist").read_bytes())
        assert info["NSMicrophoneUsageDescription"]
        assert info["NSAppleEventsUsageDescription"]
        assert info["NSLocalNetworkUsageDescription"]
        assert (path / "Contents/Resources/argusai/vendor/runners/task.js").is_file()
        assert (path / "Contents/Resources/argusai/vendor/sqlmap/sqlmap.py").read_text() == "retained vendor fixture"
        assert (path / "Contents/Resources/licenses/LICENSE").is_file()
        calls.append("signed")
    monkeypatch.setattr(build, "sign", sign_app)
    monkeypatch.setattr(build, "run", lambda command, **kwargs: calls.append([str(x) for x in command]))
    result = build.finish(args)
    assert result.name == f"ArgusAI-{args.version}-macos-x64.dmg"
    assert calls[1] == "signed"
    assert calls[-1][0:2] == ["bash", "scripts/macos/make_dmg.sh"]


def test_compile_failure_does_not_package_stale_output(monkeypatch, tmp_path):
    args = options(monkeypatch)
    args.output = tmp_path
    stale = tmp_path / "__main__.dist"
    stale.mkdir()
    (stale / "old").write_text("old output")
    monkeypatch.setattr(build, "parse_args", lambda argv: args)
    monkeypatch.setattr(build, "prepare", lambda args: None)
    def fail_compile(*a, **kw):
        assert not stale.exists()
        raise build.subprocess.CalledProcessError(1, "nuitka")
    monkeypatch.setattr(build, "run", fail_compile)
    monkeypatch.setattr(build, "finish", lambda args: pytest.fail("packaged a failed build"))
    assert build.main([]) == 1


@pytest.mark.parametrize("mode", ["folder", "onefile"])
@pytest.mark.parametrize("machine,arch", [("AMD64", "x86_64"), ("ARM64", "arm64")])
def test_nsis_defines_and_notice_encoding(monkeypatch, tmp_path, mode, machine, arch):
    args = options(monkeypatch, "Windows", "--mode", mode, machine=machine)
    args.output = tmp_path
    args.nsis_path = Path("makensis.exe")
    calls = []
    def fake_run(command, **kwargs):
        command = [str(value) for value in command]
        calls.append(command)
        if "/INPUTCHARSET" in command:
            for flag in command:
                if flag.startswith("/DNOTICE_"):
                    notice = Path(flag.split("=", 1)[1]).read_bytes()
                    assert notice.startswith(b"\xef\xbb\xbf")
                    assert b"GNU GENERAL PUBLIC LICENSE" in notice
                    assert b"Version 3, 29 June 2007" in notice
                if flag.startswith("/DOUT_FILE="):
                    Path(flag.split("=", 1)[1]).write_text("installer fixture")
    monkeypatch.setattr(build, "run", fake_run)
    installer = build.nsis(tmp_path / "payload", args)
    assert installer.exists()
    assert f"/DAPP_ARCH={arch}" in calls[-1]
    assert ("win-arm64" in installer.name) == (arch == "arm64")
    assert f"/DINSTALL_MODE={mode}" in calls[-1]
    assert any(flag.startswith("/DPAYLOAD_FILE=" if mode == "onefile" else "/DDIST_DIR=") for flag in calls[-1])
    assert calls[-1][1:3] == ["/INPUTCHARSET", "UTF8"]


def test_runtime_assets_and_version_stay_consistent():
    for name in build.REMOVED_RUNTIMES:
        assert not (REPO / "argusai/vendor" / name).exists()
    package = json.loads((REPO / "argusai/webui/package.json").read_text())
    assert package["version"] == build.version()
    for path in ("scripts/macos/argusai.entitlements", "scripts/macos/make_dmg.sh", "scripts/windows/argusai.nsi", "scripts/windows/launch-gui.vbs"):
        assert (REPO / path).is_file()

@pytest.mark.parametrize('system', ['Windows', 'Linux', 'Darwin'])
def test_shell_build_keeps_services_without_desktop(monkeypatch, system):
    args = options(monkeypatch, system, '--edition', 'shell')
    assert args.mode == 'folder' and args.console and args.skip_webui
    flags = build.nuitka_args(args)
    assert '--include-package=argusai' in flags
    assert '--include-package=qqbot_agent_sdk' in flags
    assert '--nofollow-import-to=webview' in flags
    for module in ('argusai.gui.macos_permission_card', 'argusai.gui.webview_permissions'):
        assert f'--nofollow-import-to={module}' in flags
    if system == 'Darwin':
        assert not any(flag.startswith('--macos-app-mode=') for flag in flags)
        for module in ('Foundation', 'AppKit', 'AVFoundation', 'UserNotifications'):
            assert f'--nofollow-import-to={module}' in flags
            desktop_flags = build.nuitka_args(options(monkeypatch, system))
            assert f'--nofollow-import-to={module}' not in desktop_flags
    assert not any(x.startswith(('--include-module=webview.', '--include-package=pythonnet', '--include-package=gi', '--include-data-dir=argusai/webui', '--include-data-dir=argusai/gui/pet_assets')) for x in flags)

@pytest.mark.parametrize('flag', ['--onefile', '--nsis', '--dmg'])
def test_shell_rejects_desktop_installers(monkeypatch, flag):
    with pytest.raises(SystemExit):
        options(monkeypatch, 'Windows', '--edition', 'shell', flag)


def test_macos_signing_happens_once_with_timestamp_retry(monkeypatch, tmp_path):
    args = options(monkeypatch, 'Darwin', '--dmg', '--sign-identity', 'Developer ID Application: Example')
    flags = build.nuitka_args(args)
    assert not any(f.startswith('--macos-sign-identity=') for f in flags)
    assert '--macos-sign-notarization' not in flags

    app = tmp_path / 'ArgusAI.app'
    app.mkdir()
    attempts = []
    verified = []

    def fake_capture(cmd, **kw):
        attempts.append(list(cmd))
        if len(attempts) == 1:
            return build.subprocess.CompletedProcess(
                cmd, 1, '', 'LICENSE: The timestamp service is not available.'
            )
        return build.subprocess.CompletedProcess(cmd, 0, '', '')

    monkeypatch.setattr(build, 'run_capture', fake_capture)
    monkeypatch.setattr(build, 'run', lambda cmd, **kw: verified.append([str(x) for x in cmd]))
    monkeypatch.setattr(build.time, 'sleep', lambda _: None)
    build.sign(app, args, max_attempts=3, retry_base_seconds=0.0)
    assert len(attempts) == 2
    assert verified == [['codesign', '--verify', '--deep', '--strict', str(app)]]

    # Permanent error must not retry.
    perm_attempts = []

    def fake_perm(cmd, **kw):
        perm_attempts.append(cmd)
        return build.subprocess.CompletedProcess(cmd, 1, '', 'error: The specified item could not be found in the keychain.')

    monkeypatch.setattr(build, 'run_capture', fake_perm)
    with pytest.raises(build.subprocess.CalledProcessError):
        build.sign(app, args, max_attempts=3, retry_base_seconds=0.0)
    assert len(perm_attempts) == 1


def test_gui_launch_enriches_minimal_posix_path(monkeypatch):
    import os
    import sys

    if sys.platform == 'win32':
        pytest.skip('POSIX-only PATH bootstrap')
    from argusai.gui import launch

    monkeypatch.setenv('PATH', '/usr/bin:/bin:/usr/sbin:/sbin')
    launch._ensure_gui_runtime_path()
    parts = os.environ['PATH'].split(os.pathsep)
    assert '/usr/bin' in parts
    assert any(p.endswith('/.local/bin') or p == '/opt/homebrew/bin' or p == '/usr/local/bin' for p in parts)
