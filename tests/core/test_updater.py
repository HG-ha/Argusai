import hashlib
import io
import json
import plistlib
import struct
import tarfile
import threading
import time
from pathlib import Path

import httpx
import pytest

from argusai.core.updater import (
    MANIFEST_URL, MAX_MANIFEST_BYTES, SUFFIXES, UpdateManager, _safe_extract_linux,
    runtime_platform, validate_manifest,
    _macos_launcher,
    _update_parent_pids,
)


def manifest(body=b"installer", version="0.1.4"):
    return {
        "schema_version": 1, "version": version, "published_at": "2026-10-30T14:19:49Z",
        "release_url": f"https://github.com/HG-ha/Argusai/releases/tag/v{version}",
        "notes": "# Update\n\n- New feature",
        "assets": {"win-x64": {
            "url": f"https://github.com/HG-ha/Argusai/releases/download/v{version}/ArgusAI-{version}-win-x64-setup.exe",
            "size": len(body), "sha256": hashlib.sha256(body).hexdigest(),
        }},
    }


def manager(tmp_path, payload=b"installer", handler=None, **kwargs):
    record = manifest(payload)
    calls = []
    def route(request):
        calls.append(str(request.url))
        if str(request.url) == MANIFEST_URL:
            return httpx.Response(200, json=record)
        return handler(request) if handler else httpx.Response(200, content=payload)
    client = httpx.Client(transport=httpx.MockTransport(route))
    executable = tmp_path / "installed/ArgusAI.exe"
    executable.parent.mkdir()
    executable.write_bytes(b"old executable")
    (executable.parent / "licenses").mkdir()
    (executable.parent / "licenses/LICENSE").write_text("GPL")
    (executable.parent / "Uninstall.exe").write_bytes(b"uninstaller")
    (executable.parent / "launch-gui.vbs").write_text("' fixture")
    mgr = UpdateManager(tmp_path / "updates", "0.1.3", client=client,
                        platform_key="win-x64", executable=executable, packaged=True, **kwargs)
    return mgr, record, calls


def wait_download(mgr):
    mgr._worker.join(timeout=3)
    assert not mgr._worker.is_alive()
    return mgr.status()


@pytest.mark.parametrize("name", ["__main__", "ArgusAI"])
def test_macos_uses_plist_executable_instead_of_bundle_name(tmp_path, name):
    bundle = tmp_path / "ArgusAI.app"
    binary = bundle / "Contents/MacOS" / name
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"application")
    (bundle / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": name}))
    assert _macos_launcher(bundle) == binary


@pytest.mark.parametrize("name", ["", "..", "../outside", "nested/program", "nested\\program"])
def test_macos_rejects_executable_names_outside_bundle(tmp_path, name):
    bundle = tmp_path / "ArgusAI.app"
    (bundle / "Contents").mkdir(parents=True)
    (bundle / "Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": name}))
    with pytest.raises(ValueError):
        _macos_launcher(bundle)


def test_packaged_onefile_uses_installed_bootstrap_not_cache(tmp_path, monkeypatch):
    from argusai.core.infra import runtime_exec

    outer = tmp_path / "installed/ArgusAI"
    outer.parent.mkdir()
    outer.write_bytes(b"onefile bootstrap")
    (outer.parent / "licenses").mkdir()
    for name in ("LICENSE", "SOURCE_CODE.txt"):
        (outer.parent / "licenses" / name).write_text("fixture")
    cached = tmp_path / "cache/python.bin"
    cached.parent.mkdir()
    cached.write_bytes(b"cached child")
    monkeypatch.setattr(runtime_exec.sys, "argv", [str(outer), "--gui"])
    monkeypatch.setattr(runtime_exec.sys, "executable", str(cached))
    mgr = UpdateManager(tmp_path / "updates", "0.1.3", platform_key="linux-x64", packaged=True)
    assert mgr.executable == outer.resolve()
    assert mgr.status()["install_mode"] == "automatic"


@pytest.mark.parametrize("parent", ["", "0", "-1", "1; echo injected", "12345678901234567890"])
def test_update_parent_ids_reject_invalid_onefile_environment(monkeypatch, parent):
    monkeypatch.setenv("NUITKA_ONEFILE_PARENT", parent)
    monkeypatch.setattr("argusai.core.updater.os.getpid", lambda: 123)
    assert _update_parent_pids() == (123,)


def test_update_waits_for_onefile_bootstrap_as_well_as_child(monkeypatch):
    monkeypatch.setattr("argusai.core.updater.os.getpid", lambda: 123)
    monkeypatch.setenv("NUITKA_ONEFILE_PARENT", "456")
    assert _update_parent_pids() == (123, 456)
    monkeypatch.setenv("NUITKA_ONEFILE_PARENT", "123")
    assert _update_parent_pids() == (123,)


def test_check_download_verify_prepare_and_restore(tmp_path):
    mgr, _, calls = manager(tmp_path)
    assert mgr.check()["status"] == "available"
    assert mgr.check()["status"] == "available"
    assert len(calls) == 1  # startup throttling
    mgr.start_download()
    assert wait_download(mgr)["status"] == "downloaded"
    assert not list(mgr.cache_dir.glob("*.part"))
    restored = UpdateManager(mgr.cache_dir, "0.1.3", platform_key="win-x64", packaged=True,
                             executable=mgr.executable)
    assert restored.status()["status"] == "downloaded"
    result = mgr.prepare_install()
    assert result["ok"]
    helper = Path(result["helper_path"]).read_text(encoding="utf-8-sig")
    elevated = next(mgr.cache_dir.glob("install-elevated-*.ps1")).read_text(encoding="utf-8-sig")
    assert "WaitForExit($remaining)" in helper
    assert "AddMilliseconds(120000)" in helper
    assert "-Verb RunAs" in helper
    assert "launch-gui.vbs" in helper
    assert "SHA256]::Create()" in elevated
    assert "Move-Item -LiteralPath $backup -Destination $target" in elevated
    assert "taskkill" not in helper + elevated
    assert mgr.installation_aborted()["status"] == "downloaded"


@pytest.mark.parametrize("field,value", [
    ("url", "https://github.com/other/Argusai/releases/download/v0.1.4/ArgusAI-0.1.4-win-x64-setup.exe"),
    ("url", "http://github.com/HG-ha/Argusai/releases/download/v0.1.4/ArgusAI-0.1.4-win-x64-setup.exe"),
    ("url", "https://github.com/HG-ha/Argusai/releases/download/v0.1.4/ArgusAI-0.1.4-win-x64-setup.exe?x=1"),
    ("sha256", "bad"), ("size", True), ("size", -1),
])
def test_manifest_rejects_untrusted_assets(field, value):
    record = manifest()
    record["assets"]["win-x64"][field] = value
    with pytest.raises(ValueError):
        validate_manifest(record)


@pytest.mark.parametrize("version", ["0.1.3", "0.1.2"])
def test_does_not_offer_same_or_older_version(tmp_path, version):
    mgr, record, _ = manager(tmp_path)
    record.clear()
    record.update(manifest(version=version))
    assert mgr.check()["status"] == "up_to_date"
    assert mgr.start_download()["status"] == "up_to_date"


def test_corrupt_download_never_ready_and_leaves_no_partial(tmp_path):
    mgr, _, _ = manager(tmp_path, handler=lambda r: httpx.Response(200, content=b"wrong hash"))
    mgr.check()
    mgr.start_download()
    assert wait_download(mgr)["status"] == "error"
    assert not list(mgr.cache_dir.glob("*.part"))
    assert not list(mgr.cache_dir.glob("*.exe"))


def test_changed_package_cannot_install_and_keeps_ready_for_retry(tmp_path):
    mgr, _, _ = manager(tmp_path)
    mgr.check()
    mgr.start_download()
    wait_download(mgr)
    mgr._package.write_bytes(b"corrupted")
    result = mgr.prepare_install()
    assert not result["ok"]
    assert mgr.status()["status"] == "downloaded"
    assert not list(mgr.cache_dir.glob("*.ps1"))


def test_redirect_rejects_arbitrary_hosts(tmp_path):
    mgr, _, calls = manager(tmp_path, handler=lambda r: httpx.Response(302, headers={"location": "https://evil.invalid/package"}))
    mgr.check()
    mgr.start_download()
    assert wait_download(mgr)["status"] == "error"
    assert not any("evil.invalid" in url for url in calls)


def test_github_release_cdn_redirect_supported(tmp_path):
    def response(request):
        if request.url.host == "github.com":
            return httpx.Response(302, headers={"location": "https://release-assets.githubusercontent.com/signed?token=public"})
        return httpx.Response(200, content=b"installer")
    mgr, _, _ = manager(tmp_path, handler=response)
    mgr.check()
    mgr.start_download()
    assert wait_download(mgr)["status"] == "downloaded"


def test_source_install_never_downloads_or_overwrites(tmp_path):
    mgr, _, calls = manager(tmp_path)
    mgr.packaged = False
    mgr.check()
    assert mgr.start_download()["status"] == "available"
    assert len(calls) == 1
    assert not mgr.prepare_install()["ok"]


def test_data_inside_install_blocks_automatic_replacement(tmp_path):
    mgr, _, _ = manager(tmp_path, protected_paths=[tmp_path / "installed/data"])
    mgr.check()
    mgr.start_download()
    wait_download(mgr)
    assert not mgr.prepare_install()["ok"]
    assert mgr.status()["status"] == "downloaded"
    assert mgr.status()["install_mode"] == "manual"


def test_manifest_size_bounded(tmp_path):
    mgr, _, _ = manager(tmp_path)
    mgr._client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b" " * (MAX_MANIFEST_BYTES + 1))))
    assert mgr.check()["status"] == "error"
    assert "too large" in mgr.status()["error"]


def test_first_startup_check_is_not_throttled_by_short_system_uptime(tmp_path, monkeypatch):
    mgr, _, calls = manager(tmp_path)
    monkeypatch.setattr("argusai.core.updater.time.monotonic", lambda: 100.0)
    assert mgr.check()["status"] == "available"
    assert len(calls) == 1


def test_windows_architecture_matches_native_installer_architecture(tmp_path):
    path = tmp_path / "ArgusAI.exe"
    pe = bytearray(512)
    pe[:2] = b"MZ"
    struct.pack_into("<I", pe, 0x3C, 128)
    pe[128:132] = b"PE\0\0"
    struct.pack_into("<H", pe, 132, 0x8664)
    path.write_bytes(pe)
    assert runtime_platform("Windows", "arm64", path) == "win-arm64"
    struct.pack_into("<H", pe, 132, 0xAA64)
    path.write_bytes(pe)
    assert runtime_platform("Windows", "AMD64", path) == "win-x64"


@pytest.mark.parametrize("name,link", [("../escape", None), ("/absolute", None),
                                      ("ArgusAI-0.1.4-linux-x64/link", "../../escape")])
def test_linux_archive_rejects_traversal_and_escaping_links(tmp_path, name, link):
    archive = tmp_path / "ArgusAI-0.1.4-linux-x64.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        info = tarfile.TarInfo(name)
        if link:
            info.type, info.linkname = tarfile.SYMTYPE, link
            tar.addfile(info)
        else:
            info.size = 1
            tar.addfile(info, io.BytesIO(b"x"))
    with pytest.raises((ValueError, tarfile.FilterError)):
        _safe_extract_linux(archive, tmp_path / "stage", "0.1.4")
    assert not (tmp_path / "escape").exists()


def test_portable_executable_parent_is_never_replaced(tmp_path):
    mgr, _, _ = manager(tmp_path)
    (mgr.executable.parent / "Uninstall.exe").unlink()
    (mgr.executable.parent / "personal.txt").write_text("do not move")
    mgr.check()
    mgr.start_download()
    wait_download(mgr)
    assert not mgr.prepare_install()["ok"]
    assert mgr.status()["install_mode"] == "manual"
    assert (mgr.executable.parent / "personal.txt").read_text() == "do not move"


@pytest.mark.parametrize("report,expect_error", [
    ({"ok": False, "version": "0.1.4", "current_version": "0.1.3", "error": "Installer failed; previous version restored"}, True),
    ({"ok": False, "version": "0.1.2", "current_version": "0.1.3", "error": "Old report"}, False),
    ({"ok": False, "version": "0.1.4", "current_version": "0.1.2", "error": "Old report"}, False),
    ({"ok": True, "version": "0.1.4", "current_version": "0.1.3", "error": "Ignore on success"}, False),
    ({"ok": False, "version": "0.1.4", "current_version": "0.1.3", "error": {"execute": "never"}}, False),
    (["not", "an", "object"], False),
])
def test_previous_install_result_is_bounded_typed_and_bound_to_versions(tmp_path, report, expect_error):
    mgr, _, _ = manager(tmp_path)
    mgr.check()
    mgr.start_download()
    wait_download(mgr)
    (mgr.cache_dir / "install-result.json").write_text(json.dumps(report), encoding="utf-8-sig")
    restored = UpdateManager(mgr.cache_dir, "0.1.3", platform_key="win-x64", packaged=True,
                             executable=mgr.executable)
    assert restored.status()["status"] == "downloaded"
    assert (restored.status()["error_code"] == "install_failed") == expect_error
    if expect_error:
        assert restored.status()["error"] == report["error"]
    upgraded = UpdateManager(mgr.cache_dir, "0.1.4", platform_key="win-x64", packaged=True,
                            executable=mgr.executable)
    assert upgraded.status()["error"] == ""


def test_oversized_install_report_is_ignored(tmp_path):
    mgr, _, _ = manager(tmp_path)
    mgr.check()
    mgr.start_download()
    wait_download(mgr)
    (mgr.cache_dir / "install-result.json").write_text(" " * 16385)
    restored = UpdateManager(mgr.cache_dir, "0.1.3", platform_key="win-x64", packaged=True,
                             executable=mgr.executable)
    assert restored.status()["status"] == "downloaded"
    assert restored.status()["error"] == ""


def test_successful_upgrade_cleans_known_installed_cache_files_only(tmp_path):
    mgr, _, _ = manager(tmp_path)
    mgr.check()
    mgr.start_download()
    wait_download(mgr)
    assert mgr.prepare_install()["ok"]
    cache = mgr.cache_dir
    removable = [cache / "verified-update.json"]
    for version in ("0.1.2", "0.1.4"):
        names = [f"ArgusAI-{version}-{suffix}" for suffix in SUFFIXES.values()]
        names += [f"install-{version}.ps1", f"install-elevated-{version}.ps1", f"install-{version}.sh"]
        for name in names:
            path = cache / name
            if not path.exists():
                path.write_text("owned updater fixture")
            removable.append(path)
    retained_names = [
        "ArgusAI-0.1.5-win-x64-setup.exe", "install-0.1.5.ps1", "install-elevated-0.1.5.ps1",
        "personal.txt", "personal.json", "install.log", "install-result.json", "download-abandoned.part",
        "verified-update.json.tmp", "ArgusAI-0.1.4-not-a-release.exe", "install-elevated-0.1.4.sh",
        "install-00.1.4.ps1", "ArgusAI-0.1.4-win-x64-setup.exe.sha256",
    ]
    for name in retained_names:
        (cache / name).write_text("retain")
    nested = cache / "nested"
    nested.mkdir()
    (nested / "ArgusAI-0.1.4-win-x64-setup.exe").write_text("do not recurse")
    directory = cache / "ArgusAI-0.1.1-linux-x64.tar.gz"
    directory.mkdir()
    (directory / "personal.txt").write_text("not a package file")
    installed_contents = mgr.executable.read_bytes()
    upgraded = UpdateManager(cache, "0.1.4", platform_key="win-x64", packaged=True, executable=mgr.executable)
    assert upgraded.status()["status"] == "idle"
    assert not any(path.exists() for path in removable)
    assert all((cache / name).read_text() == "retain" for name in retained_names)
    assert (nested / "ArgusAI-0.1.4-win-x64-setup.exe").read_text() == "do not recurse"
    assert (directory / "personal.txt").is_file()
    assert mgr.executable.read_bytes() == installed_contents


def test_just_updated_report_sets_notice_and_cleans_leftovers(tmp_path):
    install_dir = tmp_path / "Applications"
    app = install_dir / "ArgusAI.app"
    exe = app / "Contents/MacOS/ArgusAI"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"new-app")
    stale_backup = install_dir / "ArgusAI.app.previous-0.1.3-12345"
    stale_backup.mkdir()
    (stale_backup / "old").write_text("old")
    stale_stage = install_dir / ".argusai-update-deadbeef"
    stale_stage.mkdir()
    newer_backup = install_dir / "ArgusAI.app.previous-0.1.5-99999"
    newer_backup.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    report = cache / "install-result.json"
    report.write_text(json.dumps({"ok": True, "current_version": "0.1.3", "version": "0.1.4"}), encoding="utf-8")
    upgraded = UpdateManager(cache, "0.1.4", platform_key="macos-arm64", packaged=True, executable=exe)
    assert upgraded.status()["just_updated"] == {"from": "0.1.3", "to": "0.1.4"}
    assert not report.exists()
    assert not stale_backup.exists()
    assert not stale_stage.exists()
    assert newer_backup.exists()


def test_pending_failed_newer_update_is_kept_for_retry_during_cleanup(tmp_path):
    mgr, _, _ = manager(tmp_path)
    mgr.check()
    mgr.start_download()
    wait_download(mgr)
    assert mgr.prepare_install()["ok"]
    report = {"ok": False, "version": "0.1.4", "current_version": "0.1.3", "error": "retry fixture"}
    (mgr.cache_dir / "install-result.json").write_text(json.dumps(report), encoding="utf-8-sig")
    package = mgr._package
    restored = UpdateManager(mgr.cache_dir, "0.1.3", platform_key="win-x64", packaged=True, executable=mgr.executable)
    assert restored.status()["status"] == "downloaded"
    assert restored.status()["error_code"] == "install_failed"
    assert package.is_file()
    assert (mgr.cache_dir / "verified-update.json").is_file()
    assert (mgr.cache_dir / "install-0.1.4.ps1").is_file()
    assert (mgr.cache_dir / "install-elevated-0.1.4.ps1").is_file()


@pytest.mark.parametrize("operation", ["iterdir", "unlink"])
def test_cache_cleanup_permission_errors_never_block_startup(tmp_path, monkeypatch, operation):
    cache = tmp_path / "updates"
    cache.mkdir()
    old = cache / "ArgusAI-0.1.2-win-x64-setup.exe"
    old.write_text("old cache")
    current = cache / "install-0.1.4.ps1"
    current.write_text("old script")
    original = getattr(Path, operation)
    def denied(path, *args, **kwargs):
        if path == (cache if operation == "iterdir" else old):
            raise PermissionError("fixture denies cache cleanup")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, operation, denied)
    mgr = UpdateManager(cache, "0.1.4", platform_key="win-x64", packaged=True,
                        executable=tmp_path / "installed/ArgusAI.exe")
    assert mgr.status()["status"] == "idle"
    assert old.is_file()
    if operation == "unlink":
        assert not current.exists()  # one denied file does not abort the rest


def test_cache_cleanup_preserves_external_symlink_and_its_target(tmp_path):
    cache = tmp_path / "updates"
    cache.mkdir()
    external = tmp_path / "personal.txt"
    external.write_text("outside the cache")
    linked = cache / "ArgusAI-0.1.4-win-x64-setup.exe"
    try:
        linked.symlink_to(external)
    except OSError:
        pytest.skip("Creating symlinks requires Windows Developer Mode or privilege")
    UpdateManager(cache, "0.1.4", platform_key="win-x64", packaged=True,
                  executable=tmp_path / "installed/ArgusAI.exe")
    assert linked.is_symlink()
    assert external.read_text() == "outside the cache"


def test_cache_cleanup_preserves_external_hardlink_and_its_target(tmp_path):
    cache = tmp_path / "updates"
    cache.mkdir()
    external = tmp_path / "personal.txt"
    external.write_text("outside the cache")
    linked = cache / "ArgusAI-0.1.4-win-x64-setup.exe"
    linked.hardlink_to(external)
    UpdateManager(cache, "0.1.4", platform_key="win-x64", packaged=True,
                  executable=tmp_path / "installed/ArgusAI.exe")
    assert linked.is_file()
    assert external.read_text() == "outside the cache"


def test_cache_cleanup_skips_reparse_point_files(tmp_path, monkeypatch):
    from types import SimpleNamespace
    cache = tmp_path / "updates"
    cache.mkdir()
    candidate = cache / "ArgusAI-0.1.4-win-x64-setup.exe"
    candidate.write_text("fixture presented as a Windows reparse point")
    original = Path.lstat
    def reparse(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path == candidate:
            return SimpleNamespace(st_mode=info.st_mode, st_nlink=1, st_file_attributes=0x400)
        return info
    monkeypatch.setattr(Path, "lstat", reparse)
    mgr = UpdateManager(cache, "0.1.4", platform_key="win-x64", packaged=True,
                        executable=tmp_path / "installed/ArgusAI.exe")
    assert mgr.status()["status"] == "idle"
    assert candidate.is_file()


def test_unknown_or_invalid_ready_metadata_is_preserved(tmp_path):
    cache = tmp_path / "updates"
    cache.mkdir()
    ready = cache / "verified-update.json"
    ready.write_text('{"personal":true}')
    UpdateManager(cache, "0.1.4", platform_key="win-x64", packaged=True,
                  executable=tmp_path / "installed/ArgusAI.exe")
    assert ready.read_text() == '{"personal":true}'


def test_source_runtime_does_not_clean_packaged_update_cache(tmp_path):
    cache = tmp_path / "updates"
    cache.mkdir()
    package = cache / "ArgusAI-0.1.4-win-x64-setup.exe"
    package.write_text("pending packaged app update")
    UpdateManager(cache, "0.1.7", platform_key="win-x64", packaged=False)
    assert package.read_text() == "pending packaged app update"


def test_force_check_after_download_finds_newer_release(tmp_path):
    mgr, record, calls = manager(tmp_path)
    mgr.check()
    mgr.start_download()
    wait_download(mgr)
    record.clear()
    record.update(manifest(b"next installer", version="0.1.5"))
    assert mgr.check()["status"] == "downloaded"  # background check retains the ready package
    state = mgr.check(force=True)
    assert len(calls) == 3
    assert state["status"] == "available"
    assert state["version"] == "0.1.5"
    assert state["downloaded_bytes"] == 0
    assert mgr._package is None
    assert not (mgr.cache_dir / "verified-update.json").exists()
    assert not mgr.prepare_install()["ok"]


def test_force_check_of_same_release_keeps_verified_download(tmp_path):
    mgr, _, calls = manager(tmp_path)
    mgr.check()
    mgr.start_download()
    wait_download(mgr)
    package = mgr._package
    state = mgr.check(force=True)
    assert len(calls) == 3
    assert state["status"] == "downloaded"
    assert state["downloaded_bytes"] == state["total_bytes"]
    assert mgr._package == package
    assert mgr.prepare_install()["ok"]


def test_failed_force_check_keeps_ready_package_and_reports_error(tmp_path):
    mgr, _, _ = manager(tmp_path)
    mgr.check()
    mgr.start_download()
    wait_download(mgr)
    package, metadata = mgr._package, mgr._manifest
    def offline(request):
        raise httpx.ConnectError("offline", request=request)
    mgr._client = httpx.Client(transport=httpx.MockTransport(offline))
    state = mgr.check(force=True)
    assert state["status"] == "downloaded"
    assert state["version"] == "0.1.4"
    assert state["error_code"] == "check_failed"
    assert mgr._package == package
    assert mgr._manifest == metadata
    assert mgr.prepare_install()["ok"]


def test_download_failure_and_cancel_allow_retry(tmp_path):
    entered, release = threading.Event(), threading.Event()
    class Paused(httpx.SyncByteStream):
        def __iter__(self):
            entered.set()
            release.wait(2)
            yield b"installer"
    mgr, _, calls = manager(tmp_path, handler=lambda r: httpx.Response(200, stream=Paused()))
    mgr.check()
    mgr.start_download()
    assert entered.wait(2)
    mgr.start_download()  # does not create a second worker
    mgr.cancel_download()
    release.set()
    assert wait_download(mgr)["status"] == "available"
    assert len(calls) == 2
    assert not list(mgr.cache_dir.glob("*.part"))
    mgr._client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"installer")))
    mgr.start_download()
    assert wait_download(mgr)["status"] == "downloaded"


@pytest.mark.parametrize("diagnostic,failures,expected_calls", [
    (b"hdiutil: attach failed - Resource busy", 1, 2),
    (b"hdiutil: attach failed - Resource temporarily unavailable", 3, 4),
    (b"hdiutil: attach failed - Resource temporarily unavailable", 5, 6),
    (b"hdiutil: attach failed - Resource temporarily unavailable", 6, 6),
    (b"hdiutil: attach failed - no mountable file systems", 1, 1),
])
def test_hdiutil_retries_only_transient_errors_and_preserves_stderr(monkeypatch, diagnostic, failures, expected_calls):
    import subprocess
    from argusai.core.updater import _run_hdiutil

    calls = []
    sleeps = []
    def run(command, **kwargs):
        calls.append(command)
        assert kwargs["check"] and kwargs["capture_output"]
        assert 0 < kwargs["timeout"] <= 120
        if len(calls) <= failures:
            raise subprocess.CalledProcessError(1, command, stderr=diagnostic)
        return subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr("argusai.core.updater.subprocess.run", run)
    monkeypatch.setattr("argusai.core.updater.time.sleep", sleeps.append)
    monkeypatch.setattr("argusai.core.updater.time.monotonic", lambda: 0)
    if expected_calls <= failures:
        with pytest.raises(RuntimeError, match=diagnostic.decode()):
            _run_hdiutil(["attach", "-readonly", "fixture.dmg"], timeout=120)
    else:
        _run_hdiutil(["attach", "-readonly", "fixture.dmg"], timeout=120)
    assert len(calls) == expected_calls
    assert len(sleeps) == expected_calls - 1
    assert sleeps == [0.5, 1.0, 2.0, 4.0, 8.0][:expected_calls - 1]

def test_shell_cannot_download_or_install_desktop_update(tmp_path, monkeypatch):
    from argusai.core import host
    monkeypatch.setattr(host, 'BUILD_EDITION', 'shell')
    mgr, record, calls = manager(tmp_path)
    assert mgr.check(force=True)['version'] == record['version']
    assert mgr.status()['install_mode'] == 'manual'
    assert mgr.cache_dir.name == 'shell'
    assert mgr.start_download()['error_code'] == 'shell_package_unavailable'
    assert mgr.prepare_install()['error_code'] == 'shell_package_unavailable'
    assert calls == [MANIFEST_URL]
    assert mgr._worker is None


def test_shell_download_uses_only_shell_asset_and_restores(tmp_path, monkeypatch):
    from argusai.core import host
    monkeypatch.setattr(host, 'BUILD_EDITION', 'shell')
    mgr, record, calls = manager(tmp_path)
    asset = dict(record['assets']['win-x64'])
    asset['url'] = asset['url'].replace('win-x64-setup.exe', 'shell-win-x64.zip')
    record['shell_assets'] = {'win-x64': asset}
    assert mgr.check(force=True)['status'] == 'available'
    mgr.start_download()
    assert wait_download(mgr)['status'] == 'downloaded'
    assert calls[-1] == asset['url']
    assert mgr._package.name.endswith('shell-win-x64.zip')
    mgr._restore_ready()
    assert mgr.status()['status'] == 'downloaded'
    assert mgr.prepare_install()['status'] == 'unsupported'


def test_shell_manifest_rejects_desktop_asset():
    data = manifest()
    data['shell_assets'] = data['assets']
    with pytest.raises(ValueError):
        validate_manifest(data, edition='shell')
