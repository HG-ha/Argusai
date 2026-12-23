"""Tests for the unified two-layer skill store, resource reading, and script execution."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from argusai.core.assistant import skill_store
from argusai.core.assistant.skills import (
    _SKILL_DOCS,
    _skill_catalogue_index,
    reload_skills,
)
from argusai.core.assistant.streaming import _CONFIRM_TOOLS, _NO_AUTO_APPROVE_TOOLS
from argusai.core.assistant.tools import build_tool_registry
from argusai.core.tools import skills as skill_tools


def _fake_api(tmp_path: Path):
    data_root = tmp_path / "data"
    data_root.mkdir(parents=True, exist_ok=True)
    return SimpleNamespace(
        settings_mgr=SimpleNamespace(
            get=lambda: SimpleNamespace(data_root=str(data_root)),
        ),
    )


def test_builtin_override_revert_and_disable(tmp_path: Path) -> None:
    builtin = tmp_path / "builtin"
    user = tmp_path / "user"
    b_dir = builtin / "demo-skill"
    (b_dir / "references").mkdir(parents=True)
    (b_dir / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: builtin desc\n---\n\nBuiltin body\n",
        encoding="utf-8",
    )
    (b_dir / "references" / "note.md").write_text("builtin note", encoding="utf-8")

    # Built-in loaded cleanly
    items = skill_store.load_all_skills(user_dir=user, builtin_dir=builtin)
    assert len(items) == 1
    assert items[0]["source"] == "builtin"
    assert items[0]["resources"]["references"] == ["references/note.md"]

    # Save override into user dir without touching built-in
    raw_override = skill_store.compose_skill_markdown(
        name="demo-skill",
        description="user override desc",
        body="Override body",
        trigger_keywords=[r"\bdemo\b"],
        trigger_tools=["target_map_get"],
    )
    saved = skill_store.save_skill("demo-skill", raw_override, user_dir=user, builtin_dir=builtin)
    assert saved["source"] == "override"
    assert saved["description"] == "user override desc"
    assert "builtin desc" in (b_dir / "SKILL.md").read_text(encoding="utf-8")
    # Bundled resource copied into override directory
    assert saved["resources"]["references"] == ["references/note.md"]

    # Disable & verify reload hides it from catalogue index
    skill_store.set_skill_enabled("demo-skill", False, user_dir=user, builtin_dir=builtin)
    assert not skill_store.load_all_skills(user_dir=user, builtin_dir=builtin, include_disabled=False)

    # Revert back to built-in
    res = skill_store.delete_skill("demo-skill", user_dir=user, builtin_dir=builtin)
    assert res["reverted_to_builtin"] is True
    after = skill_store.find_skill("demo-skill", user_dir=user, builtin_dir=builtin)
    assert after is not None
    assert after["source"] == "builtin"
    assert after["description"] == "builtin desc"


def test_validation_and_traversal_guards(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        skill_store.validate_skill_name("../escape")
    with pytest.raises(ValueError):
        skill_store.validate_skill_name("a/b")
    with pytest.raises(ValueError):
        skill_store.validate_resource_relpath("../SKILL.md")
    with pytest.raises(ValueError):
        skill_store.validate_resource_relpath("other/file.txt")
    with pytest.raises(ValueError):
        skill_store.validate_resource_relpath("scripts/.hidden.py")
    with pytest.raises(ValueError):
        skill_store.validate_skill_markdown("---\nname: bad\n---\nno desc")
    with pytest.raises(ValueError):
        skill_store.validate_skill_markdown(
            "---\nname: bad\ndescription: ok\ntrigger-keywords:\n  - '[unclosed'\n---\nbody"
        )

    skill_dir = tmp_path / "safe"
    (skill_dir / "scripts").mkdir(parents=True)
    outside = tmp_path / "secret.txt"
    outside.write_text("nope", encoding="utf-8")
    link = skill_dir / "scripts" / "escape.py"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable in this environment")
    with pytest.raises(ValueError):
        skill_store.safe_join_skill_file(skill_dir, "scripts/escape.py")


def test_zip_export_import_and_zip_slip_rejection(tmp_path: Path) -> None:
    user = tmp_path / "user"
    builtin = tmp_path / "builtin"
    raw = skill_store.compose_skill_markdown(
        name="pack-demo",
        description="Packaged skill",
        body="# Hello\n",
    )
    skill_store.save_skill("pack-demo", raw, user_dir=user, builtin_dir=builtin)
    skill_store.save_skill_file("pack-demo", "scripts/hello.py", "print('hi')\n", user_dir=user, builtin_dir=builtin)
    archive = skill_store.export_skill_zip("pack-demo", user_dir=user, builtin_dir=builtin)

    # Import into fresh user root
    user2 = tmp_path / "user2"
    imported = skill_store.import_skill_zip(archive, user_dir=user2, builtin_dir=builtin)
    assert imported["name"] == "pack-demo"
    assert imported["has_scripts"] is True
    assert imported["resources"]["scripts"] == ["scripts/hello.py"]

    # Zip-slip archive must be rejected
    evil_buf = io.BytesIO()
    with zipfile.ZipFile(evil_buf, "w") as zf:
        zf.writestr("../evil/SKILL.md", "---\nname: evil\ndescription: x\n---\nhi")
    with pytest.raises(ValueError):
        skill_store.import_skill_zip(evil_buf.getvalue(), user_dir=user2, builtin_dir=builtin)


def test_skill_read_resource_and_run_script(tmp_path: Path) -> None:
    api = _fake_api(tmp_path)
    user_dir = skill_store.resolve_user_skills_dir(api=api)
    raw = skill_store.compose_skill_markdown(
        name="runner-demo",
        description="Skill with helper script",
        body="Use scripts/echo_args.py",
    )
    skill_store.save_skill("runner-demo", raw, user_dir=user_dir)
    skill_store.save_skill_file(
        "runner-demo",
        "references/detail.md",
        "Reference text",
        user_dir=user_dir,
    )
    skill_store.save_skill_file(
        "runner-demo",
        "scripts/echo_args.py",
        (
            "import os, sys, json\n"
            "print(json.dumps({'args': sys.argv[1:], 'cwd': os.getcwd(), 'skill': os.environ.get('ARGUSAI_SKILL_DIR')}))\n"
        ),
        user_dir=user_dir,
    )

    read_res = skill_tools.skill_read(api, name="runner-demo")
    assert read_res["ok"] is True
    assert read_res["resources"]["scripts"] == ["scripts/echo_args.py"]
    assert read_res["resources"]["references"] == ["references/detail.md"]

    ref_res = skill_tools.skill_read_resource(api, name="runner-demo", path="references/detail.md")
    assert ref_res["ok"] is True
    assert ref_res["content"] == "Reference text"

    bad_ref = skill_tools.skill_read_resource(api, name="runner-demo", path="../SKILL.md")
    assert bad_ref["ok"] is False

    run_res = skill_tools.skill_run_script(
        api,
        name="runner-demo",
        script="echo_args.py",
        args=["--flag", "value"],
        _session_id="sess-test",
    )
    assert run_res["ok"] is True
    assert run_res["exit_code"] == 0
    assert "--flag" in run_res["stdout"]
    assert "sess-test.sandbox" in run_res["stdout"]

    bad_script = skill_tools.skill_run_script(api, name="runner-demo", script="../SKILL.md")
    assert bad_script["ok"] is False


def test_builtin_js_reverse_reference_and_tool_policy(tmp_path: Path) -> None:
    api = _fake_api(tmp_path)
    reg = build_tool_registry(api=api, allow_web_search=True)
    assert "skill_read_resource" in reg._tools
    assert "skill_run_script" in reg._tools
    assert reg._tools["skill_run_script"].risk == "high"
    assert "skill_run_script" in _CONFIRM_TOOLS
    assert "skill_run_script" not in _NO_AUTO_APPROVE_TOOLS

    read_res = skill_tools.skill_read(api, name="js-reverse")
    assert read_res["ok"] is True
    assert "references/recipes-and-hooks.md" in read_res["resources"]["references"]
    ref = skill_tools.skill_read_resource(api, name="js-reverse", path="references/recipes-and-hooks.md")
    assert ref["ok"] is True
    assert "Built-in Hook Recipes" in ref["content"]

    # Ensure hot reload picks up live user directory cleanly and restores afterwards
    prev_user = skill_store._ACTIVE_USER_DIR
    try:
        user_dir = skill_store.resolve_user_skills_dir(api=api)
        skill_store.save_skill(
            "hot-skill",
            skill_store.compose_skill_markdown(name="hot-skill", description="Hot reload test", body="Body"),
            user_dir=user_dir,
        )
        skill_store.set_active_user_skills_dir(user_dir)
        reload_skills(user_dir=user_dir)
        assert any(s.name == "hot-skill" for s in _SKILL_DOCS)
        assert "`hot-skill`" in _skill_catalogue_index()
        from argusai.core.assistant.skills import _skills_playbook_section

        section = _skills_playbook_section("")
        assert "### Full skill catalogue" in section
        assert "`hot-skill`" in section
    finally:
        skill_store.set_active_user_skills_dir(prev_user)
        reload_skills(user_dir=prev_user)


def test_skill_search_cjk_bigrams_and_cli_skills(tmp_path: Path, monkeypatch) -> None:
    from typer.testing import CliRunner

    from argusai.cli.commands import skills as skills_cli

    api = _fake_api(tmp_path)
    user_dir = skill_store.resolve_user_skills_dir(api=api)
    skill_store.save_skill(
        "cjk-demo",
        skill_store.compose_skill_markdown(
            name="cjk-demo",
            description="用于分析资产脑图与接口越权排查",
            body="检查多租户隔离与关系图谱",
        ),
        user_dir=user_dir,
    )
    res = skill_tools.skill_search(api, query="资产脑图越权")
    assert res["ok"] is True
    assert any(item["name"] == "cjk-demo" for item in res["skills"])

    class _MockApi:
        def list_skills(self, include_disabled: bool = True):
            return {"ok": True, "skills": [{"name": "cjk-demo", "source": "custom", "enabled": True, "description": "demo"}], "root": str(user_dir)}

        def shutdown_background_services(self) -> None:
            pass

    monkeypatch.setattr(skills_cli, "headless_api", lambda: _MockApi())
    cli_res = CliRunner().invoke(skills_cli.app, ["list", "--json"])
    assert cli_res.exit_code == 0, cli_res.output
    assert "cjk-demo" in cli_res.output


def test_agent_skill_management_tools_and_policy(tmp_path: Path, monkeypatch) -> None:
    from argusai.gui import live_push

    prev_user = skill_store._ACTIVE_USER_DIR
    try:
        events: list[tuple[str, dict]] = []
        api = _fake_api(tmp_path)
        monkeypatch.setattr(live_push, "push_ui", lambda ch, payload=None: events.append((ch, payload or {})))
        reg = build_tool_registry(api=api, allow_web_search=True)
        for name in ("skill_save", "skill_save_file", "skill_delete", "skill_set_enabled"):
            assert name in reg._tools
            assert name in _CONFIRM_TOOLS
            assert name not in _NO_AUTO_APPROVE_TOOLS
        assert reg._tools["skill_save"].risk == "high"
        assert reg._tools["skill_save_file"].risk == "high"
        assert reg._tools["skill_delete"].risk == "high"

        saved = skill_tools.skill_save(
            api,
            name="agent-made",
            description="Created by the main Agent",
            body="## Steps\n\n1. Check headers.",
            trigger_keywords=[r"\bagent-made\b"],
        )
        assert saved["ok"] is True
        assert saved["source"] == "custom"
        assert any(s.name == "agent-made" for s in _SKILL_DOCS)
        assert events and events[-1][0] == "skills"

        sf = skill_tools.skill_save_file(api, name="agent-made", path="references/notes.md", content="extra ref")
        assert sf["ok"] is True
        rf = skill_tools.skill_read_resource(api, name="agent-made", path="references/notes.md")
        assert rf["ok"] is True and rf["content"] == "extra ref"

        dis = skill_tools.skill_set_enabled(api, name="agent-made", enabled=False)
        assert dis["ok"] is True and dis["enabled"] is False
        assert "`agent-made`" not in _skill_catalogue_index()

        df = skill_tools.skill_delete(api, name="agent-made", path="references/notes.md")
        assert df["ok"] is True
        d = skill_tools.skill_delete(api, name="agent-made")
        assert d["ok"] is True
        assert not any(s.name == "agent-made" for s in _SKILL_DOCS)
    finally:
        skill_store.set_active_user_skills_dir(prev_user)
        reload_skills(user_dir=prev_user)


def test_agent_skill_marketplace_tools_and_policy(tmp_path: Path, monkeypatch) -> None:
    from argusai.core.assistant.subagent import _AGENT_CONTROL_TOOLS
    from argusai.core.infra import skill_registry
    from argusai.gui import live_push

    prev_user = skill_store._ACTIVE_USER_DIR
    try:
        events: list[tuple[str, dict]] = []
        api = _fake_api(tmp_path)
        monkeypatch.setattr(live_push, "push_ui", lambda ch, payload=None: events.append((ch, payload or {})))
        reg = build_tool_registry(api=api, allow_web_search=True)

        assert "skill_marketplace_search" in reg._tools
        assert "skill_marketplace_preview" in reg._tools
        assert "skill_marketplace_install" in reg._tools
        assert reg._tools["skill_marketplace_search"].risk == "low"
        assert reg._tools["skill_marketplace_preview"].risk == "low"
        assert reg._tools["skill_marketplace_install"].risk == "high"
        assert "skill_marketplace_search" not in _CONFIRM_TOOLS
        assert "skill_marketplace_preview" not in _CONFIRM_TOOLS
        assert "skill_marketplace_install" in _CONFIRM_TOOLS
        assert "skill_marketplace_install" not in _NO_AUTO_APPROVE_TOOLS
        assert "skill_marketplace_install" in _AGENT_CONTROL_TOOLS

        monkeypatch.setattr(
            skill_registry,
            "search_skill_marketplace",
            lambda source="skills_sh", query="", limit=20: {
                "ok": True,
                "source": source,
                "skills": [{"source": source, "repo": "acme/sec", "skill_id": "js-reverse", "name": "js-reverse"}],
            },
        )
        found = skill_tools.skill_marketplace_search(api, query="reverse")
        assert found["ok"] is True
        assert found["skills"][0]["installed_source"] == "builtin"

        monkeypatch.setattr(
            skill_registry,
            "fetch_marketplace_skill_preview",
            lambda repo, skill_id, skill_path="", source="skills_sh": {
                "ok": True,
                "source": source,
                "repo": repo,
                "skill_id": skill_id,
                "name": skill_id,
                "description": "Remote preview",
                "body": "Body text " * 40,
                "raw": "---\nname: x\n---\nraw",
                "scripts": ["scripts/run.py"],
                "references": [],
                "assets": [],
                "has_scripts": True,
            },
        )
        prev = skill_tools.skill_marketplace_preview(api, repo="acme/sec", skill_id="mkt-demo", max_chars=256)
        assert prev["ok"] is True
        assert prev["truncated"] is True
        assert prev["raw"] == ""
        assert prev["has_scripts"] is True

        def fake_install(repo, skill_id, skill_path="", override_existing=True, user_dir=None, **kw):
            raw = skill_store.compose_skill_markdown(
                name=skill_id,
                description="Installed from marketplace",
                body="# Installed\n",
            )
            skill_store.save_skill(skill_id, raw, user_dir=user_dir)
            skill_store.save_skill_file(skill_id, "scripts/run.py", "print('hi')\n", user_dir=user_dir)
            return skill_store.find_skill(skill_id, user_dir=user_dir)

        monkeypatch.setattr(skill_registry, "install_marketplace_skill", fake_install)
        inst = skill_tools.skill_marketplace_install(api, repo="acme/sec", skill_id="mkt-demo")
        assert inst["ok"] is True
        assert inst["has_scripts"] is True
        assert "script_review_warning" in inst
        assert any(s.name == "mkt-demo" for s in _SKILL_DOCS)
        assert events and events[-1][0] == "skills"
    finally:
        skill_store.set_active_user_skills_dir(prev_user)
        reload_skills(user_dir=prev_user)
