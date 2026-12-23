"""Assistant tool executors for Agent Skills (load, read resources, run scripts)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from .common import *

_MAX_SCRIPT_OUTPUT_CHARS = 32_000
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]{3,}")


def _search_terms(query: str) -> tuple[list[str], list[str]]:
    """Split query into exact terms plus CJK bigrams for unspaced Chinese queries."""
    raw = str(query or "").strip().lower()
    if not raw:
        return [], []
    exact = [t for t in raw.split() if t]
    bigrams: list[str] = []
    seen = set(exact)
    for token in exact:
        for run in _CJK_RUN_RE.findall(token):
            for i in range(len(run) - 1):
                bg = run[i : i + 2]
                if bg not in seen:
                    seen.add(bg)
                    bigrams.append(bg)
    return exact, bigrams


def _load_project_skills(api: Any = None, *, include_disabled: bool = True) -> list[dict[str, Any]]:
    from argusai.core.assistant.skill_store import load_all_skills

    return load_all_skills(api=api, include_disabled=include_disabled)


def skill_list(api: Any, include_disabled: bool = False, **kwargs: Any) -> dict[str, Any]:
    """List Agent skills available to ArgusAI's assistant."""
    skills = _load_project_skills(api=api, include_disabled=bool(include_disabled))
    if not include_disabled:
        skills = [
            s for s in skills
            if s.get("enabled", True)
            and s.get("user_invocable", True)
            and not s.get("disable_model_invocation")
        ]
    summaries = [
        {
            "name": s["name"],
            "description": s["description"],
            "source": s.get("source", "builtin"),
            "enabled": bool(s.get("enabled", True)),
            "path": s["path"],
            "body_chars": len(s.get("body") or ""),
            "has_scripts": bool(s.get("has_scripts")),
            "has_references": bool(s.get("has_references")),
            "has_assets": bool(s.get("has_assets")),
        }
        for s in skills
    ]
    return {"ok": True, "count": len(summaries), "skills": summaries}


def skill_search(
    api: Any,
    query: str = "",
    limit: int = 8,
    include_disabled: bool = False,
    **kwargs: Any,
) -> dict[str, Any]:
    """Search Agent skills by name, description, and body text (CJK-friendly)."""
    exact_terms, cjk_bigrams = _search_terms(query)
    skills = _load_project_skills(api=api, include_disabled=bool(include_disabled))
    if not include_disabled:
        skills = [
            s for s in skills
            if s.get("enabled", True)
            and s.get("user_invocable", True)
            and not s.get("disable_model_invocation")
        ]
    matches = []
    for skill in skills:
        hay_name = str(skill.get("name") or "").lower()
        hay_desc = str(skill.get("description") or "").lower()
        hay_body = str(skill.get("body") or "").lower()
        if not exact_terms and not cjk_bigrams:
            score = 1
        else:
            score = 0
            for term in exact_terms:
                if term in hay_name:
                    score += 8
                if term in hay_desc:
                    score += 4
                if term in hay_body:
                    score += 1
            for bg in cjk_bigrams:
                if bg in hay_name:
                    score += 3
                if bg in hay_desc:
                    score += 2
                if bg in hay_body:
                    score += 1
        if score <= 0:
            continue
        body = skill.get("body") or ""
        matches.append({
            "name": skill["name"],
            "description": skill["description"],
            "source": skill.get("source", "builtin"),
            "path": skill["path"],
            "score": score,
            "body_preview": body[:500],
            "body_chars": len(body),
            "resources": skill.get("resources") or {"scripts": [], "references": [], "assets": []},
        })
    matches.sort(key=lambda x: (-int(x["score"]), str(x["name"])))
    max_items = _safe_int(limit, 8, 1, 50)
    return {"ok": True, "query": query, "count": len(matches), "skills": matches[:max_items]}


def skill_read(
    api: Any,
    name: str = "",
    max_chars: int = 24000,
    offset: int = 0,
    line_offset: int = 0,
    line_limit: int = 0,
    heading: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    """Read one Agent skill body by name, with char, line, or heading slicing."""
    from argusai.core.assistant.skill_store import find_skill

    needle = str(name or "").strip()
    if not needle:
        return {"ok": False, "error": "name is required"}
    skill = find_skill(needle, api=api, include_disabled=True)
    if skill is None:
        return {"ok": False, "error": "skill not found", "name": name}
    body = str(skill.get("body") or "")
    total_chars = len(body)
    lines = body.splitlines(keepends=True)
    total_lines = len(lines)

    selected_heading = ""
    line_start: int | None = None
    line_end: int | None = None
    char_start = max(0, int(offset or 0))
    char_end = min(total_chars, char_start + _safe_int(max_chars, 24000, 256, 100000))

    if str(heading or "").strip():
        selected_heading = str(heading or "").strip()
        found = _skill_heading_slice(lines, selected_heading)
        if not found:
            return {
                "ok": False,
                "error": "heading not found",
                "name": skill["name"],
                "heading": selected_heading,
                "headings": _skill_headings(lines),
            }
        line_start, line_end = found
        char_start = sum(len(line) for line in lines[:line_start])
        char_end = sum(len(line) for line in lines[:line_end])
    elif int(line_limit or 0) > 0:
        line_start = max(0, int(line_offset or 0))
        line_count = _safe_int(line_limit, 120, 1, 2000)
        line_end = min(total_lines, line_start + line_count)
        char_start = sum(len(line) for line in lines[:line_start])
        char_end = sum(len(line) for line in lines[:line_end])

    out_body = body[char_start:char_end]
    return {
        "ok": True,
        "name": skill["name"],
        "description": skill["description"],
        "source": skill.get("source", "builtin"),
        "enabled": bool(skill.get("enabled", True)),
        "path": skill["path"],
        "body": out_body,
        "offset": char_start,
        "end_offset": char_end,
        "total_chars": total_chars,
        "line_start": line_start,
        "line_end": line_end,
        "total_lines": total_lines,
        "heading": selected_heading,
        "truncated": char_end < total_chars,
        "more": char_end < total_chars,
        "resources": skill.get("resources") or {"scripts": [], "references": [], "assets": []},
    }


def skill_read_resource(
    api: Any,
    name: str = "",
    path: str = "",
    max_chars: int = 24000,
    offset: int = 0,
    **kwargs: Any,
) -> dict[str, Any]:
    """Read one text file under a skill's scripts/, references/, or assets/ folder."""
    from argusai.core.assistant.skill_store import read_skill_file

    skill_name = str(name or "").strip()
    rel = str(path or "").strip()
    if not skill_name or not rel:
        return {"ok": False, "error": "name and path are required"}
    try:
        return read_skill_file(
            skill_name,
            rel,
            max_chars=_safe_int(max_chars, 24000, 256, 100000),
            offset=max(0, int(offset or 0)),
            api=api,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc), "name": skill_name, "path": rel}


def _resolve_script_command(
    target: Path,
    args: list[str],
    *,
    path_env: str | None = None,
) -> list[str]:
    suffix = target.suffix.lower()
    if suffix == ".py":
        from argusai.core.infra.runtime_exec import is_frozen_runtime
        from argusai.core.workspace.session_sandbox import _base_python_command

        managed_cmd = _base_python_command("")
        if managed_cmd:
            return [*managed_cmd, str(target), *args]
        if not is_frozen_runtime():
            return [sys.executable, str(target), *args]
        raise RuntimeError(
            "Managed Python runtime is not installed. "
            "Install the managed Python runtime in Settings -> Sandbox runtimes "
            "(or via runtime_install(runtime='python')) before running .py skill scripts."
        )
    if path_env is None:
        from argusai.core.agent_runtimes.discovery import effective_runtime_path

        search_path = effective_runtime_path()
    else:
        search_path = path_env
    if suffix in {".js", ".mjs", ".cjs"}:
        node = shutil.which("node", path=search_path)
        if not node:
            raise RuntimeError("node executable not found on PATH")
        return [node, str(target), *args]
    if suffix == ".sh":
        shell: str | None = None
        if os.name == "nt":
            from argusai.core.workspace.session_sandbox import find_bash_executable

            shell = find_bash_executable()
        if not shell:
            shell = shutil.which("bash", path=search_path) or shutil.which("sh", path=search_path)
        if not shell:
            raise RuntimeError("bash/sh executable not found on PATH")
        return [shell, str(target), *args]
    if suffix == ".ps1":
        pwsh = shutil.which("pwsh", path=search_path) or shutil.which("powershell", path=search_path)
        if not pwsh:
            raise RuntimeError("pwsh/powershell executable not found on PATH")
        return [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(target), *args]
    raise ValueError(f"Unsupported skill script extension: {suffix or '<none>'}")


def _resolve_script_cwd(api: Any, session_id: str) -> tuple[Path, tempfile.TemporaryDirectory[str] | None]:
    if session_id:
        try:
            from argusai.core.paths import PathManager

            data_root = None
            settings_mgr = getattr(api, "settings_mgr", None)
            if settings_mgr is not None:
                snap = settings_mgr.get()
                data_root = getattr(snap, "data_root", None) or None
            return PathManager(data_root=data_root).assistant_sandbox(session_id), None
        except Exception:
            pass
    tmp = tempfile.TemporaryDirectory(prefix="argusai-skill-script-")
    return Path(tmp.name), tmp


def skill_run_script(
    api: Any,
    name: str = "",
    script: str = "",
    args: list[str] | None = None,
    timeout_seconds: int = 60,
    **kwargs: Any,
) -> dict[str, Any]:
    """Run one script from a skill's scripts/ directory with session sandbox as cwd."""
    from argusai.core.assistant.skill_store import find_skill, safe_join_skill_file
    from argusai.core.infra.shell_proxy_inject import apply_shell_proxy_injection

    skill_name = str(name or "").strip()
    raw_script = str(script or "").strip().replace("\\", "/")
    if not skill_name or not raw_script:
        return {"ok": False, "error": "name and script are required"}
    if not raw_script.startswith("scripts/"):
        raw_script = f"scripts/{raw_script}"
    rec = find_skill(skill_name, api=api, include_disabled=False)
    if rec is None:
        return {"ok": False, "error": "skill not found or disabled", "name": skill_name}
    skill_dir = Path(rec["dir"])
    try:
        target = safe_join_skill_file(skill_dir, raw_script, allow_skill_md=False)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "name": skill_name, "script": raw_script}
    if not target.is_file():
        return {"ok": False, "error": f"script not found: {raw_script}", "name": skill_name}
    arg_list = [str(x) for x in (args or [])] if isinstance(args, list) else []
    from argusai.core.agent_runtimes.discovery import effective_runtime_path

    runtime_path = effective_runtime_path()
    try:
        cmd = _resolve_script_command(target, arg_list, path_env=runtime_path)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "name": skill_name, "script": raw_script}

    timeout = _safe_int(timeout_seconds, 60, 1, 300)
    session_id = str(kwargs.get("_session_id") or kwargs.get("session_id") or "").strip()
    cwd, tmp_ctx = _resolve_script_cwd(api, session_id)
    try:
        base_env = {
            **os.environ,
            "PATH": runtime_path,
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "ARGUSAI_SKILL_DIR": str(skill_dir),
            "ARGUSAI_SESSION_SANDBOX": str(cwd),
        }
        env, _ = apply_shell_proxy_injection(base_env)
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
        )
        stdout = (proc.stdout or "")[:_MAX_SCRIPT_OUTPUT_CHARS]
        stderr = (proc.stderr or "")[:_MAX_SCRIPT_OUTPUT_CHARS]
        return {
            "ok": proc.returncode == 0,
            "exit_code": int(proc.returncode),
            "timed_out": False,
            "name": rec["name"],
            "script": raw_script,
            "stdout": stdout,
            "stderr": stderr,
            "stdout_truncated": len(proc.stdout or "") > _MAX_SCRIPT_OUTPUT_CHARS,
            "stderr_truncated": len(proc.stderr or "") > _MAX_SCRIPT_OUTPUT_CHARS,
            "cwd": str(cwd),
        }
    except subprocess.TimeoutExpired as exc:
        stdout = (exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))[:_MAX_SCRIPT_OUTPUT_CHARS]
        stderr = (exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""))[:_MAX_SCRIPT_OUTPUT_CHARS]
        return {
            "ok": False,
            "exit_code": -1,
            "timed_out": True,
            "name": rec["name"],
            "script": raw_script,
            "stdout": stdout,
            "stderr": stderr,
            "error": f"script timed out after {timeout}s",
            "cwd": str(cwd),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc), "name": skill_name, "script": raw_script}
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def _after_skill_mutation(api: Any, user_dir: Path) -> None:
    from argusai.core.assistant.skill_store import set_active_user_skills_dir
    from argusai.core.assistant.skills import reload_skills

    set_active_user_skills_dir(user_dir)
    reload_skills(user_dir=user_dir)
    try:
        from argusai.gui.live_push import push_ui

        push_ui("skills", {"reason": "updated"})
    except Exception:
        pass


def skill_save(
    api: Any,
    name: str = "",
    description: str = "",
    body: str = "",
    raw: str = "",
    trigger_keywords: list[str] | None = None,
    trigger_tools: list[str] | None = None,
    inject_priority: int = 0,
    disable_model_invocation: bool = False,
    user_invocable: bool = True,
    **kwargs: Any,
) -> dict[str, Any]:
    """Create a custom Agent skill or override a built-in skill in user data_root."""
    from argusai.core.assistant.skill_store import (
        compose_skill_markdown,
        resolve_user_skills_dir,
        save_skill,
    )

    skill_name = str(name or "").strip()
    if not skill_name:
        return {"ok": False, "error": "name is required"}
    try:
        user_dir = resolve_user_skills_dir(api=api)
        if str(raw or "").strip():
            markdown = str(raw)
        else:
            markdown = compose_skill_markdown(
                name=skill_name,
                description=str(description or "").strip(),
                body=str(body or ""),
                trigger_keywords=list(trigger_keywords or []),
                trigger_tools=list(trigger_tools or []),
                inject_priority=int(inject_priority or 0),
                disable_model_invocation=bool(disable_model_invocation),
                user_invocable=user_invocable is not False,
            )
        rec = save_skill(skill_name, markdown, user_dir=user_dir)
        _after_skill_mutation(api, user_dir)
        return {
            "ok": True,
            "name": rec["name"],
            "source": rec["source"],
            "path": rec["path"],
            "enabled": bool(rec.get("enabled", True)),
            "line_count": rec["line_count"],
            "resources": rec["resources"],
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc), "name": skill_name}


def skill_save_file(
    api: Any,
    name: str = "",
    path: str = "",
    content: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    """Write a text file under a skill's scripts/, references/, or assets/ folder."""
    from argusai.core.assistant.skill_store import resolve_user_skills_dir, save_skill_file

    skill_name = str(name or "").strip()
    rel = str(path or "").strip()
    if not skill_name or not rel:
        return {"ok": False, "error": "name and path are required"}
    try:
        user_dir = resolve_user_skills_dir(api=api)
        res = save_skill_file(skill_name, rel, str(content or ""), user_dir=user_dir)
        _after_skill_mutation(api, user_dir)
        return res
    except Exception as exc:
        return {"ok": False, "error": str(exc), "name": skill_name, "path": rel}


def skill_delete(
    api: Any,
    name: str = "",
    path: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    """Delete a custom skill, revert an override to built-in, or remove one resource file."""
    from argusai.core.assistant.skill_store import (
        delete_skill,
        delete_skill_file,
        resolve_user_skills_dir,
    )

    skill_name = str(name or "").strip()
    rel = str(path or "").strip()
    if not skill_name:
        return {"ok": False, "error": "name is required"}
    try:
        user_dir = resolve_user_skills_dir(api=api)
        res = (
            delete_skill_file(skill_name, rel, user_dir=user_dir)
            if rel
            else delete_skill(skill_name, user_dir=user_dir)
        )
        _after_skill_mutation(api, user_dir)
        return res
    except Exception as exc:
        return {"ok": False, "error": str(exc), "name": skill_name, "path": rel}


def skill_set_enabled(
    api: Any,
    name: str = "",
    enabled: bool = True,
    **kwargs: Any,
) -> dict[str, Any]:
    """Enable or disable a built-in, overridden, or custom Agent skill."""
    from argusai.core.assistant.skill_store import resolve_user_skills_dir, set_skill_enabled

    skill_name = str(name or "").strip()
    if not skill_name:
        return {"ok": False, "error": "name is required"}
    try:
        user_dir = resolve_user_skills_dir(api=api)
        rec = set_skill_enabled(skill_name, bool(enabled), user_dir=user_dir)
        _after_skill_mutation(api, user_dir)
        return {
            "ok": True,
            "name": rec["name"],
            "source": rec["source"],
            "enabled": bool(rec.get("enabled", True)),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc), "name": skill_name}


def _installed_skill_source_map(api: Any) -> dict[str, str]:
    mapping: dict[str, str] = {}
    try:
        for rec in _load_project_skills(api=api, include_disabled=True):
            src = str(rec.get("source") or "builtin")
            mapping[str(rec.get("dir_name") or "").lower()] = src
            mapping[str(rec.get("name") or "").lower()] = src
    except Exception:
        pass
    return mapping


def skill_marketplace_search(
    api: Any,
    source: str = "skills_sh",
    query: str = "",
    limit: int = 20,
    **kwargs: Any,
) -> dict[str, Any]:
    """Search public Agent Skills from skills.sh or list skills in a GitHub owner/repo."""
    from argusai.core.infra import skill_registry

    try:
        capped = _safe_int(limit, 20, 1, 50)
        res = skill_registry.search_skill_marketplace(
            source=str(source or "skills_sh"),
            query=str(query or ""),
            limit=capped,
        )
        installed = _installed_skill_source_map(api)
        for item in res.get("skills") or []:
            key = str(item.get("skill_id") or item.get("name") or "").lower()
            item["installed_source"] = installed.get(key, "")
        return res
    except Exception as exc:
        return {"ok": False, "error": str(exc), "skills": []}


def skill_marketplace_preview(
    api: Any,
    repo: str = "",
    skill_id: str = "",
    skill_path: str = "",
    source: str = "skills_sh",
    max_chars: int = 24000,
    offset: int = 0,
    **kwargs: Any,
) -> dict[str, Any]:
    """Fetch and preview a remote SKILL.md and its scripts/references/assets before installing."""
    from argusai.core.infra import skill_registry

    clean_repo = str(repo or "").strip()
    clean_id = str(skill_id or "").strip()
    if not clean_repo or not clean_id:
        return {"ok": False, "error": "repo and skill_id are required"}
    try:
        res = skill_registry.fetch_marketplace_skill_preview(
            repo=clean_repo,
            skill_id=clean_id,
            skill_path=str(skill_path or ""),
            source=str(source or "skills_sh"),
        )
        body = str(res.get("body") or "")
        start = max(0, int(offset or 0))
        limit = _safe_int(max_chars, 24000, 256, 100000)
        end = min(len(body), start + limit)
        installed = _installed_skill_source_map(api)
        name_key = str(res.get("name") or "").lower()
        id_key = str(res.get("skill_id") or "").lower()
        res["body"] = body[start:end]
        res["offset"] = start
        res["end_offset"] = end
        res["total_chars"] = len(body)
        res["truncated"] = end < len(body)
        res["raw"] = ""  # Avoid duplicating full SKILL.md content in model context.
        res["installed_source"] = installed.get(name_key) or installed.get(id_key) or ""
        return res
    except Exception as exc:
        return {"ok": False, "error": str(exc), "repo": clean_repo, "skill_id": clean_id}


def skill_marketplace_install(
    api: Any,
    repo: str = "",
    skill_id: str = "",
    skill_path: str = "",
    source: str = "skills_sh",
    override_existing: bool = True,
    **kwargs: Any,
) -> dict[str, Any]:
    """Download and install a remote skill into user data_root (never executes scripts)."""
    from argusai.core.assistant.skill_store import resolve_user_skills_dir
    from argusai.core.infra import skill_registry

    _ = source  # Reserved for future marketplace backends.
    clean_repo = str(repo or "").strip()
    clean_id = str(skill_id or "").strip()
    if not clean_repo or not clean_id:
        return {"ok": False, "error": "repo and skill_id are required"}
    try:
        user_dir = resolve_user_skills_dir(api=api)
        rec = skill_registry.install_marketplace_skill(
            repo=clean_repo,
            skill_id=clean_id,
            skill_path=str(skill_path or ""),
            override_existing=bool(override_existing),
            user_dir=user_dir,
        )
        _after_skill_mutation(api, user_dir)
        out: dict[str, Any] = {
            "ok": True,
            "name": rec["name"],
            "source": rec["source"],
            "path": rec["path"],
            "enabled": bool(rec.get("enabled", True)),
            "has_scripts": bool(rec.get("has_scripts")),
            "line_count": rec["line_count"],
            "resources": rec["resources"],
        }
        if rec.get("has_scripts"):
            out["script_review_warning"] = (
                "Installed skill contains executable files under scripts/. "
                "Review them with skill_read_resource before running via skill_run_script."
            )
        return out
    except Exception as exc:
        return {"ok": False, "error": str(exc), "repo": clean_repo, "skill_id": clean_id}


def _skill_heading_level(line: str) -> int:
    stripped = line.lstrip()
    if not stripped.startswith("#"):
        return 0
    hashes = len(stripped) - len(stripped.lstrip("#"))
    if hashes > 6 or len(stripped) <= hashes or stripped[hashes] != " ":
        return 0
    return hashes


def _skill_heading_text(line: str) -> str:
    level = _skill_heading_level(line)
    if not level:
        return ""
    return line.lstrip()[level:].strip().strip("#").strip()


def _skill_heading_slice(lines: list[str], heading: str) -> tuple[int, int] | None:
    needle = heading.strip().lower()
    for idx, line in enumerate(lines):
        level = _skill_heading_level(line)
        if not level:
            continue
        text = _skill_heading_text(line)
        if text.lower() != needle:
            continue
        end = len(lines)
        for j in range(idx + 1, len(lines)):
            next_level = _skill_heading_level(lines[j])
            if next_level and next_level <= level:
                end = j
                break
        return idx, end
    return None


def _skill_headings(lines: list[str]) -> list[dict[str, Any]]:
    out = []
    for idx, line in enumerate(lines):
        level = _skill_heading_level(line)
        if level:
            out.append({"line": idx, "level": level, "title": _skill_heading_text(line)})
    return out[:200]
