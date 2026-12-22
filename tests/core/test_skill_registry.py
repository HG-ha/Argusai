"""Tests for skill_registry (skills.sh search, GitHub tree discovery, preview, safe install)."""

from __future__ import annotations

from pathlib import Path

import pytest

from argusai.core.assistant import skill_store
from argusai.core.infra import skill_registry


def test_parse_github_repo_accepts_slug_and_url_and_blocks_bad_inputs() -> None:
    assert skill_registry.parse_github_repo("cloudflare/security-audit-skill") == "cloudflare/security-audit-skill"
    assert skill_registry.parse_github_repo("https://github.com/addyosmani/agent-skills") == "addyosmani/agent-skills"
    assert skill_registry.parse_github_repo("https://github.com/vercel-labs/agent-skills.git") == "vercel-labs/agent-skills"
    assert skill_registry.parse_github_repo("https://github.com/owner/repo/tree/main/skills/foo") == "owner/repo"

    for bad in [
        "",
        "only-one-segment",
        "../escape",
        "https://evil.example.com/owner/repo",
        "file:///etc/passwd",
        "owner/repo/extra",
    ]:
        with pytest.raises(ValueError):
            skill_registry.parse_github_repo(bad)


def test_search_skills_sh_defaults_short_query_and_normalizes_entries() -> None:
    seen_urls: list[str] = []

    def fake_json(url: str) -> dict:
        seen_urls.append(url)
        return {
            "skills": [
                {
                    "id": "cloudflare/security-audit-skill/security-audit",
                    "source": "cloudflare/security-audit-skill",
                    "skillId": "security-audit",
                    "name": "security-audit",
                    "installs": 12345,
                },
                {
                    "id": "bad-entry",
                    "source": "not-a-valid-repo",
                    "skillId": "bad",
                    "name": "bad",
                    "installs": 1,
                },
            ]
        }

    res = skill_registry.search_skills_sh("a", limit=200, json_requester=fake_json)
    assert res["ok"] is True
    assert res["effective_query"] == "security"
    assert "q=security" in seen_urls[0]
    assert "limit=100" in seen_urls[0]
    assert len(res["skills"]) == 1
    assert res["skills"][0]["repo"] == "cloudflare/security-audit-skill"
    assert res["skills"][0]["installs"] == 12345


def test_github_discovery_preview_and_safe_install(tmp_path: Path) -> None:
    tree_payload = {
        "truncated": False,
        "tree": [
            {"type": "blob", "path": "skills/demo-audit/SKILL.md", "size": 120},
            {"type": "blob", "path": "skills/demo-audit/ATTACK-CLASSES.md", "size": 60},
            {"type": "blob", "path": "skills/demo-audit/README.md", "size": 25},
            {"type": "blob", "path": "skills/demo-audit/references/guide.md", "size": 40},
            {"type": "blob", "path": "skills/demo-audit/scripts/check.py", "size": 30},
            {"type": "blob", "path": "skills/demo-audit/scripts/.hidden.py", "size": 10},
            {"type": "blob", "path": "skills/demo-audit/other/ignored.txt", "size": 10},
            {"type": "blob", "path": "README.md", "size": 50},
        ],
    }
    raw_files = {
        "skills/demo-audit/SKILL.md": (
            "---\nname: demo-audit\ndescription: Demo remote audit skill\n---\n\n# Demo Audit\n\nStep 1.\n"
        ).encode("utf-8"),
        "skills/demo-audit/ATTACK-CLASSES.md": b"# Attack Classes\n",
        "skills/demo-audit/references/guide.md": b"Guide content\n",
        "skills/demo-audit/scripts/check.py": b"print('ok')\n",
    }

    def fake_json(url: str) -> dict:
        assert url == "https://api.github.com/repos/example/skills-repo/git/trees/HEAD?recursive=1"
        return tree_payload

    def fake_bytes(url: str) -> bytes:
        prefix = "https://raw.githubusercontent.com/example/skills-repo/HEAD/"
        assert url.startswith(prefix)
        return raw_files[url[len(prefix):]]

    listed = skill_registry.list_github_repo_skills(
        "https://github.com/example/skills-repo",
        json_requester=fake_json,
    )
    assert listed["ok"] is True
    assert listed["count"] == 1
    item = listed["skills"][0]
    assert item["skill_id"] == "demo-audit"
    assert item["has_scripts"] is True
    assert item["scripts_count"] == 1
    assert item["references_count"] == 2

    preview = skill_registry.fetch_marketplace_skill_preview(
        "example/skills-repo",
        "demo-audit",
        json_requester=fake_json,
        bytes_requester=fake_bytes,
    )
    assert preview["ok"] is True
    assert preview["name"] == "demo-audit"
    assert preview["scripts"] == ["scripts/check.py"]
    assert preview["references"] == ["references/ATTACK-CLASSES.md", "references/guide.md"]
    assert preview["validation_error"] == ""

    user_dir = tmp_path / "user"
    builtin_dir = tmp_path / "builtin"
    installed = skill_registry.install_marketplace_skill(
        "example/skills-repo",
        "demo-audit",
        user_dir=user_dir,
        builtin_dir=builtin_dir,
        json_requester=fake_json,
        bytes_requester=fake_bytes,
    )
    assert installed["name"] == "demo-audit"
    assert installed["source"] == "custom"
    assert installed["resources"]["scripts"] == ["scripts/check.py"]
    assert installed["resources"]["references"] == ["references/ATTACK-CLASSES.md", "references/guide.md"]
    assert (user_dir / "demo-audit" / "scripts" / "check.py").is_file()
    assert (user_dir / "demo-audit" / "references" / "ATTACK-CLASSES.md").is_file()
    assert not (user_dir / "demo-audit" / "references" / "README.md").exists()
    assert not (user_dir / "demo-audit" / "scripts" / ".hidden.py").exists()
    assert not (user_dir / "demo-audit" / "other").exists()


def test_read_url_bytes_blocks_non_allowlisted_host() -> None:
    with pytest.raises(ValueError, match="non-allowlisted"):
        skill_registry._read_url_bytes("https://evil.example.com/SKILL.md", max_bytes=1024)
    with pytest.raises(ValueError, match="non-allowlisted"):
        skill_registry._read_url_bytes("http://skills.sh/api/search?q=security", max_bytes=1024)


def test_install_rejects_invalid_frontmatter(tmp_path: Path) -> None:
    tree_payload = {"tree": [{"type": "blob", "path": "SKILL.md", "size": 50}]}

    def fake_json(url: str) -> dict:
        return tree_payload

    def fake_bytes(url: str) -> bytes:
        return b"---\nname: broken\n---\nmissing description\n"

    with pytest.raises(ValueError, match="description"):
        skill_registry.install_marketplace_skill(
            "example/broken",
            "broken",
            user_dir=tmp_path / "user",
            builtin_dir=tmp_path / "builtin",
            json_requester=fake_json,
            bytes_requester=fake_bytes,
        )
