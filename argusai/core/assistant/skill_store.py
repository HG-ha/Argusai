"""Unified two-layer Agent Skill store (built-in read-only + user overrides).

Compatible with the Agent Skills folder standard:

    <skill-name>/
    ├── SKILL.md      # Required YAML frontmatter + Markdown instructions
    ├── scripts/      # Optional executable helpers (never auto-run)
    ├── references/   # Optional on-demand reference docs
    └── assets/       # Optional templates / static files

Built-in skills live under ``argusai/skills/`` (read-only). User-created and
overridden skills live under ``<data_root>/skills/`` and take precedence over
built-in skills of the same name. Disabled state is persisted in
``<data_root>/skills/.state.json`` so built-in skills can also be toggled off
without mutating the installed package.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import stat
import threading
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from argusai.core.paths import PathManager

BUILTIN_SKILLS_DIR = Path(__file__).resolve().parents[2] / "skills"
RESOURCE_DIRS: tuple[str, ...] = ("scripts", "references", "assets")

MAX_IMPORT_FILES = 100
MAX_IMPORT_FILE_BYTES = 2 * 1024 * 1024
MAX_IMPORT_TOTAL_BYTES = 10 * 1024 * 1024
MAX_TEXT_FILE_BYTES = 2 * 1024 * 1024

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_IGNORED_NAMES = {".DS_Store", "Thumbs.db", "__pycache__"}
_IGNORED_SUFFIXES = {".pyc", ".pyo"}
_LOCK = threading.RLock()
_ACTIVE_USER_DIR: Path | None = None


def set_active_user_skills_dir(path: Path | str | None) -> Path | None:
    """Bind the active user skills directory for runtime discovery."""
    global _ACTIVE_USER_DIR
    with _LOCK:
        _ACTIVE_USER_DIR = Path(path).expanduser() if path else None
        return _ACTIVE_USER_DIR


def resolve_user_skills_dir(
    data_root: Path | str | None = None,
    *,
    api: Any = None,
) -> Path:
    """Resolve ``<data_root>/skills`` without creating directories unnecessarily."""
    if data_root:
        return PathManager(data_root=data_root).skills_dir
    if api is not None:
        settings_mgr = getattr(api, "settings_mgr", None)
        if settings_mgr is not None:
            try:
                snap = settings_mgr.get()
                dr = getattr(snap, "data_root", None)
                if dr:
                    return PathManager(data_root=dr).skills_dir
            except Exception:
                pass
    with _LOCK:
        if _ACTIVE_USER_DIR is not None:
            return _ACTIVE_USER_DIR
    return PathManager().skills_dir


def validate_skill_name(name: str) -> str:
    """Validate a skill directory/slug name against path traversal."""
    text = str(name or "").strip()
    if not text or text in {".", ".."} or not _NAME_RE.match(text):
        raise ValueError(
            "Skill name must be 1-64 chars of letters, digits, '.', '_', or '-'"
        )
    return text


def validate_resource_relpath(rel_path: str, *, allow_skill_md: bool = False) -> str:
    """Validate a relative POSIX path inside a skill directory."""
    raw = str(rel_path or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or "\x00" in raw:
        raise ValueError("Invalid resource path")
    pure = PurePosixPath(raw)
    parts = pure.parts
    if not parts or any(p in {"", ".", ".."} for p in parts):
        raise ValueError("Resource path must not contain traversal segments")
    if any(p.startswith(".") for p in parts):
        raise ValueError("Hidden files are not allowed in skill resources")
    if allow_skill_md and raw == "SKILL.md":
        return "SKILL.md"
    if parts[0] not in RESOURCE_DIRS or len(parts) < 2:
        allowed = ", ".join(f"{d}/..." for d in RESOURCE_DIRS)
        raise ValueError(f"Resource path must be under {allowed}")
    return pure.as_posix()


def safe_join_skill_file(skill_dir: Path, rel_path: str, *, allow_skill_md: bool = False) -> Path:
    """Resolve ``rel_path`` inside ``skill_dir`` and block symlink escapes."""
    clean_rel = validate_resource_relpath(rel_path, allow_skill_md=allow_skill_md)
    root = skill_dir.expanduser().resolve()
    target = (skill_dir / clean_rel).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError("Resource path escapes skill directory") from exc
    return target


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse optional YAML frontmatter from a SKILL.md document."""
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)", text, re.DOTALL)
    if not m:
        return {}, text.strip()
    raw_yaml = m.group(1)
    try:
        loaded = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML frontmatter: {exc}") from exc
    if loaded is None:
        meta: dict[str, Any] = {}
    elif isinstance(loaded, dict):
        meta = dict(loaded)
    else:
        raise ValueError("YAML frontmatter must be a mapping")
    return meta, m.group(2).strip()


def _parse_frontmatter_lenient(text: str) -> tuple[dict[str, Any], str]:
    try:
        return parse_frontmatter(text)
    except ValueError:
        m = re.match(r"^---\s*\n.*?\n---\s*\n?(.*)", text, re.DOTALL)
        return {}, (m.group(1).strip() if m else text.strip())


def _string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        return [x.strip() for x in value.split(",") if x.strip()]
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return []


def validate_skill_markdown(raw_text: str, *, expected_name: str = "") -> tuple[dict[str, Any], str]:
    """Validate SKILL.md frontmatter, trigger regexes, and body structure."""
    text = str(raw_text or "")
    if len(text.encode("utf-8")) > MAX_TEXT_FILE_BYTES:
        raise ValueError("SKILL.md exceeds maximum allowed size (2 MiB)")
    meta, body = parse_frontmatter(text)
    desc = str(meta.get("description") or "").strip()
    if not desc:
        raise ValueError("SKILL.md frontmatter must include a non-empty 'description'")
    raw_name = str(meta.get("name") or expected_name or "").strip()
    if raw_name:
        validate_skill_name(raw_name)
    keywords = _string_list(meta.get("trigger-keywords") or meta.get("trigger_keywords"))
    for pattern in keywords:
        try:
            re.compile(pattern, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"Invalid trigger-keywords regex {pattern!r}: {exc}") from exc
    if "inject-priority" in meta or "inject_priority" in meta:
        try:
            int(meta.get("inject-priority") if "inject-priority" in meta else meta.get("inject_priority") or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("inject-priority must be an integer") from exc
    return meta, body


def compose_skill_markdown(
    *,
    name: str,
    description: str,
    body: str,
    trigger_keywords: list[str] | None = None,
    trigger_tools: list[str] | None = None,
    inject_priority: int = 0,
    disable_model_invocation: bool = False,
    user_invocable: bool = True,
) -> str:
    """Serialize structured metadata + Markdown body into a standard SKILL.md."""
    clean_name = validate_skill_name(name)
    desc = str(description or "").strip()
    if not desc:
        raise ValueError("description is required")
    meta: dict[str, Any] = {
        "name": clean_name,
        "description": desc,
    }
    if inject_priority:
        meta["inject-priority"] = int(inject_priority)
    kw = [str(k).strip() for k in (trigger_keywords or []) if str(k).strip()]
    if kw:
        meta["trigger-keywords"] = kw
    tt = [str(t).strip() for t in (trigger_tools or []) if str(t).strip()]
    if tt:
        meta["trigger-tools"] = tt
    if disable_model_invocation:
        meta["disable-model-invocation"] = True
    if not user_invocable:
        meta["user-invocable"] = False
    header = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    content = str(body or "").strip()
    return f"---\n{header}\n---\n\n{content}\n"


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _state_path(user_dir: Path) -> Path:
    return user_dir / ".state.json"


def _load_disabled_set(user_dir: Path) -> set[str]:
    sp = _state_path(user_dir)
    if not sp.exists():
        return set()
    try:
        data = json.loads(sp.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return set()
    raw = data.get("disabled") if isinstance(data, dict) else []
    return {str(x).strip().lower() for x in (raw or []) if str(x).strip()}


def _save_disabled_set(user_dir: Path, disabled: set[str]) -> None:
    payload = {"version": 1, "disabled": sorted(disabled)}
    _atomic_write_bytes(
        _state_path(user_dir),
        json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"),
    )


def list_skill_resources(skill_dir: Path) -> dict[str, list[str]]:
    """Enumerate relative POSIX paths under scripts/, references/, and assets/."""
    out: dict[str, list[str]] = {d: [] for d in RESOURCE_DIRS}
    if not skill_dir.exists():
        return out
    root = skill_dir.resolve()
    for bucket in RESOURCE_DIRS:
        sub = skill_dir / bucket
        if not sub.exists() or not sub.is_dir():
            continue
        files: list[str] = []
        for item in sorted(sub.rglob("*")):
            if not item.is_file():
                continue
            try:
                rel = item.resolve().relative_to(root).as_posix()
            except ValueError:
                continue
            parts = PurePosixPath(rel).parts
            if any(p in _IGNORED_NAMES or p.startswith(".") for p in parts):
                continue
            if item.suffix.lower() in _IGNORED_SUFFIXES:
                continue
            files.append(rel)
        out[bucket] = files
    return out


def _read_skill_record(
    skill_dir: Path,
    *,
    source: str,
    disabled: set[str],
    builtin_dir: Path | None = None,
) -> dict[str, Any] | None:
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        return None
    try:
        raw = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    meta, body = _parse_frontmatter_lenient(raw)
    dir_name = skill_dir.name
    name = str(meta.get("name") or dir_name).strip() or dir_name
    description = str(meta.get("description") or "").strip()
    if not description:
        description = body.splitlines()[0].strip() if body else name
    trigger_tools = _string_list(meta.get("trigger-tools") or meta.get("trigger_tools"))
    trigger_keywords = _string_list(meta.get("trigger-keywords") or meta.get("trigger_keywords"))
    try:
        inject_priority = int(meta.get("inject-priority") or meta.get("inject_priority") or 0)
    except (TypeError, ValueError):
        inject_priority = 0
    resources = list_skill_resources(skill_dir)
    is_disabled = dir_name.lower() in disabled or name.lower() in disabled
    return {
        "name": name,
        "dir_name": dir_name,
        "source": source,
        "enabled": not is_disabled,
        "description": description,
        "body": body,
        "raw": raw,
        "path": str(skill_md),
        "dir": str(skill_dir),
        "builtin_dir": str(builtin_dir) if builtin_dir is not None else "",
        "trigger_tools": trigger_tools,
        "trigger_keywords": trigger_keywords,
        "inject_priority": inject_priority,
        "disable_model_invocation": bool(meta.get("disable-model-invocation")),
        "user_invocable": meta.get("user-invocable", True) is not False,
        "resources": resources,
        "has_scripts": bool(resources["scripts"]),
        "has_references": bool(resources["references"]),
        "has_assets": bool(resources["assets"]),
        "line_count": len(raw.splitlines()),
        "body_chars": len(body),
    }


def load_all_skills(
    *,
    user_dir: Path | str | None = None,
    builtin_dir: Path | str | None = None,
    include_disabled: bool = True,
    api: Any = None,
) -> list[dict[str, Any]]:
    """Load merged built-in and user skills (user directory overrides built-in)."""
    b_root = Path(builtin_dir) if builtin_dir else BUILTIN_SKILLS_DIR
    u_root = Path(user_dir) if user_dir else resolve_user_skills_dir(api=api)
    with _LOCK:
        disabled = _load_disabled_set(u_root)
        builtins: dict[str, Path] = {}
        if b_root.exists():
            for child in sorted(b_root.iterdir()):
                if child.is_dir() and not child.name.startswith(".") and (child / "SKILL.md").is_file():
                    builtins[child.name] = child
        users: dict[str, Path] = {}
        if u_root.exists():
            for child in sorted(u_root.iterdir()):
                if child.is_dir() and not child.name.startswith(".") and (child / "SKILL.md").is_file():
                    users[child.name] = child

        records: list[dict[str, Any]] = []
        for dir_name in sorted(set(builtins) | set(users), key=str.lower):
            if dir_name in users:
                src = "override" if dir_name in builtins else "custom"
                rec = _read_skill_record(
                    users[dir_name],
                    source=src,
                    disabled=disabled,
                    builtin_dir=builtins.get(dir_name),
                )
            else:
                rec = _read_skill_record(
                    builtins[dir_name],
                    source="builtin",
                    disabled=disabled,
                    builtin_dir=builtins[dir_name],
                )
            if rec is None:
                continue
            if not include_disabled and not rec["enabled"]:
                continue
            records.append(rec)
        return records


def find_skill(
    name: str,
    *,
    user_dir: Path | str | None = None,
    builtin_dir: Path | str | None = None,
    include_disabled: bool = True,
    api: Any = None,
) -> dict[str, Any] | None:
    """Locate one skill by either frontmatter ``name`` or directory name."""
    needle = str(name or "").strip().lower()
    if not needle:
        return None
    for rec in load_all_skills(
        user_dir=user_dir,
        builtin_dir=builtin_dir,
        include_disabled=include_disabled,
        api=api,
    ):
        if needle in {rec["name"].lower(), rec["dir_name"].lower()}:
            return rec
    return None


def _ensure_user_copy(
    name: str,
    *,
    user_dir: Path,
    builtin_dir: Path,
) -> tuple[Path, str]:
    clean_name = validate_skill_name(name)
    target = (user_dir / clean_name).resolve()
    u_resolved = user_dir.expanduser().resolve()
    u_resolved.mkdir(parents=True, exist_ok=True)
    if target.parent != u_resolved:
        raise ValueError("Invalid skill path")
    if target.exists():
        return target, clean_name
    builtin_candidate = builtin_dir / clean_name
    if builtin_candidate.is_dir() and (builtin_candidate / "SKILL.md").is_file():
        shutil.copytree(builtin_candidate, target)
    else:
        target.mkdir(parents=True, exist_ok=True)
    return target, clean_name


def save_skill(
    name: str,
    raw_markdown: str,
    *,
    user_dir: Path | str | None = None,
    builtin_dir: Path | str | None = None,
    api: Any = None,
) -> dict[str, Any]:
    """Create a custom skill or override a built-in skill in ``<data_root>/skills``."""
    clean_name = validate_skill_name(name)
    validate_skill_markdown(raw_markdown, expected_name=clean_name)
    u_root = Path(user_dir) if user_dir else resolve_user_skills_dir(api=api)
    b_root = Path(builtin_dir) if builtin_dir else BUILTIN_SKILLS_DIR
    with _LOCK:
        target, _ = _ensure_user_copy(clean_name, user_dir=u_root, builtin_dir=b_root)
        _atomic_write_bytes(target / "SKILL.md", str(raw_markdown).encode("utf-8"))
    rec = find_skill(clean_name, user_dir=u_root, builtin_dir=b_root, include_disabled=True)
    if rec is None:
        raise RuntimeError("Saved skill could not be reloaded")
    return rec


def delete_skill(
    name: str,
    *,
    user_dir: Path | str | None = None,
    builtin_dir: Path | str | None = None,
    api: Any = None,
) -> dict[str, Any]:
    """Delete a custom skill or revert an overridden skill back to built-in."""
    clean_name = validate_skill_name(name)
    u_root = Path(user_dir) if user_dir else resolve_user_skills_dir(api=api)
    b_root = Path(builtin_dir) if builtin_dir else BUILTIN_SKILLS_DIR
    with _LOCK:
        u_resolved = u_root.expanduser().resolve()
        target = (u_root / clean_name).resolve()
        if target.parent != u_resolved:
            raise ValueError("Invalid skill path")
        if not target.exists():
            raise FileNotFoundError(f"No user copy or override for skill: {clean_name}")
        reverted = (b_root / clean_name).is_dir() and (b_root / clean_name / "SKILL.md").is_file()
        shutil.rmtree(target)
        return {"ok": True, "name": clean_name, "reverted_to_builtin": reverted}


def set_skill_enabled(
    name: str,
    enabled: bool,
    *,
    user_dir: Path | str | None = None,
    builtin_dir: Path | str | None = None,
    api: Any = None,
) -> dict[str, Any]:
    """Persist enabled/disabled state for either built-in or user skills."""
    rec = find_skill(name, user_dir=user_dir, builtin_dir=builtin_dir, include_disabled=True, api=api)
    if rec is None:
        raise FileNotFoundError(f"Skill not found: {name}")
    u_root = Path(user_dir) if user_dir else resolve_user_skills_dir(api=api)
    key = rec["dir_name"].lower()
    with _LOCK:
        u_root.mkdir(parents=True, exist_ok=True)
        disabled = _load_disabled_set(u_root)
        if enabled:
            disabled.discard(key)
            disabled.discard(rec["name"].lower())
        else:
            disabled.add(key)
        _save_disabled_set(u_root, disabled)
    updated = find_skill(rec["dir_name"], user_dir=user_dir, builtin_dir=builtin_dir, include_disabled=True, api=api)
    return updated or rec


def read_skill_file(
    name: str,
    rel_path: str,
    *,
    max_chars: int = 24000,
    offset: int = 0,
    user_dir: Path | str | None = None,
    builtin_dir: Path | str | None = None,
    api: Any = None,
) -> dict[str, Any]:
    """Read one resource file (or SKILL.md) inside a skill directory."""
    rec = find_skill(name, user_dir=user_dir, builtin_dir=builtin_dir, include_disabled=True, api=api)
    if rec is None:
        raise FileNotFoundError(f"Skill not found: {name}")
    clean_rel = validate_resource_relpath(rel_path, allow_skill_md=True)
    target = safe_join_skill_file(Path(rec["dir"]), clean_rel, allow_skill_md=True)
    if not target.is_file():
        raise FileNotFoundError(f"File not found: {clean_rel}")
    raw = target.read_bytes()
    size = len(raw)
    if b"\x00" in raw[:8192]:
        return {
            "ok": True,
            "name": rec["name"],
            "path": clean_rel,
            "is_binary": True,
            "size": size,
            "content": "",
            "offset": 0,
            "end_offset": 0,
            "total_chars": 0,
            "truncated": False,
        }
    text = raw.decode("utf-8", errors="replace")
    total_chars = len(text)
    start = max(0, int(offset or 0))
    limit = max(256, min(int(max_chars or 24000), 200000))
    end = min(total_chars, start + limit)
    return {
        "ok": True,
        "name": rec["name"],
        "path": clean_rel,
        "is_binary": False,
        "size": size,
        "content": text[start:end],
        "offset": start,
        "end_offset": end,
        "total_chars": total_chars,
        "truncated": end < total_chars,
    }


def save_skill_file(
    name: str,
    rel_path: str,
    content: str,
    *,
    user_dir: Path | str | None = None,
    builtin_dir: Path | str | None = None,
    api: Any = None,
) -> dict[str, Any]:
    """Write a text file under ``scripts/``, ``references/``, or ``assets/``."""
    clean_name = validate_skill_name(name)
    clean_rel = validate_resource_relpath(rel_path, allow_skill_md=False)
    data = str(content if content is not None else "").encode("utf-8")
    if len(data) > MAX_TEXT_FILE_BYTES:
        raise ValueError("Resource file exceeds maximum allowed size (2 MiB)")
    u_root = Path(user_dir) if user_dir else resolve_user_skills_dir(api=api)
    b_root = Path(builtin_dir) if builtin_dir else BUILTIN_SKILLS_DIR
    with _LOCK:
        target_dir, _ = _ensure_user_copy(clean_name, user_dir=u_root, builtin_dir=b_root)
        target_file = safe_join_skill_file(target_dir, clean_rel, allow_skill_md=False)
        _atomic_write_bytes(target_file, data)
    return {
        "ok": True,
        "name": clean_name,
        "path": clean_rel,
        "size": len(data),
    }


def delete_skill_file(
    name: str,
    rel_path: str,
    *,
    user_dir: Path | str | None = None,
    builtin_dir: Path | str | None = None,
    api: Any = None,
) -> dict[str, Any]:
    """Delete a file under ``scripts/``, ``references/``, or ``assets/``."""
    clean_name = validate_skill_name(name)
    clean_rel = validate_resource_relpath(rel_path, allow_skill_md=False)
    u_root = Path(user_dir) if user_dir else resolve_user_skills_dir(api=api)
    b_root = Path(builtin_dir) if builtin_dir else BUILTIN_SKILLS_DIR
    with _LOCK:
        target_dir, _ = _ensure_user_copy(clean_name, user_dir=u_root, builtin_dir=b_root)
        target_file = safe_join_skill_file(target_dir, clean_rel, allow_skill_md=False)
        if not target_file.is_file():
            raise FileNotFoundError(f"File not found: {clean_rel}")
        target_file.unlink()
    return {"ok": True, "name": clean_name, "path": clean_rel}


def export_skill_zip(
    name: str,
    *,
    user_dir: Path | str | None = None,
    builtin_dir: Path | str | None = None,
    api: Any = None,
) -> bytes:
    """Export one skill directory (SKILL.md + resources) as a clean zip archive."""
    rec = find_skill(name, user_dir=user_dir, builtin_dir=builtin_dir, include_disabled=True, api=api)
    if rec is None:
        raise FileNotFoundError(f"Skill not found: {name}")
    root = Path(rec["dir"])
    buf = io.BytesIO()
    prefix = rec["dir_name"]
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(root / "SKILL.md", f"{prefix}/SKILL.md")
        for bucket, rels in (rec.get("resources") or {}).items():
            for rel in rels:
                fp = safe_join_skill_file(root, rel, allow_skill_md=False)
                if fp.is_file():
                    zf.write(fp, f"{prefix}/{rel}")
    return buf.getvalue()


def import_skill_zip(
    zip_data: bytes,
    *,
    override_existing: bool = True,
    user_dir: Path | str | None = None,
    builtin_dir: Path | str | None = None,
    api: Any = None,
) -> dict[str, Any]:
    """Safely import a standard Agent Skill zip archive into ``<data_root>/skills``."""
    u_root = Path(user_dir) if user_dir else resolve_user_skills_dir(api=api)
    b_root = Path(builtin_dir) if builtin_dir else BUILTIN_SKILLS_DIR
    with zipfile.ZipFile(io.BytesIO(zip_data), "r") as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if not infos:
            raise ValueError("Zip archive is empty")
        if len(infos) > MAX_IMPORT_FILES:
            raise ValueError(f"Zip archive contains too many files (max {MAX_IMPORT_FILES})")

        entries: list[tuple[zipfile.ZipInfo, str]] = []
        total = 0
        for info in infos:
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise ValueError(f"Symlinks are not allowed in skill archives: {info.filename}")
            norm = info.filename.replace("\\", "/").lstrip("/")
            pure = PurePosixPath(norm)
            if not pure.parts or any(p in {"", ".", ".."} for p in pure.parts):
                raise ValueError(f"Unsafe path in skill archive: {info.filename}")
            if info.file_size > MAX_IMPORT_FILE_BYTES:
                raise ValueError(f"File exceeds size limit: {info.filename}")
            total += int(info.file_size or 0)
            if total > MAX_IMPORT_TOTAL_BYTES:
                raise ValueError("Skill archive exceeds total uncompressed limit (10 MiB)")
            entries.append((info, pure.as_posix()))

        # Detect single top-level directory vs root-level SKILL.md
        top_segments = {PurePosixPath(rel).parts[0] for _, rel in entries}
        has_root_skill = any(rel == "SKILL.md" for _, rel in entries)
        if has_root_skill:
            staged_files = [(info, rel) for info, rel in entries]
            raw_skill_md = next(zf.read(info).decode("utf-8") for info, rel in staged_files if rel == "SKILL.md")
            meta, _ = validate_skill_markdown(raw_skill_md)
            skill_name = validate_skill_name(str(meta.get("name") or ""))
        elif len(top_segments) == 1:
            top = next(iter(top_segments))
            prefix = top + "/"
            staged_files = [(info, rel[len(prefix):]) for info, rel in entries if rel.startswith(prefix)]
            skill_md_items = [info for info, rel in staged_files if rel == "SKILL.md"]
            if not skill_md_items:
                raise ValueError("Skill archive is missing SKILL.md")
            raw_skill_md = zf.read(skill_md_items[0]).decode("utf-8")
            meta, _ = validate_skill_markdown(raw_skill_md, expected_name=top)
            skill_name = validate_skill_name(str(meta.get("name") or top))
        else:
            raise ValueError("Skill archive must contain one skill directory with SKILL.md")

        # Validate all files stay within SKILL.md / scripts / references / assets
        filtered: list[tuple[zipfile.ZipInfo, str]] = []
        for info, rel in staged_files:
            parts = PurePosixPath(rel).parts
            if any(p in _IGNORED_NAMES or p.startswith(".") for p in parts):
                continue
            if PurePosixPath(rel).suffix.lower() in _IGNORED_SUFFIXES:
                continue
            clean_rel = validate_resource_relpath(rel, allow_skill_md=True)
            filtered.append((info, clean_rel))

        with _LOCK:
            u_root.mkdir(parents=True, exist_ok=True)
            u_resolved = u_root.resolve()
            dest = (u_root / skill_name).resolve()
            if dest.parent != u_resolved:
                raise ValueError("Invalid skill destination")
            if dest.exists() and not override_existing:
                raise FileExistsError(f"Skill already exists: {skill_name}")
            staging = u_root / f".import-{uuid.uuid4().hex[:10]}"
            try:
                staging.mkdir(parents=True, exist_ok=True)
                for info, clean_rel in filtered:
                    out_file = safe_join_skill_file(staging, clean_rel, allow_skill_md=True)
                    out_file.parent.mkdir(parents=True, exist_ok=True)
                    out_file.write_bytes(zf.read(info))
                if dest.exists():
                    shutil.rmtree(dest)
                shutil.move(str(staging), str(dest))
            finally:
                if staging.exists():
                    shutil.rmtree(staging, ignore_errors=True)

    rec = find_skill(skill_name, user_dir=u_root, builtin_dir=b_root, include_disabled=True)
    if rec is None:
        raise RuntimeError("Imported skill could not be loaded")
    return rec
