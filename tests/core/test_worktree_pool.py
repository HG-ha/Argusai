"""Tests for argusai.core.workspace.worktree_pool."""

from __future__ import annotations

import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from argusai.core.workspace.worktree_pool import (
    WORKTREE_DIR_NAME,
    ensure_worktree,
    git_repo_root,
    list_worktrees,
    merge_worktree,
    remove_worktree,
    safe_worktree_id,
    worktree_diff,
)


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@argusai.local")
    _git(repo, "config", "user.name", "ArgusAI Test")
    (repo / "shared.txt").write_text("line1\nline2\nline3\n", encoding="utf-8")
    (repo / "keep.txt").write_text("unchanged\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial commit")
    return repo


def _commit_all(wt: Path, message: str) -> None:
    _git(wt, "config", "user.email", "agent@argusai.local")
    _git(wt, "config", "user.name", "Agent")
    _git(wt, "add", "-A")
    _git(wt, "commit", "-m", message)


@pytest.mark.parametrize(
    "valid_id",
    ["agent1", "codex_task-2", "sub.agent_01", "A-Z_0.9"],
)
def test_safe_worktree_id_accepts_valid(valid_id: str) -> None:
    assert safe_worktree_id(valid_id) == valid_id


@pytest.mark.parametrize(
    "bad_id",
    [
        "",
        "   ",
        ".",
        "..",
        "../escape",
        "a/b",
        "a\\b",
        "foo..bar",
        ".hidden",
        "-flag",
        "trailing.",
        "name.lock",
        "has space",
        "weird$char",
        "x" * 129,
    ],
)
def test_safe_worktree_id_rejects_invalid(bad_id: str) -> None:
    with pytest.raises(ValueError):
        safe_worktree_id(bad_id)


def test_git_repo_root(tmp_path: Path) -> None:
    outside = tmp_path / "not_a_repo"
    outside.mkdir()
    assert git_repo_root(outside) is None
    assert git_repo_root(tmp_path / "does_not_exist") is None

    repo = _init_repo(tmp_path)
    nested = repo / "a" / "b"
    nested.mkdir(parents=True)
    assert git_repo_root(repo) == repo.resolve()
    assert git_repo_root(nested) == repo.resolve()
    assert git_repo_root(repo / "shared.txt") == repo.resolve()


def test_parallel_ensure_isolation_and_exclude(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_a = pool.submit(ensure_worktree, repo, "agent-a")
        fut_b = pool.submit(ensure_worktree, repo, "agent-b")
        res_a = fut_a.result()
        res_b = fut_b.result()

    assert res_a["ok"] is True and res_a["created"] is True
    assert res_b["ok"] is True and res_b["created"] is True
    assert res_a["branch"] == "argusai/agent/agent-a"
    assert res_b["branch"] == "argusai/agent/agent-b"

    wt_a = Path(res_a["worktree_path"])
    wt_b = Path(res_b["worktree_path"])
    assert wt_a != wt_b
    assert wt_a.parent == (repo / WORKTREE_DIR_NAME).resolve()

    # Reusing existing valid worktree returns created=False
    reuse_a = ensure_worktree(repo, "agent-a")
    assert reuse_a["ok"] is True
    assert reuse_a["created"] is False
    assert reuse_a["worktree_path"] == res_a["worktree_path"]
    assert reuse_a["branch"] == res_a["branch"]

    # Edit the same file in both worktrees without clobbering each other or main repo
    (wt_a / "shared.txt").write_text("from-a\nline2\nline3\n", encoding="utf-8")
    (wt_b / "shared.txt").write_text("from-b\nline2\nline3\n", encoding="utf-8")
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "line1\nline2\nline3\n"
    assert (wt_a / "shared.txt").read_text(encoding="utf-8") == "from-a\nline2\nline3\n"
    assert (wt_b / "shared.txt").read_text(encoding="utf-8") == "from-b\nline2\nline3\n"

    # .git/info/exclude hides .argusai-worktrees/ from main repo status
    exclude_text = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert f"{WORKTREE_DIR_NAME}/" in exclude_text.splitlines()
    assert _git(repo, "status", "--porcelain") == ""

    # Ensuring again does not duplicate exclude line
    assert exclude_text.splitlines().count(f"{WORKTREE_DIR_NAME}/") == 1

    # list_worktrees tags managed entries
    listed = list_worktrees(repo)
    assert listed["ok"] is True
    assert listed["managed_count"] == 2
    by_owner = {item["owner_id"]: item for item in listed["worktrees"] if item["managed"]}
    assert set(by_owner.keys()) == {"agent-a", "agent-b"}
    assert sum(1 for item in listed["worktrees"] if item["is_main"]) == 1

    managed_only = list_worktrees(repo, managed_only=True)
    assert len(managed_only["worktrees"]) == 2


def test_worktree_diff_committed_uncommitted_untracked_and_truncate(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    res = ensure_worktree(repo, "diff-agent")
    wt = Path(res["worktree_path"])

    # Committed change on branch
    (wt / "committed.txt").write_text("hello committed\n", encoding="utf-8")
    _commit_all(wt, "add committed file")

    # Uncommitted modification + untracked file
    (wt / "shared.txt").write_text("line1-edited\nline2\nline3\n", encoding="utf-8")
    (wt / "untracked.txt").write_text("new untracked\n", encoding="utf-8")

    diff_res = worktree_diff(wt, base_ref="main")
    assert diff_res["ok"] is True
    assert diff_res["branch"] == "argusai/agent/diff-agent"
    assert diff_res["dirty"] is True
    assert set(diff_res["files_changed"]) >= {"committed.txt", "shared.txt", "untracked.txt"}
    assert "committed.txt" in diff_res["diff"]
    assert "line1-edited" in diff_res["diff"]
    assert "untracked.txt" in diff_res["diff"]
    assert "untracked.txt" in diff_res["stat"]
    assert diff_res["truncated"] is False

    # Truncation check
    small = worktree_diff(wt, base_ref="main", max_chars=40)
    assert small["ok"] is True
    assert small["truncated"] is True
    assert len(small["diff"]) == 40

    # Invalid base_ref option injection rejected
    bad_ref = worktree_diff(wt, base_ref="--output=/tmp/nope")
    assert bad_ref["ok"] is False


def test_merge_worktree_clean_and_conflict_abort(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    res_a = ensure_worktree(repo, "agent-a")
    res_b = ensure_worktree(repo, "agent-b")
    wt_a = Path(res_a["worktree_path"])
    wt_b = Path(res_b["worktree_path"])

    # Dirty worktree refused for merge strategy
    (wt_a / "shared.txt").write_text("a-line1\nline2\nline3\n", encoding="utf-8")
    dirty_merge = merge_worktree(repo, "agent-a", strategy="merge")
    assert dirty_merge["ok"] is False
    assert "uncommitted" in dirty_merge["error"].lower()

    # Commit agent-a and merge cleanly
    _commit_all(wt_a, "agent a edits line1")
    merged_a = merge_worktree(repo, "agent-a", strategy="merge")
    assert merged_a["ok"] is True
    assert merged_a["conflict"] is False
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "a-line1\nline2\nline3\n"

    # Conflicting edit in agent-b triggers clean abort and reports conflict file
    (wt_b / "shared.txt").write_text("b-line1\nline2\nline3\n", encoding="utf-8")
    _commit_all(wt_b, "agent b conflicting edit")
    merged_b = merge_worktree(repo, "agent-b", strategy="merge")
    assert merged_b["ok"] is False
    assert merged_b["conflict"] is True
    assert "shared.txt" in merged_b["conflict_files"]
    assert merged_b["aborted"] is True

    # Main repo remains completely clean with agent-a's content intact
    assert not (repo / ".git" / "MERGE_HEAD").exists()
    assert _git(repo, "status", "--porcelain") == ""
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "a-line1\nline2\nline3\n"


def test_merge_worktree_patch_strategy_and_conflict(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    res = ensure_worktree(repo, "patch-agent")
    wt = Path(res["worktree_path"])

    # Patch handles uncommitted edits and untracked files without committing in worktree
    (wt / "shared.txt").write_text("line1\nline2-patched\nline3\n", encoding="utf-8")
    (wt / "added.txt").write_text("brand new\n", encoding="utf-8")

    patch_res = merge_worktree(repo, "patch-agent", strategy="patch")
    assert patch_res["ok"] is True
    assert patch_res["applied"] is True
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "line1\nline2-patched\nline3\n"
    assert (repo / "added.txt").read_text(encoding="utf-8") == "brand new\n"

    # Conflicting patch fails during --check without altering main repo
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "apply patch")
    (wt / "shared.txt").write_text("line1\nline2-conflict\nline3\n", encoding="utf-8")
    (repo / "shared.txt").write_text("line1\nline2-main\nline3\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "diverge main")

    bad_patch = merge_worktree(repo, "patch-agent", strategy="patch")
    assert bad_patch["ok"] is False
    assert bad_patch["conflict"] is True
    assert (repo / "shared.txt").read_text(encoding="utf-8") == "line1\nline2-main\nline3\n"

    # Invalid strategy rejected
    invalid = merge_worktree(repo, "patch-agent", strategy="rebase-force")
    assert invalid["ok"] is False


def test_remove_worktree_dirty_guard_and_branch_deletion(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    res = ensure_worktree(repo, "cleanup-agent")
    wt = Path(res["worktree_path"])

    # Dirty worktree refused unless force=True
    (wt / "dirty.txt").write_text("uncommitted\n", encoding="utf-8")
    refused = remove_worktree(repo, "cleanup-agent", delete_branch=True)
    assert refused["ok"] is False
    assert refused["dirty"] is True
    assert wt.exists()

    # Commit unmerged change, remove worktree without force: worktree removed, unmerged branch preserved
    _commit_all(wt, "unmerged work")
    partial = remove_worktree(repo, "cleanup-agent", delete_branch=True, force=False)
    assert partial["ok"] is False
    assert partial["removed"] is True
    assert partial["branch_deleted"] is False
    assert not wt.exists()
    assert _git(repo, "branch", "--list", "argusai/agent/cleanup-agent") != ""

    # Clean merged worktree removes both worktree and branch without force
    res2 = ensure_worktree(repo, "merged-agent")
    wt2 = Path(res2["worktree_path"])
    (wt2 / "ok.txt").write_text("done\n", encoding="utf-8")
    _commit_all(wt2, "merged work")
    assert merge_worktree(repo, "merged-agent", strategy="merge")["ok"] is True

    removed = remove_worktree(repo, "merged-agent", delete_branch=True)
    assert removed["ok"] is True
    assert removed["removed"] is True
    assert removed["branch_deleted"] is True
    assert removed["pruned"] is True
    assert not wt2.exists()
    assert _git(repo, "branch", "--list", "argusai/agent/merged-agent") == ""

    # Force removes dirty worktree and unmerged branch when explicitly requested
    res3 = ensure_worktree(repo, "force-agent")
    wt3 = Path(res3["worktree_path"])
    (wt3 / "wip.txt").write_text("wip\n", encoding="utf-8")
    forced = remove_worktree(repo, "force-agent", delete_branch=True, force=True)
    assert forced["ok"] is True
    assert forced["removed"] is True
    assert forced["branch_deleted"] is True
    assert not wt3.exists()


def test_ensure_and_remove_reject_traversal(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    assert ensure_worktree(repo, "../evil")["ok"] is False
    assert merge_worktree(repo, "../evil")["ok"] is False
    assert remove_worktree(repo, "../evil")["ok"] is False
    assert ensure_worktree(repo, "ok-agent", branch_prefix="../bad")["ok"] is False
    assert ensure_worktree(tmp_path, "ok-agent")["ok"] is False
