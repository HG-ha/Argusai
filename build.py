#!/usr/bin/env python3
"""Build native ArgusAI releases on Windows, macOS and Linux.

Run with the project interpreter: uv run --group build python build.py --help.
No downloads, compilation or filesystem changes occur with --dry-run.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import platform
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import zipfile
import hashlib
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REMOVED_RUNTIMES = ("python-runtime", "node-runtime", "js-tools", "wabt")
GHIDRA_SCRIPTS = ("decompile_function.py", "disassemble_function.py", "list_functions.py")
WINDOWS_ARM_RUNTIME_CONFIG = "argusai/gui/windows-arm64.runtimeconfig.json"
WINDOWS_WEBVIEW_RESOURCES = (
    "webview/lib/Microsoft.Web.WebView2.Core.dll",
    "webview/lib/Microsoft.Web.WebView2.WinForms.dll",
    "webview/lib/net462/Microsoft.Web.WebView2.Core.dll",
    "webview/lib/net462/Microsoft.Web.WebView2.WinForms.dll",
    "webview/lib/pywebview-runtimeconfig.json",
)
LINUX_GTK_TYPELIBS = (
    "GLib-2.0", "GObject-2.0", "Gio-2.0", "Gdk-3.0", "Gtk-3.0",
    "JavaScriptCore-4.1", "WebKit2-4.1", "Soup-3.0",
)
LINUX_GTK_NATIVE_MODULES = ("gi/_gi", "gi/_gi_cairo", "cairo/_cairo")
LEGAL_FILES = ("LICENSE", "THIRD_PARTY_NOTICES.md", "SOURCE_CODE.txt",
               "python/THIRD_PARTY_NOTICES.txt", "python/manifest.json")
MACOS_USAGE_DESCRIPTIONS = {
    "NSMicrophoneUsageDescription": "ArgusAI records audio only when you start a voice message, then sends it to your configured speech or AI endpoint.",
    "NSAppleEventsUsageDescription": "ArgusAI uses AppleScript to control other applications when you request an automation task.",
    "NSLocalNetworkUsageDescription": "ArgusAI connects to local AI endpoints, authorized intranet targets and devices using your proxy.",
    "NSDesktopFolderUsageDescription": "ArgusAI accesses files on your Desktop when you select them or request a file task.",
    "NSDocumentsFolderUsageDescription": "ArgusAI accesses files in Documents when you select them or request a file task.",
    "NSDownloadsFolderUsageDescription": "ArgusAI reads selected downloads and saves task outputs when you request it.",
    "NSNetworkVolumesUsageDescription": "ArgusAI accesses files on network volumes when you select them or request a file task.",
    "NSRemovableVolumesUsageDescription": "ArgusAI accesses files on removable volumes when you select them or request a file task.",
}


def run(args: list[str | Path], *, cwd: Path = ROOT) -> None:
    command = [str(part) for part in args]
    print("+ " + shlex.join(command), flush=True)
    subprocess.run(command, cwd=cwd, check=True)


def version() -> str:
    source = (ROOT / "argusai/__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', source)
    if not match:
        raise ValueError("Cannot read argusai.__version__")
    return match[1]


def architecture(value: str) -> str:
    aliases = {"amd64": "x86_64", "x64": "x86_64", "aarch64": "arm64"}
    value = value.lower()
    value = aliases.get(value, value)
    if value not in {"x86_64", "arm64"}:
        raise ValueError(f"Unsupported architecture: {value}")
    return value


def parse_args(argv: list[str] | None = None, *, system: str | None = None) -> argparse.Namespace:
    system = system or platform.system()
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Examples (run on the target OS):
  uv run --group build python build.py --jobs 2
  uv run --group build python build.py --onefile --skip-webui
  uv run --group build python build.py --nsis             # Windows + NSIS 3
  uv run --group build python build.py --dmg              # macOS + Xcode CLT
  uv run --group build python build.py --dmg --sign-identity auto \\
      --notarize --notary-profile argusai-notary

Defaults: macOS app bundle; Windows/Linux standalone folder. Linux also
creates a versioned tar.gz. A C toolchain is required; Linux needs patchelf.
Windows ARM64 requires ARM64 Python and the Visual Studio ARM64 C++ tools;
Nuitka is forced to use MSVC for that target. Build ARM64 on an ARM64 runner.
Frontend dependencies are installed with npm ci unless --skip-webui is set.
Use --output-dir for a dedicated directory; known older build outputs there
are replaced. Running applications are never terminated automatically.
Apple Silicon -> Intel: prepare scripts/setup_macos_x64_venv.sh, then run
arch -x86_64 .venv-x64/bin/python build.py --arch x86_64 --dmg.
No Developer ID certificate is required for default ad-hoc macOS builds.
For notarization, first store credentials with xcrun notarytool store-credentials.
""")
    parser.add_argument("--edition", choices=("desktop", "shell"), default="desktop", help="Shell omits desktop windows and assets; retains all CLI services")
    parser.add_argument("--mode", type=str.lower, choices=("folder", "onefile", "app"))
    parser.add_argument("--onefile", action="store_true", help="Alias for --mode onefile")
    parser.add_argument("--output-dir", default="dist")
    parser.add_argument("--app-name", default="ArgusAI")
    parser.add_argument("--jobs", "-j", type=int, default=os.environ.get("ARGUSAI_BUILD_JOBS", "0"))
    parser.add_argument("--arch", choices=("native", "x86_64", "arm64"), default="native")
    parser.add_argument("--console", action="store_true")
    parser.add_argument("--skip-webui", action="store_true", help="Reuse webui/dist and verify its third-party notices against installed dependencies")
    parser.add_argument("--fast", action="store_true", help="Disable onefile compression for local iteration")
    parser.add_argument("--icon", type=Path)
    parser.add_argument("--nsis", action="store_true", help="Windows: create an installer")
    parser.add_argument("--nsis-path", type=Path)
    parser.add_argument("--dmg", action="store_true", help="macOS: create a drag-to-Applications DMG")
    parser.add_argument("--bundle-id", default="com.argusai.app")
    parser.add_argument("--sign-identity", default=os.environ.get("ARGUSAI_CODESIGN_IDENTITY", "-"))
    parser.add_argument("--notarize", action="store_true")
    parser.add_argument("--notary-profile", default=os.environ.get("ARGUSAI_NOTARY_PROFILE", ""))
    parser.add_argument("--notary-keychain", default=os.environ.get("ARGUSAI_NOTARY_KEYCHAIN", ""))
    parser.add_argument("--dry-run", action="store_true", help="Print the build plan without modifying files")
    args = parser.parse_args(argv)
    args.system = system
    if system not in {"Windows", "Darwin", "Linux"}:
        parser.error(f"Unsupported system: {system}")
    args.mode = "onefile" if args.onefile else args.mode or ("app" if system == "Darwin" and args.edition == "desktop" else "folder")
    if args.edition == "shell":
        if args.mode != "folder" or args.nsis or args.dmg or args.notarize:
            parser.error("Shell builds use portable folders; omit --onefile, --mode app, --nsis, --dmg and --notarize")
        args.console = True
        args.skip_webui = True
        if args.app_name == "ArgusAI":
            args.app_name = "ArgusAI-shell"
    if args.jobs < 0:
        parser.error("--jobs must be >= 0")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.app_name):
        parser.error("--app-name must be a filename using letters, numbers, dots, underscores or hyphens")
    if not args.output_dir.strip():
        parser.error("--output-dir cannot be empty")
    args.output = (ROOT / args.output_dir).resolve()
    # Cleanup is limited to known children of a dedicated output directory.
    if args.output.parent == args.output or ROOT.is_relative_to(args.output) or (args.output.is_relative_to(ROOT) and args.output.parts[len(ROOT.parts)] in {"argusai", "assets", "scripts", "tests", ".git", ".venv", ".github"}):
        parser.error("--output-dir must be a dedicated build directory")
    if args.nsis and system != "Windows":
        parser.error("--nsis requires Windows")
    if (args.dmg or args.notarize or args.mode == "app") and system != "Darwin":
        parser.error("App bundles, DMG and notarization require macOS")
    if args.dmg and args.mode != "app":
        parser.error("--dmg requires --mode app")
    if args.notarize and (args.sign_identity in {"", "-", "adhoc"} or not args.notary_profile):
        parser.error("--notarize requires --sign-identity and --notary-profile")
    if args.notarize and args.mode != "app":
        parser.error("--notarize requires --mode app (optionally with --dmg)")
    args.host_arch = architecture(platform.machine())
    args.python_arch = args.host_arch
    if system == "Windows":
        # machine() can describe the ARM64 host while Python runs under x64
        # emulation. Wheel/extension ABI follows the interpreter, not that host.
        python_platform = sysconfig.get_platform().lower()
        python_arch = {"win-amd64": "x86_64", "win-arm64": "arm64"}.get(python_platform)
        if python_arch is None:
            parser.error(f"Use a 64-bit Windows Python interpreter (win-amd64 or win-arm64), got {python_platform}")
        args.python_arch = python_arch
    args.target_arch = args.python_arch if args.arch == "native" else args.arch
    if args.target_arch != args.python_arch:
        parser.error("Use a Python interpreter and dependencies for the target architecture; on Apple Silicon run the x86_64 environment under Rosetta")
    label = {"Windows": "win", "Darwin": "macos", "Linux": "linux"}[system]
    args.runtime_arch = f"{label}-{'x64' if args.target_arch == 'x86_64' else 'arm64'}"
    args.version = version()
    return args


def resolve_identity(identity: str) -> str:
    if identity == "adhoc":
        return "-"
    if identity != "auto":
        return identity
    result = subprocess.check_output(["security", "find-identity", "-v", "-p", "codesigning"], text=True)
    identities = re.findall(r'"(Developer ID Application:[^"]+)"', result)
    if len(identities) != 1:
        raise ValueError("--sign-identity auto requires exactly one Developer ID Application certificate")
    return identities[0]


def resolve_nsis_compiler(args: argparse.Namespace) -> str:
    compiler = str(args.nsis_path) if args.nsis_path else shutil.which("makensis")
    if not compiler:
        for variable in ("ProgramFiles(x86)", "ProgramFiles"):
            candidate = Path(os.environ.get(variable, "C:/Program Files")) / "NSIS/makensis.exe"
            if candidate.is_file():
                compiler = str(candidate)
                break
    if not compiler:
        raise ValueError("Install NSIS 3 or pass --nsis-path")
    return compiler


def nuitka_args(args: argparse.Namespace, *, win32_helper: Path | None = None) -> list[str]:
    flags = [
        "--standalone", "--enable-plugin=anti-bloat", "--assume-yes-for-downloads",
        f"--output-dir={args.output}", "--company-name=ArgusAI", "--product-name=ArgusAI",
        f"--file-version={args.version}", f"--product-version={args.version}",
        "--include-package=argusai", "--include-package=websockets",
        "--include-package=lark_oapi.core", "--include-package=lark_oapi.ws",
        "--include-package=dingtalk_stream", "--include-package=qqbot_agent_sdk",
        "--include-package=segno", "--include-package=ddgs", "--include-package-data=certifi",
        "--include-data-files=argusai/core/reverse/ghidra_scripts/*.py=argusai/core/reverse/ghidra_scripts/",
        "--no-deployment-flag=excluded-module-usage",
    ]
    for package in ("argusai.vendor.sqlmap", "argusai.vendor.sqlmap.*", "lark_oapi.api", "lark_oapi.api.*"):
        flags.append(f"--nofollow-import-to={package}")
    data = ["argusai/gui/pet_assets", "argusai/webui/dist", "argusai/report/templates", "argusai/skills", "argusai/core/security/wordlists"]
    raw_data: list[str] = []
    flags.append(f"--include-data-dir=build/release-licenses/{args.runtime_arch}=argusai/legal")
    if args.mode != "app":
        data.append("argusai/vendor/runners")
        # sqlmap is intentionally launched from its vendored Python sources.
        # Nuitka's normal data-directory option excludes code files, which
        # silently drops sqlmap.py and the modules it imports. Raw directories
        # preserve that third-party tool exactly as shipped.
        raw_data.append("argusai/vendor/sqlmap")
        vendor = f"argusai/vendor/innoextract/{args.runtime_arch}"
        if (ROOT / vendor).is_dir():
            data.append(vendor)
            for binary in sorted((ROOT / vendor).iterdir()):
                if binary.is_file() and (binary.suffix == ".exe" or binary.name == "innoextract"):
                    relative = binary.relative_to(ROOT).as_posix()
                    flags.append(f"--include-data-files={relative}={relative}")
    flags += [f"--include-data-dir={path}={path}" for path in data]
    flags += [f"--include-raw-dir={path}={path}" for path in raw_data]
    for pattern in ("argusai/webui/node_modules/*", "argusai/webui/src/*", "*/__pycache__/*", "*.pyc"):
        flags.append(f"--noinclude-data-files={pattern}")
    node = "node.exe" if args.system == "Windows" else "node"
    flags.append(f"--noinclude-dlls=playwright/driver/{node}")
    if args.system == "Windows":
        flags += ["--include-package=clr_loader", "--include-package=pythonnet",
                  # pywebview selects WinForms dynamically. Nuitka cannot see
                  # that import chain. Nuitka 4.1.3's built-in pywebview
                  # plug-in also rejects the newer split webview2core module,
                  # so replace that stale platform allow-list with explicit
                  # Windows backend modules. Generic collection handles the
                  # CoreCLR pair; our config adds netfx's nested net462 pair
                  # and keeps the native WebView2Loader beside the executable.
                  "--disable-plugin=pywebview",
                  "--user-package-configuration-file=scripts/packaging/nuitka-package.config.yml",
                  "--include-module=webview.platforms.winforms",
                  "--include-module=webview.platforms.edgechromium",
                  "--include-module=webview.platforms.webview2core",
                  "--include-module=webview.platforms.mshtml",
                  f"--windows-console-mode={'force' if args.console else 'hide'}"]
        if args.target_arch == "arm64":
            flags += ["--msvc=latest",
                      f"--include-data-files={WINDOWS_ARM_RUNTIME_CONFIG}={WINDOWS_ARM_RUNTIME_CONFIG}"]
        if win32_helper:
            flags.append(f"--include-data-files={win32_helper}=webview/platforms/win32.py")
        flags.append(f"--output-filename={args.app_name}.exe")
    elif args.system == "Linux":
        flags += [f"--output-filename={args.app_name}", "--enable-plugin=gi",
                  "--include-package=gi", "--include-package=cairo",
                  "--include-module=webview.platforms.gtk"]
    else:
        flags += [f"--macos-target-arch={args.target_arch}", f"--macos-app-mode={'console' if args.console else 'gui'}"]
        if args.mode == "app":
            flags += ["--macos-create-app-bundle", f"--macos-app-name={args.app_name}",
                      f"--macos-app-version={args.version}", f"--macos-signed-app-name={args.bundle_id}"]
        # Final Developer ID signing, hardened runtime, entitlements, and
        # timestamping happen once in finish() via sign() with transient retry;
        # passing --macos-sign-notarization into Nuitka signs every data file
        # with zero retry and can fail a 2-hour build on a brief timestamp blip.
    if args.mode == "onefile":
        flags += ["--onefile", "--onefile-tempdir-spec={CACHE_DIR}/{COMPANY}/{PRODUCT}/{VERSION}"]
        if args.fast:
            flags.append("--onefile-no-compression")
    icon = args.icon or ROOT / "assets/brand" / {
        "Windows": "argusai-icon-Transparency.ico", "Darwin": "argusai-icon.icns", "Linux": "argusai-icon-Transparency.png",
    }[args.system]
    if not icon.is_absolute():
        icon = ROOT / icon
    if icon.is_file():
        option = {"Windows": "windows-icon-from-ico", "Darwin": "macos-app-icon", "Linux": "linux-icon"}[args.system]
        flags.append(f"--{option}={icon}")
    elif args.icon:
        raise ValueError(f"Icon does not exist: {icon}")
    if args.edition == "shell":
        desktop_flags = ("--include-package=clr_loader", "--include-package=pythonnet",
                         "--include-package=gi", "--include-package=cairo", "--enable-plugin=gi",
                         "--include-module=webview.", "--user-package-configuration-file=",
                         "--include-data-dir=argusai/gui/pet_assets", "--include-data-dir=argusai/webui/dist",
                         "--include-data-files=" + WINDOWS_ARM_RUNTIME_CONFIG)
        flags = [flag for flag in flags if not flag.startswith(desktop_flags)]
        if args.system == "Darwin":
            flags = [flag for flag in flags if not flag.startswith(("--macos-app-mode=", "--macos-app-icon="))]
            flags.append(f"--output-filename={args.app_name}")
            # Permission helpers are shared with CLI services, but their
            # optional PyObjC APIs require an application bundle. Shell uses
            # ctypes for desktop control and reports bundle-only APIs as
            # unavailable; do not pull the app frameworks into this executable.
            for module in ("Foundation", "AppKit", "AVFoundation", "UserNotifications"):
                flags.append(f"--nofollow-import-to={module}")
        for module in ("webview", "clr", "clr_loader", "pythonnet", "gi", "cairo",
                       "argusai.gui.launch", "argusai.gui.desktop_pet", "argusai.gui.desktop_pet_windows",
                       "argusai.gui.desktop_pet_chat", "argusai.gui.macos_titlebar", "argusai.gui.tray",
                       "argusai.gui.macos_permission_card", "argusai.gui.webview_permissions"):
            flags.append(f"--nofollow-import-to={module}")
    if args.jobs:
        flags.append(f"--jobs={args.jobs}")
    return flags


def remove_output(path: Path, output: Path) -> None:
    if path.is_symlink() or path.resolve().parent != output.resolve():
        raise ValueError(f"Refusing to remove output outside build directory: {path}")
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists():
        path.unlink()


def prepare_legal(args: argparse.Namespace) -> None:
    """Stage the project's terms and available original dependency notices."""
    from scripts.python_notices import generate_notices
    parent = ROOT / "build/release-licenses"
    if not parent.resolve().is_relative_to(ROOT.resolve()):
        raise ValueError("License staging directory escapes the source workspace")
    parent.mkdir(parents=True, exist_ok=True)
    output = parent / args.runtime_arch
    with tempfile.TemporaryDirectory(prefix="notices-", dir=parent) as temporary:
        staging = Path(temporary)
        generate_notices(staging / "python")
        for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
            shutil.copyfile(ROOT / name, staging / name)
        commit = "not recorded"
        try:
            commit = subprocess.check_output(
                ["git", "-c", f"safe.directory={ROOT.as_posix()}", "rev-parse", "HEAD"],
                cwd=ROOT, text=True, stderr=subprocess.DEVNULL,
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            pass
        (staging / "SOURCE_CODE.txt").write_text(
            f"ArgusAI {args.version} ({args.runtime_arch})\nLicense: GPL-3.0-only\n"
            f"Build checkout commit: {commit}\n"
            "Local uncommitted modifications are not identified by that commit.\n"
            "Project: https://github.com/HG-ha/Argusai\n"
            "Releases: https://github.com/HG-ha/Argusai/releases\n"
            f"Published source archive: ArgusAI-{args.version}-source.tar.gz\n"
            "The release workflow archives the same validated commit as the binaries.\n"
            "For modified/local builds, distribute the exact source and build scripts used.\n"
            "Preserve the separate licenses and source obligations of covered dependencies.\n"
            "See THIRD_PARTY_NOTICES.md and python/THIRD_PARTY_NOTICES.txt.\n",
            encoding="utf-8", newline="\n",
        )
        remove_output(output, parent)
        shutil.copytree(staging, output)


def copy_legal(destination: Path, *roots: Path) -> None:
    for root in roots:
        source = root / "argusai/legal"
        if all((source / name).is_file() for name in LEGAL_FILES):
            if source.resolve().is_relative_to(destination.resolve()) or destination.resolve().is_relative_to(source.resolve()):
                raise ValueError("License destination overlaps its embedded source")
            remove_output(destination, destination.parent)
            shutil.copytree(source, destination)
            return
    raise ValueError("Missing complete packaged license directory")


def check_linux_gui_backend() -> None:
    """Check the build interpreter, not an unrelated system Python's gi."""
    try:
        gi = importlib.import_module("gi")
        for namespace, version in (("Gtk", "3.0"), ("WebKit2", "4.1"), ("Soup", "3.0")):
            gi.require_version(namespace, version)
        gi.require_foreign("cairo")
        for module in ("gi._gi", "gi._gi_cairo", "cairo._cairo", "gi.repository.Gtk",
                       "gi.repository.WebKit2", "gi.repository.Soup", "webview.platforms.gtk"):
            importlib.import_module(module)
    except (ImportError, ValueError, OSError) as exc:
        raise ValueError(
            f"Linux GTK/WebKitGTK backend is unavailable in {sys.executable}: {exc}. "
            "Install the GTK 3, WebKitGTK 4.1, Soup 3 and GObject introspection build "
            "dependencies, then uv sync --locked --group build in this environment."
        ) from exc


def prepare(args: argparse.Namespace) -> Path | None:
    # Fail before the expensive native compilation when an explicitly
    # requested installer cannot be produced on this machine.
    if args.nsis:
        resolve_nsis_compiler(args)
    if args.system == "Windows" and args.target_arch == "arm64" and args.edition == "desktop":
        runtime_config = ROOT / WINDOWS_ARM_RUNTIME_CONFIG
        if not runtime_config.is_file():
            raise ValueError(f"Missing Windows ARM64 .NET runtime configuration: {runtime_config}")
    if args.system == "Darwin":
        tools = ["codesign", "file"]
        if args.dmg:
            tools += ["bash", "hdiutil"]
        if args.notarize:
            tools += ["xcrun", "ditto"]
        for tool in tools:
            if not shutil.which(tool):
                raise ValueError(f"Missing macOS build tool: {tool}")
    if args.edition == "desktop":
        webui = ROOT / "argusai/webui"
        if not args.skip_webui:
            npm = shutil.which("npm.cmd" if args.system == "Windows" else "npm")
            if not npm:
                raise ValueError("Node.js/npm is required to build the frontend")
            run([npm, "ci"], cwd=webui)
            run([npm, "run", "build"], cwd=webui)
        if not (webui / "dist/index.html").is_file():
            raise ValueError("Missing webui/dist/index.html; build without --skip-webui")
        from scripts.frontend_notices import check_notices, generate_notices
        if args.skip_webui:
            check_notices(webui)
        else:
            generate_notices(webui)
    for package in ("nuitka", "zstandard"):
        if importlib.util.find_spec(package) is None:
            raise ValueError("Install build dependencies: uv sync --group build; then uv run --group build python build.py")
    if args.system == "Linux" and not shutil.which("patchelf"):
        raise ValueError("Install patchelf using your system package manager")
    if args.system == "Linux" and args.edition == "desktop":
        check_linux_gui_backend()
    prepare_legal(args)
    vendor = ROOT / "argusai/vendor/innoextract" / args.runtime_arch
    executable = vendor / ("innoextract.exe" if args.system == "Windows" else "innoextract")
    if not executable.exists() and args.runtime_arch in {"win-x64", "linux-x64"}:
        run([sys.executable, "scripts/vendor_runtime.py"])
        if not executable.is_file():
            raise ValueError(f"Vendor installation did not produce {executable}")
    elif not executable.exists() and args.target_arch == "arm64":
        print(f"innoextract is not bundled for {args.runtime_arch}: no official portable ARM64 archive. "
              "Installer unpacking requires a separately configured compatible tool.", flush=True)
    helper = None
    if args.system == "Windows" and args.edition == "desktop":
        import webview
        webview_root = Path(webview.__file__).resolve().parent
        missing = [name for name in WINDOWS_WEBVIEW_RESOURCES
                   if not nonempty_file(webview_root.parent / name)]
        if missing:
            raise ValueError(f"Missing or empty pywebview Windows resources: {missing}")
        helper = webview_root / "platforms/win32.py"
        if not helper.is_file():
            raise ValueError(f"Missing pywebview helper: {helper}")
    args.output.mkdir(parents=True, exist_ok=True)
    return helper


def nonempty_file(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


PET_FILES = ("bridge.js", "bounds.json", "index.html", "pet.js", "chat.html", "chat.js", "poster.png", "idle.webp", "thinking.webp", "working.webp", "wave.webp", "complete.webp", "sleep.webp", "alert.webp", "drag-start.webp", "drag.webp", "release.webp", "drag-left.webp", "drag-right.webp", "drag-up.webp", "drag-down.webp")


def verify_payload(path: Path, args: argparse.Namespace, *other_roots: Path) -> None:
    roots = (path, *other_roots)
    required = ["argusai/webui/dist/index.html", "argusai/webui/dist/THIRD_PARTY_NOTICES.txt",
                "argusai/vendor/runners", "argusai/vendor/sqlmap/sqlmap.py"]
    required += [f"argusai/gui/pet_assets/{name}" for name in PET_FILES]
    if args.edition == "shell":
        required = ["argusai/vendor/runners", "argusai/vendor/sqlmap/sqlmap.py", "argusai/skills", "argusai/report/templates"]
    required += [f"argusai/core/reverse/ghidra_scripts/{name}" for name in GHIDRA_SCRIPTS]
    required += [f"argusai/legal/{name}" for name in LEGAL_FILES]
    if args.system == "Windows" and args.edition == "desktop":
        required += ["WebView2Loader.dll", *WINDOWS_WEBVIEW_RESOURCES]
    if args.system == "Windows" and args.target_arch == "arm64" and args.edition == "desktop":
        required.append(WINDOWS_ARM_RUNTIME_CONFIG)
    vendor = ROOT / "argusai/vendor/innoextract" / args.runtime_arch
    if vendor.is_dir():
        required.append(f"argusai/vendor/innoextract/{args.runtime_arch}/{'innoextract.exe' if args.system == 'Windows' else 'innoextract'}")
    windows_files = {"WebView2Loader.dll", *WINDOWS_WEBVIEW_RESOURCES} if args.system == "Windows" else set()
    missing = [name for name in required
               if not any(nonempty_file(root / name) if name in windows_files else (root / name).exists()
                          for root in roots)]
    if args.system == "Linux" and args.edition == "desktop":
        missing += [f"girepository/{name}.typelib" for name in LINUX_GTK_TYPELIBS
                    if not any(nonempty_file(root / "girepository" / f"{name}.typelib") for root in roots)]
        # Native extension suffixes can include the target CPython ABI tag.
        # The dot prevents _gi_cairo.so from masking a missing _gi.so.
        missing += [f"{module}.*so" for module in LINUX_GTK_NATIVE_MODULES
                    if not any(nonempty_file(candidate) for root in roots
                               for candidate in (root / module).parent.glob((root / module).name + ".*so"))]
    if missing:
        raise ValueError(f"Missing packaged resources: {missing}")
    forbidden = [f"argusai/vendor/{name}" for name in REMOVED_RUNTIMES]
    if args.edition == "shell":
        forbidden += ["webview", "pythonnet", "clr_loader", "gi", "cairo", "argusai/gui/pet_assets", "argusai/webui"]
    forbidden += ["argusai/webui/src", "argusai/webui/node_modules", "playwright/driver/node", "playwright/driver/node.exe"]
    if any((root / name).exists() for root in roots for name in forbidden) or any(any((root / "argusai").rglob("*.pyc")) for root in roots):
        raise ValueError("Build contains excluded runtimes, frontend sources or bytecode")


_CODESIGN_TRANSIENT_MARKERS = (
    "timestamp service is not available",
    "could not contact timestamp server",
    "timestamp server",
    "the request timed out",
    "errsecnetworkfailure",
    "nsurlerrordomain",
)


def _is_transient_codesign_error(text: str) -> bool:
    lowered = (text or "").lower()
    return (
        any(marker in lowered for marker in _CODESIGN_TRANSIENT_MARKERS)
        or _is_transient_notary_error(lowered)
    )


def sign(
    path: Path,
    args: argparse.Namespace,
    *,
    max_attempts: int = 5,
    retry_base_seconds: float = 10.0,
) -> None:
    command = ["codesign", "--force", "--sign", args.sign_identity]
    if path.suffix != ".dmg":
        command += ["--deep", "-i", args.bundle_id]
    if args.sign_identity != "-":
        command += ["--timestamp"]
        if path.suffix != ".dmg":
            command += ["--options", "runtime", "--entitlements", str(ROOT / "scripts/macos/argusai.entitlements")]
    sign_cmd = [*command, path]
    for attempt in range(1, max(1, max_attempts) + 1):
        proc = run_capture(sign_cmd, timeout=600.0)
        if proc.returncode == 0:
            break
        combined = f"{proc.stdout}\n{proc.stderr}".strip()
        if attempt >= max_attempts or not _is_transient_codesign_error(combined):
            raise subprocess.CalledProcessError(proc.returncode, sign_cmd, output=proc.stdout, stderr=proc.stderr)
        delay = min(60.0, retry_base_seconds * attempt)
        print(
            f"codesign hit transient error (attempt {attempt}/{max_attempts}), retrying in {delay:.0f}s:\n{combined}",
            flush=True,
        )
        time.sleep(delay)
    run(["codesign", "--verify", "--deep", "--strict", path])


def configure_macos_permissions(bundle: Path) -> None:
    """Declare purposes before the final signature, without granting TCC access."""
    path = bundle / "Contents/Info.plist"
    with path.open("rb") as stream:
        info = plistlib.load(stream)
    info.update(MACOS_USAGE_DESCRIPTIONS)
    with path.open("wb") as stream:
        plistlib.dump(info, stream)


def run_capture(
    args: list[str | Path],
    *,
    cwd: Path = ROOT,
    timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    command = [str(part) for part in args]
    print("+ " + shlex.join(command), flush=True)
    try:
        return subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        err = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return subprocess.CompletedProcess(command, 124, out, f"{err}\nCommand timed out after {timeout}s".strip())


_NOTARY_TRANSIENT_MARKERS = (
    "nsurlerrordomain code=-1009",
    "nsurlerrordomain code=-1001",
    "nsurlerrordomain code=-1004",
    "nsurlerrordomain code=-1005",
    "nsurlerrordomain code=-1200",
    "appears to be offline",
    "no network route",
    "timed out",
    "connection reset",
    "connection lost",
    "could not resolve host",
    "temporarily unavailable",
    "service unavailable",
    "bad gateway",
    "gateway timeout",
    "statuscode: 500",
    "statuscode: 502",
    "statuscode: 503",
    "statuscode: 504",
    "statuscode: 429",
    "statuscode: nil",
)


def _is_transient_notary_error(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _NOTARY_TRANSIENT_MARKERS)


def _notary_auth_args(args: argparse.Namespace) -> list[str]:
    auth = ["--keychain-profile", args.notary_profile]
    if args.notary_keychain:
        auth += ["--keychain", args.notary_keychain]
    return auth


def _parse_notary_json(output: str) -> dict[str, object]:
    raw = (output or "").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def notarize(
    path: Path,
    args: argparse.Namespace,
    *,
    poll_interval: float = 20.0,
    timeout_seconds: float = 3600.0,
    max_submit_attempts: int = 3,
    max_poll_errors: int = 12,
    max_staple_attempts: int = 3,
) -> None:
    auth = _notary_auth_args(args)
    submission_id = ""
    status = ""
    with tempfile.TemporaryDirectory(prefix="argusai-notary-") as temporary:
        archive = path
        if path.suffix != ".dmg":
            archive = Path(temporary) / "app.zip"
            run(["ditto", "-c", "-k", "--keepParent", path, archive])
        submit_cmd = ["xcrun", "notarytool", "submit", archive, "--output-format", "json", *auth]
        for attempt in range(1, max_submit_attempts + 1):
            proc = run_capture(submit_cmd, timeout=1200.0)
            combined = f"{proc.stdout}\n{proc.stderr}".strip()
            if proc.returncode == 0:
                try:
                    payload = _parse_notary_json(proc.stdout)
                except json.JSONDecodeError as exc:
                    raise RuntimeError(f"Failed to parse notarytool submit JSON: {combined}") from exc
                submission_id = str(payload.get("id") or "").strip()
                status = str(payload.get("status") or "").strip()
                if not submission_id:
                    raise RuntimeError(f"notarytool submit returned no submission id: {combined}")
                print(f"Notarization submitted: id={submission_id} status={status or 'In Progress'}", flush=True)
                break
            if attempt < max_submit_attempts and _is_transient_notary_error(combined):
                delay = min(60.0, 15.0 * attempt)
                print(
                    f"Transient notarytool submit error (attempt {attempt}/{max_submit_attempts}), "
                    f"retrying in {delay:.0f}s:\n{combined}",
                    flush=True,
                )
                time.sleep(delay)
                continue
            raise RuntimeError(f"notarytool submit failed (exit {proc.returncode}):\n{combined}")

    if status != "Accepted":
        deadline = time.monotonic() + timeout_seconds
        consecutive_errors = 0
        polls = 0
        last_status = status
        info_cmd = ["xcrun", "notarytool", "info", submission_id, "--output-format", "json", *auth]
        while True:
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"Notarization timed out after {timeout_seconds:.0f}s "
                    f"for submission {submission_id} (last status: {last_status or 'unknown'})"
                )
            time.sleep(poll_interval)
            polls += 1
            proc = run_capture(info_cmd, timeout=120.0)
            combined = f"{proc.stdout}\n{proc.stderr}".strip()
            if proc.returncode != 0:
                if _is_transient_notary_error(combined) and consecutive_errors < max_poll_errors:
                    consecutive_errors += 1
                    delay = min(60.0, 15.0 * consecutive_errors)
                    print(
                        f"Transient notarytool info error for {submission_id} "
                        f"({consecutive_errors}/{max_poll_errors}), retrying in {delay:.0f}s:\n{combined}",
                        flush=True,
                    )
                    time.sleep(delay)
                    continue
                raise RuntimeError(
                    f"notarytool info failed for {submission_id} (exit {proc.returncode}):\n{combined}"
                )
            try:
                payload = _parse_notary_json(proc.stdout)
            except json.JSONDecodeError as exc:
                if consecutive_errors < max_poll_errors:
                    consecutive_errors += 1
                    delay = min(60.0, 15.0 * consecutive_errors)
                    print(
                        f"Unparseable notarytool info output for {submission_id} "
                        f"({consecutive_errors}/{max_poll_errors}), retrying in {delay:.0f}s:\n{combined}",
                        flush=True,
                    )
                    time.sleep(delay)
                    continue
                raise RuntimeError(f"Failed to parse notarytool info JSON for {submission_id}: {combined}") from exc
            consecutive_errors = 0
            status = str(payload.get("status") or "").strip()
            if status != last_status or polls % 5 == 0:
                print(f"Notarization status ({submission_id}): {status or 'unknown'}", flush=True)
                last_status = status
            if status == "Accepted":
                break
            if status and status != "In Progress":
                log_proc = run_capture(["xcrun", "notarytool", "log", submission_id, *auth], timeout=120.0)
                log_text = f"{log_proc.stdout}\n{log_proc.stderr}".strip()
                raise RuntimeError(
                    f"Notarization {submission_id} ended with status {status}:\n{log_text or combined}"
                )

    for attempt in range(1, max_staple_attempts + 1):
        try:
            run(["xcrun", "stapler", "staple", path])
            break
        except subprocess.CalledProcessError:
            if attempt >= max_staple_attempts:
                raise
            delay = min(60.0, 15.0 * attempt)
            print(f"stapler failed (attempt {attempt}/{max_staple_attempts}), retrying in {delay:.0f}s...", flush=True)
            time.sleep(delay)


def nsis(payload: Path, args: argparse.Namespace) -> Path:
    compiler = resolve_nsis_compiler(args)
    run([sys.executable, "scripts/windows/make_nsis_art.py"])
    installer = args.output / f"{args.app_name}-{args.version}-{args.runtime_arch}-setup.exe"
    defines = {
        "APP_NAME": args.app_name, "APP_VERSION": args.version,
        "APP_VERSION_QUAD": ".".join((re.findall(r"\d+", args.version) + ["0"] * 4)[:4]),
        "PUBLISHER": "ArgusAI", "OUT_FILE": str(installer),
        "APP_ARCH": args.target_arch,
        "INSTALL_MODE": "onefile" if args.mode == "onefile" else "folder",
        "PAYLOAD_FILE" if args.mode == "onefile" else "DIST_DIR": str(payload),
        "ICON_FILE": str(ROOT / "assets/brand/argusai-icon-Transparency.ico"),
        "LICENSES_DIR": str(payload.parent / "licenses"),
        "LAUNCH_VBS": str(ROOT / "scripts/windows/launch-gui.vbs"),
        "WELCOME_BMP": str(ROOT / "scripts/windows/nsis-ui/welcome.bmp"),
        "HEADER_BMP": str(ROOT / "scripts/windows/nsis-ui/header.bmp"),
    }
    with tempfile.TemporaryDirectory(prefix="argusai-nsis-") as temporary:
        for locale in ("zh", "en"):
            notice = Path(temporary) / f"notice.{locale}.txt"
            terms = (ROOT / "LICENSE").read_text(encoding="utf-8")
            guidance = (ROOT / f"scripts/packaging/notice.{locale}.txt").read_text(encoding="utf-8-sig")
            notice.write_text(terms + "\n\n--- Product information / 产品说明 ---\n\n" + guidance,
                              encoding="utf-8-sig")
            defines[f"NOTICE_{locale.upper()}"] = str(notice)
        run([compiler, "/INPUTCHARSET", "UTF8", *(f"/D{key}={value}" for key, value in defines.items()), ROOT / "scripts/windows/argusai.nsi"])
    if not installer.is_file():
        raise ValueError(f"NSIS did not produce {installer}")
    return installer


def finish(args: argparse.Namespace) -> Path:
    output = args.output
    stem = args.app_name
    if args.mode == "app":
        original = output / "__main__.app"
        payload = output / f"{stem}.app"
        original.rename(payload)
        resources = payload / "Contents/Resources"
        for name in ("runners", "sqlmap", f"innoextract/{args.runtime_arch}"):
            source = ROOT / "argusai/vendor" / name
            if source.exists():
                shutil.copytree(source, resources / "argusai/vendor" / name, dirs_exist_ok=True,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"))
        # Nuitka may place regular resources beside the executable or in Resources.
        verify_payload(resources, args, payload / "Contents/MacOS")
        copy_legal(resources / "licenses", resources, payload / "Contents/MacOS")
        with (payload / "Contents/Info.plist").open("rb") as stream:
            executable = plistlib.load(stream)["CFBundleExecutable"]
        run(["file", payload / "Contents/MacOS" / executable])
        configure_macos_permissions(payload)
        sign(payload, args)
        if args.notarize:
            notarize(payload, args)
        if args.dmg:
            run([sys.executable, "scripts/macos/make_dmg_art.py"])
            image = output / f"{stem}-{args.version}-{args.runtime_arch}.dmg"
            run(["bash", "scripts/macos/make_dmg.sh", payload, image, stem])
            if args.sign_identity != "-":
                sign(image, args)
            if args.notarize:
                notarize(image, args)
            return image
        return payload
    dist = output / "__main__.dist"
    verify_payload(dist, args)
    copy_legal(dist / "licenses" if args.mode == "folder" else output / "licenses", dist)
    extension = ".exe" if args.system == "Windows" else ""
    executable = f"{stem}{extension}"
    if args.mode == "folder":
        old_executable = dist / ("__main__" + extension)
        if old_executable.exists() and old_executable.name != executable:
            old_executable.rename(dist / executable)
        payload = output / f"{stem}.dist"
        dist.rename(payload)
        if not (payload / executable).is_file():
            raise ValueError(f"Missing launcher: {payload / executable}")
    else:
        payload = output / executable
        if not payload.exists():
            for name in ("__main__.bin", "__main__", "__main__.exe"):
                if (output / name).is_file():
                    (output / name).rename(payload)
                    break
        if not payload.is_file():
            raise ValueError(f"Missing onefile binary: {payload}")
    if args.system == "Darwin":
        sign(payload if args.mode == "onefile" else payload / executable, args)
    result = nsis(payload, args) if args.nsis else payload
    if args.edition == "shell" and args.system == "Windows":
        result = output / f"ArgusAI-{args.version}-shell-{args.runtime_arch}.zip"
        with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for item in sorted(payload.rglob("*")):
                if item.is_file():
                    archive.write(item, Path(stem) / item.relative_to(payload))
    if args.system == "Linux" or (args.edition == "shell" and args.system == "Darwin"):
        archive_stem = (f"ArgusAI-{args.version}-shell-{args.runtime_arch}" if args.edition == "shell"
                        else f"{stem}-{args.version}-{args.runtime_arch}")
        result = output / f"{archive_stem}.tar.gz"
        def release_metadata(info: tarfile.TarInfo) -> tarfile.TarInfo:
            info.uid = info.gid = 0
            info.uname = info.gname = ""
            if info.name == f"{archive_stem}/{stem}":
                info.mode |= 0o111
            return info
        with tarfile.open(result, "w:gz") as archive:
            archive.add(payload, arcname=f"{archive_stem}/{stem}" if payload.is_file() else archive_stem, filter=release_metadata)
            if payload.is_file():
                archive.add(output / "licenses", arcname=f"{archive_stem}/licenses", filter=release_metadata)
    if args.mode == "onefile":
        for base in ("__main__", stem):
            for suffix in (".dist", ".build", ".onefile-build"):
                remove_output(output / (base + suffix), output)
    if args.edition == "shell":
        with result.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        result.with_name(result.name + ".sha256").write_text(f"{digest}  {result.name}\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.dry_run:
            print(f"Plan: {args.system} {args.runtime_arch}, {args.edition}, {args.mode}, version {args.version}")
            print("Frontend: " + ("omitted (Shell edition)" if args.edition == "shell" else ("reuse existing dist + verify third-party notices" if args.skip_webui else "npm ci + npm run build + collect third-party notices")))
            entry = args.output / "entry/__main__.py" if args.edition == "shell" else ROOT / "argusai/__main__.py"
            print(shlex.join([sys.executable, "-m", "nuitka", *nuitka_args(args), str(entry)]))
            print(f"Postprocessing: NSIS={args.nsis}, DMG={args.dmg}, notarize={args.notarize}, Linux archive={args.system == 'Linux'}")
            return 0
        if sys.version_info < (3, 12):
            raise ValueError("Build with Python 3.12 or newer")
        if args.system == "Darwin":
            args.sign_identity = resolve_identity(args.sign_identity)
        helper = prepare(args)
        # Clear only known products, so a failed compiler cannot reuse stale output.
        names = {f"{base}{suffix}" for base in ("__main__", args.app_name)
                 for suffix in (".dist", ".build", ".onefile-build", ".app", ".exe", ".bin", "")}
        for name in names:
            remove_output(args.output / name, args.output)
        entry = ROOT / "argusai/__main__.py"
        if args.edition == "shell":
            entry = args.output / "entry/__main__.py"
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text("from argusai.core import host\nhost.BUILD_EDITION = 'shell'\n"
                             "from argusai.__main__ import main\nmain()\n", encoding="utf-8")
        run([sys.executable, "-m", "nuitka", *nuitka_args(args, win32_helper=helper), entry])
        print(f"Built: {finish(args)}")
        return 0
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"Build failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
