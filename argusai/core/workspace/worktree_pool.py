"""Git worktree isolation pool for parallel multi-agent workspace edits.

Each agent/owner receives an isolated linked worktree under
``<repo_root>/.argusai-worktrees/<safe_id>`` on its own branch so concurrent
agents can edit the same repository without clobbering each other's files or
dirtying the main checkout.

All git operations run via ``subprocess.run(..., shell=False, timeout=...)``
with no network calls and no destructive force operations by default.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Any

WORKTREE_DIR_NAME = ".argusai-worktrees"
DEFAULT_BRANCH_PREFIX = "argusai/agent"
DEFAULT_GIT_TIMEOUT = 30.0

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_MAX_ID_LEN = 128

_REPO_LOCKS_GUARD = threading.Lock()
_REPO_LOCKS: dict[str, threading.Lock] = {}

__all__ = [
    "DEFAULT_BRANCH_PREFIX",
    "DEFAULT_GIT_TIMEOUT",
    "WORKTREE_DIR_NAME",
    "ensure_worktree",
    "git_repo_root",
    "list_worktrees",
    "merge_worktree",
    "remove_worktree",
    "safe_worktree_id",
    "worktree_diff",
]


def _get_repo_lock(repo_root: Path) -> threading.Lock:
    key = str(repo_root.resolve())
    with _REPO_LOCKS_GUARD:
        lock = _REPO_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _REPO_LOCKS[key] = lock
        return lock


def _git_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    return env


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    timeout: float = DEFAULT_GIT_TIMEOUT,
) -> subprocess.CompletedProcess[str]:
    """Execute a git subcommand safely with ``shell=False`` and a timeout."""
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=_git_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        timeout=timeout,
        check=False,
    )


def _run_git_bytes(
    args: list[str],
    *,
    cwd: Path,
    input_bytes: bytes | None = None,
    timeout: float = DEFAULT_GIT_TIMEOUT,
) -> subprocess.CompletedProcess[bytes]:
    """Execute a git subcommand returning raw bytes (used for binary patches)."""
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        env=_git_env(),
        input=input_bytes,
        stdin=subprocess.DEVNULL if input_bytes is None else None,
        capture_output=True,
        shell=False,
        timeout=timeout,
        check=False,
    )


def _format_git_error(proc: subprocess.CompletedProcess[Any], fallback: str) -> str:
    stderr = proc.stderr
    stdout = proc.stdout
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", errors="replace")
    if isinstance(stdout, bytes):
        stdout = stdout.decode("utf-8", errors="replace")
    detail = (stderr or stdout or "").strip()
    return detail or fallback


def safe_worktree_id(owner_id: str) -> str:
    """Validate and return a safe worktree identifier.

    Accepts only ``[A-Za-z0-9._-]+`` identifiers that cannot cause path
    traversal, flag injection, or invalid git branch names.
    """
    if not isinstance(owner_id, str):
        raise ValueError("owner_id must be a string")
    value = owner_id.strip()
    if not value:
        raise ValueError("owner_id must not be empty")
    if len(value) > _MAX_ID_LEN:
        raise ValueError(f"owner_id exceeds maximum length ({_MAX_ID_LEN})")
    if not _SAFE_ID_RE.fullmatch(value):
        raise ValueError(
            "owner_id must contain only ASCII letters, digits, '.', '_', or '-'"
        )
    if value in {".", ".."} or ".." in value:
        raise ValueError("owner_id must not contain path traversal sequences")
    if value.startswith((".", "-")):
        raise ValueError("owner_id must not start with '.' or '-'")
    if value.endswith(".") or value.endswith(".lock"):
        raise ValueError("owner_id must not end with '.' or '.lock'")
    return value


def _validate_branch_prefix(branch_prefix: str) -> str:
    if not isinstance(branch_prefix, str):
        raise ValueError("branch_prefix must be a string")
    cleaned = branch_prefix.strip().strip("/")
    if not cleaned:
        raise ValueError("branch_prefix must not be empty")
    parts = cleaned.split("/")
    for part in parts:
        safe_worktree_id(part)
    return "/".join(parts)


def _validate_ref_arg(ref: str, *, label: str = "base_ref") -> str:
    if not isinstance(ref, str):
        raise ValueError(f"{label} must be a string")
    value = ref.strip()
    if not value:
        raise ValueError(f"{label} must not be empty")
    if value.startswith("-") or "\x00" in value or any(ch.isspace() for ch in value):
        raise ValueError(f"invalid {label}: {ref!r}")
    return value


def _existing_cwd(path: str | Path) -> Path | None:
    try:
        candidate = Path(path).expanduser()
    except (TypeError, ValueError):
        return None
    if candidate.is_file():
        candidate = candidate.parent
    if not candidate.exists() or not candidate.is_dir():
        return None
    return candidate.resolve()


def git_repo_root(path: str | Path) -> Path | None:
    """Return the resolved git repository root for ``path``, or ``None``."""
    cwd = _existing_cwd(path)
    if cwd is None:
        return None
    try:
        proc = _run_git(["rev-parse", "--show-toplevel"], cwd=cwd)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    top = proc.stdout.strip()
    if not top:
        return None
    return Path(top).resolve()


def _resolve_git_dir(repo_root: Path, *, common: bool = False) -> Path | None:
    flag = "--git-common-dir" if common else "--git-dir"
    proc = _run_git(["rev-parse", flag], cwd=repo_root)
    if proc.returncode != 0:
        return None
    raw = proc.stdout.strip()
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = repo_root / p
    return p.resolve()


def _ensure_git_exclude(repo_root: Path, pattern: str = f"{WORKTREE_DIR_NAME}/") -> None:
    """Ensure ``pattern`` is listed in ``<git_common_dir>/info/exclude``."""
    common_dir = _resolve_git_dir(repo_root, common=True)
    if common_dir is None:
        return
    exclude_file = common_dir / "info" / "exclude"
    exclude_file.parent.mkdir(parents=True, exist_ok=True)
    existing = ""
    if exclude_file.exists():
        existing = exclude_file.read_text(encoding="utf-8", errors="replace")
    normalized_targets = {pattern, pattern.rstrip("/"), f"/{pattern}", f"/{pattern.rstrip('/')}"}
    for line in existing.splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and stripped in normalized_targets:
            return
    prefix = ""
    if existing and not existing.endswith("\n"):
        prefix = "\n"
    with exclude_file.open("a", encoding="utf-8") as fh:
        fh.write(f"{prefix}{pattern}\n")


def _parse_porcelain_worktrees(output: str, repo_root: Path) -> list[dict[str, Any]]:
    managed_base = (repo_root / WORKTREE_DIR_NAME).resolve()
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    def _finalize(raw: dict[str, Any], index: int) -> dict[str, Any]:
        wt_path = Path(raw["worktree"]).resolve()
        managed = False
        owner_id: str | None = None
        try:
            rel = wt_path.relative_to(managed_base)
            if len(rel.parts) == 1:
                managed = True
                owner_id = rel.parts[0]
        except ValueError:
            pass
        branch_raw = str(raw.get("branch") or "")
        if branch_raw.startswith("refs/heads/"):
            branch = branch_raw[len("refs/heads/") :]
        else:
            branch = branch_raw
        return {
            "worktree_path": str(wt_path),
            "head": str(raw.get("head") or ""),
            "branch": branch,
            "bare": bool(raw.get("bare")),
            "detached": bool(raw.get("detached")),
            "locked": bool(raw.get("locked")),
            "locked_reason": str(raw.get("locked_reason") or ""),
            "prunable": bool(raw.get("prunable")),
            "prunable_reason": str(raw.get("prunable_reason") or ""),
            "managed": managed,
            "owner_id": owner_id,
            "is_main": index == 0,
        }

    for line in output.splitlines():
        if not line:
            if current is not None and "worktree" in current:
                entries.append(_finalize(current, len(entries)))
            current = None
            continue
        if line.startswith("worktree "):
            if current is not None and "worktree" in current:
                entries.append(_finalize(current, len(entries)))
            current = {"worktree": line[len("worktree ") :]}
            continue
        if current is None:
            continue
        if line.startswith("HEAD "):
            current["head"] = line[len("HEAD ") :]
        elif line.startswith("branch "):
            current["branch"] = line[len("branch ") :]
        elif line == "bare":
            current["bare"] = True
        elif line == "detached":
            current["detached"] = True
        elif line == "locked":
            current["locked"] = True
        elif line.startswith("locked "):
            current["locked"] = True
            current["locked_reason"] = line[len("locked ") :]
        elif line == "prunable":
            current["prunable"] = True
        elif line.startswith("prunable "):
            current["prunable"] = True
            current["prunable_reason"] = line[len("prunable ") :]

    if current is not None and "worktree" in current:
        entries.append(_finalize(current, len(entries)))
    return entries


def _list_worktrees_unlocked(repo_root: Path, *, managed_only: bool = False) -> dict[str, Any]:
    try:
        proc = _run_git(["worktree", "list", "--porcelain"], cwd=repo_root)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "ok": False,
            "repo_root": str(repo_root),
            "worktrees": [],
            "managed_count": 0,
            "error": str(exc),
        }
    if proc.returncode != 0:
        return {
            "ok": False,
            "repo_root": str(repo_root),
            "worktrees": [],
            "managed_count": 0,
            "error": _format_git_error(proc, "failed to list git worktrees"),
        }
    all_entries = _parse_porcelain_worktrees(proc.stdout, repo_root)
    managed_count = sum(1 for item in all_entries if item["managed"])
    entries = [item for item in all_entries if item["managed"]] if managed_only else all_entries
    return {
        "ok": True,
        "repo_root": str(repo_root),
        "worktrees": entries,
        "managed_count": managed_count,
    }


def list_worktrees(repo_path: str | Path, *, managed_only: bool = False) -> dict[str, Any]:
    """Parse ``git worktree list --porcelain`` and tag ArgusAI-managed entries."""
    repo_root = git_repo_root(repo_path)
    if repo_root is None:
        return {
            "ok": False,
            "repo_root": "",
            "worktrees": [],
            "managed_count": 0,
            "error": "not a git repository",
        }
    return _list_worktrees_unlocked(repo_root, managed_only=managed_only)


def _find_managed_entry(
    repo_root: Path,
    safe_id: str,
) -> tuple[dict[str, Any] | None, str | None]:
    listed = _list_worktrees_unlocked(repo_root, managed_only=False)
    if not listed["ok"]:
        return None, str(listed.get("error") or "failed to list git worktrees")
    expected = str((repo_root / WORKTREE_DIR_NAME / safe_id).resolve())
    for entry in listed["worktrees"]:
        if entry["worktree_path"] == expected:
            return entry, None
    return None, None


def _parse_porcelain_status(wt_root: Path) -> tuple[bool, list[str], list[str], str | None]:
    """Return ``(dirty, changed_files, untracked_files, error)``."""
    try:
        proc = _run_git(["status", "--porcelain=v1", "-z", "-uall"], cwd=wt_root)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, [], [], str(exc)
    if proc.returncode != 0:
        return False, [], [], _format_git_error(proc, "git status failed")
    raw = proc.stdout
    if not raw:
        return False, [], [], None
    tokens = raw.split("\x00")
    changed: list[str] = []
    untracked: list[str] = []
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if not entry or len(entry) < 4:
            continue
        code = entry[:2]
        path = entry[3:]
        changed.append(path)
        if code == "??":
            untracked.append(path)
        elif "R" in code or "C" in code:
            # Porcelain -z emits the source path as the next NUL-delimited token.
            if idx < len(tokens):
                idx += 1
    return bool(changed), changed, untracked, None


def ensure_worktree(
    repo_path: str | Path,
    owner_id: str,
    *,
    branch_prefix: str = DEFAULT_BRANCH_PREFIX,
) -> dict[str, Any]:
    """Ensure an isolated linked worktree exists for ``owner_id``."""
    try:
        safe_id = safe_worktree_id(owner_id)
        prefix = _validate_branch_prefix(branch_prefix)
    except ValueError as exc:
        return {
            "ok": False,
            "repo_root": "",
            "worktree_path": "",
            "branch": "",
            "created": False,
            "error": str(exc),
        }

    repo_root = git_repo_root(repo_path)
    if repo_root is None:
        return {
            "ok": False,
            "repo_root": "",
            "worktree_path": "",
            "branch": "",
            "created": False,
            "error": "not a git repository",
        }

    worktree_dir = (repo_root / WORKTREE_DIR_NAME).resolve()
    wt_path = (worktree_dir / safe_id).resolve()
    if not wt_path.is_relative_to(worktree_dir):
        return {
            "ok": False,
            "repo_root": str(repo_root),
            "worktree_path": "",
            "branch": "",
            "created": False,
            "error": "resolved worktree path escapes pool directory",
        }
    branch = f"{prefix}/{safe_id}"

    lock = _get_repo_lock(repo_root)
    with lock:
        try:
            _ensure_git_exclude(repo_root, f"{WORKTREE_DIR_NAME}/")
            entry, list_err = _find_managed_entry(repo_root, safe_id)
            if list_err:
                return {
                    "ok": False,
                    "repo_root": str(repo_root),
                    "worktree_path": str(wt_path),
                    "branch": branch,
                    "created": False,
                    "error": list_err,
                }
            if entry is not None:
                if not entry["prunable"] and wt_path.is_dir() and (wt_path / ".git").exists():
                    return {
                        "ok": True,
                        "repo_root": str(repo_root),
                        "worktree_path": str(wt_path),
                        "branch": str(entry["branch"] or branch),
                        "created": False,
                    }
                _run_git(["worktree", "prune"], cwd=repo_root)

            if wt_path.exists():
                return {
                    "ok": False,
                    "repo_root": str(repo_root),
                    "worktree_path": str(wt_path),
                    "branch": branch,
                    "created": False,
                    "error": "worktree path already exists and is not a registered git worktree",
                }

            head_proc = _run_git(["rev-parse", "--verify", "HEAD"], cwd=repo_root)
            if head_proc.returncode != 0:
                return {
                    "ok": False,
                    "repo_root": str(repo_root),
                    "worktree_path": str(wt_path),
                    "branch": branch,
                    "created": False,
                    "error": _format_git_error(head_proc, "repository has no HEAD commit yet"),
                }

            worktree_dir.mkdir(parents=True, exist_ok=True)
            add_proc = _run_git(
                ["worktree", "add", "-b", branch, str(wt_path), "HEAD"],
                cwd=repo_root,
            )
            if add_proc.returncode != 0:
                return {
                    "ok": False,
                    "repo_root": str(repo_root),
                    "worktree_path": str(wt_path),
                    "branch": branch,
                    "created": False,
                    "error": _format_git_error(add_proc, "failed to create git worktree"),
                }
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "ok": False,
                "repo_root": str(repo_root),
                "worktree_path": str(wt_path),
                "branch": branch,
                "created": False,
                "error": str(exc),
            }

    return {
        "ok": True,
        "repo_root": str(repo_root),
        "worktree_path": str(wt_path),
        "branch": branch,
        "created": True,
    }


def _dedupe_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def worktree_diff(
    worktree_path: str | Path,
    *,
    base_ref: str = "",
    max_chars: int = 200000,
) -> dict[str, Any]:
    """Return committed (vs ``base_ref``) and uncommitted diff summary for a worktree."""
    empty_result: dict[str, Any] = {
        "ok": False,
        "worktree_path": str(worktree_path),
        "branch": "",
        "head": "",
        "dirty": False,
        "files_changed": [],
        "stat": "",
        "diff": "",
        "truncated": False,
    }
    if max_chars < 0:
        max_chars = 0

    wt_root = git_repo_root(worktree_path)
    if wt_root is None:
        empty_result["error"] = "not a git repository or worktree"
        return empty_result
    empty_result["worktree_path"] = str(wt_root)

    try:
        branch_proc = _run_git(["symbolic-ref", "--short", "-q", "HEAD"], cwd=wt_root)
        branch = branch_proc.stdout.strip() if branch_proc.returncode == 0 else ""

        head_proc = _run_git(["rev-parse", "--verify", "HEAD"], cwd=wt_root)
        has_head = head_proc.returncode == 0
        head = head_proc.stdout.strip() if has_head else ""

        dirty, status_files, untracked_files, status_err = _parse_porcelain_status(wt_root)
        if status_err:
            empty_result.update({"branch": branch, "head": head, "error": status_err})
            return empty_result

        diff_target = ""
        if base_ref:
            try:
                clean_ref = _validate_ref_arg(base_ref, label="base_ref")
            except ValueError as exc:
                empty_result.update({"branch": branch, "head": head, "dirty": dirty, "error": str(exc)})
                return empty_result
            if not has_head:
                empty_result.update(
                    {
                        "branch": branch,
                        "head": head,
                        "dirty": dirty,
                        "error": "worktree has no HEAD commit",
                    }
                )
                return empty_result
            mb_proc = _run_git(["merge-base", clean_ref, "HEAD"], cwd=wt_root)
            if mb_proc.returncode != 0:
                empty_result.update(
                    {
                        "branch": branch,
                        "head": head,
                        "dirty": dirty,
                        "error": _format_git_error(mb_proc, f"failed to compute merge-base with {clean_ref}"),
                    }
                )
                return empty_result
            diff_target = mb_proc.stdout.strip()
        elif has_head:
            diff_target = "HEAD"

        if diff_target:
            names_proc = _run_git(["diff", "--name-only", diff_target], cwd=wt_root)
            stat_proc = _run_git(["diff", "--stat", "--no-color", diff_target], cwd=wt_root)
            diff_proc = _run_git(["diff", "--no-color", diff_target], cwd=wt_root)
            if names_proc.returncode != 0 or stat_proc.returncode != 0 or diff_proc.returncode != 0:
                failed = (
                    names_proc
                    if names_proc.returncode != 0
                    else (stat_proc if stat_proc.returncode != 0 else diff_proc)
                )
                empty_result.update(
                    {
                        "branch": branch,
                        "head": head,
                        "dirty": dirty,
                        "error": _format_git_error(failed, "git diff failed"),
                    }
                )
                return empty_result
            diff_names = [line for line in names_proc.stdout.splitlines() if line]
            stat_text = stat_proc.stdout.strip()
            diff_text = diff_proc.stdout
        else:
            staged_names = _run_git(["diff", "--cached", "--name-only"], cwd=wt_root)
            unstaged_names = _run_git(["diff", "--name-only"], cwd=wt_root)
            staged_stat = _run_git(["diff", "--cached", "--stat", "--no-color"], cwd=wt_root)
            unstaged_stat = _run_git(["diff", "--stat", "--no-color"], cwd=wt_root)
            staged_diff = _run_git(["diff", "--cached", "--no-color"], cwd=wt_root)
            unstaged_diff = _run_git(["diff", "--no-color"], cwd=wt_root)
            diff_names = [
                line
                for line in (staged_names.stdout + "\n" + unstaged_names.stdout).splitlines()
                if line
            ]
            stat_text = "\n".join(
                part for part in (staged_stat.stdout.strip(), unstaged_stat.stdout.strip()) if part
            )
            diff_text = "".join(part for part in (staged_diff.stdout, unstaged_diff.stdout) if part)
    except (OSError, subprocess.TimeoutExpired) as exc:
        empty_result["error"] = str(exc)
        return empty_result

    files_changed = _dedupe_preserve([*diff_names, *status_files, *untracked_files])
    if untracked_files:
        untracked_note = "Untracked files:\n" + "\n".join(f"?? {p}" for p in untracked_files)
        stat_text = f"{stat_text}\n{untracked_note}".strip() if stat_text else untracked_note
        diff_text = f"{diff_text}\n# {untracked_note}\n" if diff_text else f"# {untracked_note}\n"

    truncated = False
    if len(diff_text) > max_chars:
        diff_text = diff_text[:max_chars]
        truncated = True

    return {
        "ok": True,
        "worktree_path": str(wt_root),
        "branch": branch,
        "head": head,
        "dirty": dirty,
        "files_changed": files_changed,
        "untracked_files": untracked_files,
        "stat": stat_text,
        "diff": diff_text,
        "truncated": truncated,
    }


def _collect_untracked_patch(wt_root: Path, untracked_files: list[str]) -> tuple[bytes, str | None]:
    chunks: list[bytes] = []
    for rel_path in untracked_files:
        proc = _run_git_bytes(
            ["diff", "--no-index", "--binary", "--no-color", "--", os.devnull, rel_path],
            cwd=wt_root,
        )
        # git diff --no-index exits 1 when the compared files differ, which is expected.
        if proc.returncode not in (0, 1):
            return b"", _format_git_error(proc, f"failed to diff untracked file {rel_path}")
        if proc.stdout:
            chunk = proc.stdout
            if not chunk.endswith(b"\n"):
                chunk += b"\n"
            chunks.append(chunk)
    return b"".join(chunks), None


def _parse_apply_conflict_files(stderr_text: str) -> list[str]:
    files: list[str] = []
    for line in stderr_text.splitlines():
        match = re.match(r"^error:\s+(?:patch failed:\s+)(.+?):\d+$", line.strip())
        if match:
            files.append(match.group(1))
            continue
        match = re.match(r"^error:\s+(.+?):\s+(?:patch does not apply|already exists in working directory)$", line.strip())
        if match:
            files.append(match.group(1))
    return _dedupe_preserve(files)


def _merge_via_merge(repo_root: Path, wt_path: Path, branch: str) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ok": False,
        "repo_root": str(repo_root),
        "worktree_path": str(wt_path),
        "branch": branch,
        "strategy": "merge",
        "conflict": False,
        "conflict_files": [],
    }
    git_dir = _resolve_git_dir(repo_root, common=False)
    if git_dir is not None and (git_dir / "MERGE_HEAD").exists():
        base["error"] = "target repository already has a merge in progress"
        return base
    if not branch:
        base["error"] = "worktree is on a detached HEAD; cannot merge branch"
        return base

    dirty, _, _, status_err = _parse_porcelain_status(wt_path)
    if status_err:
        base["error"] = status_err
        return base
    if dirty:
        base["error"] = "worktree has uncommitted changes; commit them or use strategy='patch'"
        return base

    merge_proc = _run_git(["merge", "--no-edit", branch], cwd=repo_root)
    if merge_proc.returncode == 0:
        head_proc = _run_git(["rev-parse", "HEAD"], cwd=repo_root)
        return {
            "ok": True,
            "repo_root": str(repo_root),
            "worktree_path": str(wt_path),
            "branch": branch,
            "strategy": "merge",
            "conflict": False,
            "conflict_files": [],
            "head": head_proc.stdout.strip() if head_proc.returncode == 0 else "",
            "message": (merge_proc.stdout or "").strip(),
        }

    conflicts_proc = _run_git(["diff", "--name-only", "--diff-filter=U"], cwd=repo_root)
    conflict_files = (
        [line for line in conflicts_proc.stdout.splitlines() if line]
        if conflicts_proc.returncode == 0
        else []
    )
    in_merge = bool(git_dir is not None and (git_dir / "MERGE_HEAD").exists())
    abort_error = ""
    if in_merge or conflict_files:
        abort_proc = _run_git(["merge", "--abort"], cwd=repo_root)
        if abort_proc.returncode != 0:
            abort_error = _format_git_error(abort_proc, "git merge --abort failed")
    err_msg = _format_git_error(merge_proc, "git merge failed")
    if abort_error:
        err_msg = f"{err_msg}; abort error: {abort_error}"
    base["conflict"] = bool(conflict_files or in_merge)
    base["conflict_files"] = conflict_files
    base["aborted"] = bool((in_merge or conflict_files) and not abort_error)
    base["error"] = err_msg
    return base


def _merge_via_patch(repo_root: Path, wt_path: Path, branch: str) -> dict[str, Any]:
    base: dict[str, Any] = {
        "ok": False,
        "repo_root": str(repo_root),
        "worktree_path": str(wt_path),
        "branch": branch,
        "strategy": "patch",
        "conflict": False,
        "conflict_files": [],
        "applied": False,
    }
    repo_head_proc = _run_git(["rev-parse", "--verify", "HEAD"], cwd=repo_root)
    wt_head_proc = _run_git(["rev-parse", "--verify", "HEAD"], cwd=wt_path)
    if repo_head_proc.returncode != 0 or wt_head_proc.returncode != 0:
        base["error"] = "both repository and worktree must have a HEAD commit"
        return base

    mb_proc = _run_git(
        ["merge-base", repo_head_proc.stdout.strip(), wt_head_proc.stdout.strip()],
        cwd=wt_path,
    )
    if mb_proc.returncode != 0:
        base["error"] = _format_git_error(mb_proc, "failed to find merge-base for patch")
        return base
    merge_base = mb_proc.stdout.strip()

    diff_proc = _run_git_bytes(["diff", "--binary", "--no-color", merge_base], cwd=wt_path)
    if diff_proc.returncode != 0:
        base["error"] = _format_git_error(diff_proc, "failed to generate worktree patch")
        return base
    patch_bytes = diff_proc.stdout

    _, _, untracked_files, status_err = _parse_porcelain_status(wt_path)
    if status_err:
        base["error"] = status_err
        return base
    if untracked_files:
        untracked_patch, untracked_err = _collect_untracked_patch(wt_path, untracked_files)
        if untracked_err:
            base["error"] = untracked_err
            return base
        patch_bytes += untracked_patch

    if not patch_bytes.strip():
        return {
            "ok": True,
            "repo_root": str(repo_root),
            "worktree_path": str(wt_path),
            "branch": branch,
            "strategy": "patch",
            "conflict": False,
            "conflict_files": [],
            "applied": False,
            "message": "no changes to apply",
        }

    check_proc = _run_git_bytes(["apply", "--check", "-"], cwd=repo_root, input_bytes=patch_bytes)
    if check_proc.returncode != 0:
        err_msg = _format_git_error(check_proc, "patch check failed")
        base["conflict"] = True
        base["conflict_files"] = _parse_apply_conflict_files(err_msg)
        base["error"] = err_msg
        return base

    apply_proc = _run_git_bytes(["apply", "-"], cwd=repo_root, input_bytes=patch_bytes)
    if apply_proc.returncode != 0:
        err_msg = _format_git_error(apply_proc, "patch apply failed")
        base["conflict"] = True
        base["conflict_files"] = _parse_apply_conflict_files(err_msg)
        base["error"] = err_msg
        return base

    return {
        "ok": True,
        "repo_root": str(repo_root),
        "worktree_path": str(wt_path),
        "branch": branch,
        "strategy": "patch",
        "conflict": False,
        "conflict_files": [],
        "applied": True,
    }


def merge_worktree(
    repo_path: str | Path,
    owner_id: str,
    *,
    strategy: str = "merge",
) -> dict[str, Any]:
    """Integrate changes from an agent's isolated worktree back into ``repo_path``.

    - ``strategy="merge"`` runs ``git merge --no-edit <branch>`` and aborts
      cleanly on conflict, reporting conflicting files.
    - ``strategy="patch"`` builds a binary diff against the merge-base (plus
      any untracked files), verifies with ``git apply --check``, then applies
      with ``git apply``.
    """
    if strategy not in {"merge", "patch"}:
        return {
            "ok": False,
            "repo_root": "",
            "worktree_path": "",
            "branch": "",
            "strategy": strategy,
            "conflict": False,
            "conflict_files": [],
            "error": f"unsupported strategy: {strategy!r} (expected 'merge' or 'patch')",
        }
    try:
        safe_id = safe_worktree_id(owner_id)
    except ValueError as exc:
        return {
            "ok": False,
            "repo_root": "",
            "worktree_path": "",
            "branch": "",
            "strategy": strategy,
            "conflict": False,
            "conflict_files": [],
            "error": str(exc),
        }

    repo_root = git_repo_root(repo_path)
    if repo_root is None:
        return {
            "ok": False,
            "repo_root": "",
            "worktree_path": "",
            "branch": "",
            "strategy": strategy,
            "conflict": False,
            "conflict_files": [],
            "error": "not a git repository",
        }

    lock = _get_repo_lock(repo_root)
    with lock:
        try:
            entry, list_err = _find_managed_entry(repo_root, safe_id)
            if list_err:
                return {
                    "ok": False,
                    "repo_root": str(repo_root),
                    "worktree_path": "",
                    "branch": "",
                    "strategy": strategy,
                    "conflict": False,
                    "conflict_files": [],
                    "error": list_err,
                }
            if entry is None:
                return {
                    "ok": False,
                    "repo_root": str(repo_root),
                    "worktree_path": "",
                    "branch": "",
                    "strategy": strategy,
                    "conflict": False,
                    "conflict_files": [],
                    "error": f"managed worktree not found for owner_id={safe_id!r}",
                }
            wt_path = Path(entry["worktree_path"])
            branch = str(entry["branch"] or "")
            if strategy == "merge":
                return _merge_via_merge(repo_root, wt_path, branch)
            return _merge_via_patch(repo_root, wt_path, branch)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "ok": False,
                "repo_root": str(repo_root),
                "worktree_path": "",
                "branch": "",
                "strategy": strategy,
                "conflict": False,
                "conflict_files": [],
                "error": str(exc),
            }


def remove_worktree(
    repo_path: str | Path,
    owner_id: str,
    *,
    delete_branch: bool = False,
    force: bool = False,
) -> dict[str, Any]:
    """Remove an ArgusAI-managed worktree, refusing dirty removals unless ``force=True``."""
    try:
        safe_id = safe_worktree_id(owner_id)
    except ValueError as exc:
        return {
            "ok": False,
            "repo_root": "",
            "worktree_path": "",
            "branch": "",
            "removed": False,
            "branch_deleted": False,
            "pruned": False,
            "error": str(exc),
        }

    repo_root = git_repo_root(repo_path)
    if repo_root is None:
        return {
            "ok": False,
            "repo_root": "",
            "worktree_path": "",
            "branch": "",
            "removed": False,
            "branch_deleted": False,
            "pruned": False,
            "error": "not a git repository",
        }

    expected_path = (repo_root / WORKTREE_DIR_NAME / safe_id).resolve()
    lock = _get_repo_lock(repo_root)
    with lock:
        try:
            entry, list_err = _find_managed_entry(repo_root, safe_id)
            if list_err:
                return {
                    "ok": False,
                    "repo_root": str(repo_root),
                    "worktree_path": str(expected_path),
                    "branch": "",
                    "removed": False,
                    "branch_deleted": False,
                    "pruned": False,
                    "error": list_err,
                }
            if entry is None:
                prune_proc = _run_git(["worktree", "prune"], cwd=repo_root)
                return {
                    "ok": False,
                    "repo_root": str(repo_root),
                    "worktree_path": str(expected_path),
                    "branch": "",
                    "removed": False,
                    "branch_deleted": False,
                    "pruned": prune_proc.returncode == 0,
                    "error": f"managed worktree not found for owner_id={safe_id!r}",
                }

            wt_path = Path(entry["worktree_path"])
            branch = str(entry["branch"] or "")

            if wt_path.is_dir() and (wt_path / ".git").exists() and not force:
                dirty, _, _, status_err = _parse_porcelain_status(wt_path)
                if status_err:
                    return {
                        "ok": False,
                        "repo_root": str(repo_root),
                        "worktree_path": str(wt_path),
                        "branch": branch,
                        "removed": False,
                        "branch_deleted": False,
                        "pruned": False,
                        "error": status_err,
                    }
                if dirty:
                    return {
                        "ok": False,
                        "repo_root": str(repo_root),
                        "worktree_path": str(wt_path),
                        "branch": branch,
                        "removed": False,
                        "branch_deleted": False,
                        "pruned": False,
                        "dirty": True,
                        "error": "worktree has uncommitted changes; pass force=True to remove",
                    }

            removed = False
            if wt_path.exists():
                cmd = ["worktree", "remove"]
                if force:
                    cmd.append("--force")
                cmd.append(str(wt_path))
                rem_proc = _run_git(cmd, cwd=repo_root)
                if rem_proc.returncode != 0:
                    return {
                        "ok": False,
                        "repo_root": str(repo_root),
                        "worktree_path": str(wt_path),
                        "branch": branch,
                        "removed": False,
                        "branch_deleted": False,
                        "pruned": False,
                        "error": _format_git_error(rem_proc, "git worktree remove failed"),
                    }
                removed = True

            prune_proc = _run_git(["worktree", "prune"], cwd=repo_root)
            pruned = prune_proc.returncode == 0

            branch_deleted = False
            if delete_branch and branch:
                flag = "-D" if force else "-d"
                br_proc = _run_git(["branch", flag, branch], cwd=repo_root)
                if br_proc.returncode != 0:
                    return {
                        "ok": False,
                        "repo_root": str(repo_root),
                        "worktree_path": str(wt_path),
                        "branch": branch,
                        "removed": removed,
                        "branch_deleted": False,
                        "pruned": pruned,
                        "error": _format_git_error(br_proc, f"failed to delete branch {branch}"),
                    }
                branch_deleted = True

            return {
                "ok": True,
                "repo_root": str(repo_root),
                "worktree_path": str(wt_path),
                "branch": branch,
                "removed": removed,
                "branch_deleted": branch_deleted,
                "pruned": pruned,
            }
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "ok": False,
                "repo_root": str(repo_root),
                "worktree_path": str(expected_path),
                "branch": "",
                "removed": False,
                "branch_deleted": False,
                "pruned": False,
                "error": str(exc),
            }
