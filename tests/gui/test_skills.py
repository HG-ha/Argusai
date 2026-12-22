"""GUI bridge tests for SkillsMixin and api.js contract parity."""

from __future__ import annotations

import re
from pathlib import Path
from types import SimpleNamespace

from argusai.core.assistant import skill_store
from argusai.core.assistant.skills import reload_skills
from argusai.gui import Api
from argusai.gui.skills import SkillsMixin


class _FakeSkillsHost(SkillsMixin):
    def __init__(self, data_root: Path) -> None:
        self.settings_mgr = SimpleNamespace(
            get=lambda: SimpleNamespace(data_root=str(data_root)),
        )
        self.events: list[tuple[str, dict]] = []

    def _emit_live_event(self, channel: str, payload: dict) -> None:
        self.events.append((channel, payload))


def test_gui_skills_mixin_crud_and_zip(tmp_path: Path) -> None:
    prev = skill_store._ACTIVE_USER_DIR
    try:
        host = _FakeSkillsHost(tmp_path / "data")
        listed = host.list_skills(True)
        assert listed["ok"] is True
        assert any(s["name"] == "js-reverse" for s in listed["skills"])

        created = host.save_skill({
            "name": "gui-demo",
            "description": "Created from GUI test",
            "trigger_keywords": [r"\bgui-demo\b"],
            "trigger_tools": ["target_map_get"],
            "body": "# GUI Demo\n\nStep 1",
        })
        assert created["ok"] is True
        assert created["skill"]["source"] == "custom"
        assert host.events and host.events[-1][0] == "skills"

        saved_file = host.save_skill_file("gui-demo", "scripts/check.py", "print('ok')\n")
        assert saved_file["ok"] is True
        read_file = host.read_skill_file("gui-demo", "scripts/check.py")
        assert read_file["ok"] is True
        assert "print('ok')" in read_file["content"]

        exported = host.export_skill_zip("gui-demo")
        assert exported["ok"] is True
        assert exported["filename"] == "gui-demo.zip"

        toggled = host.set_skill_enabled("gui-demo", False)
        assert toggled["ok"] is True
        assert toggled["skill"]["enabled"] is False

        deleted_file = host.delete_skill_file("gui-demo", "scripts/check.py")
        assert deleted_file["ok"] is True

        deleted = host.delete_skill("gui-demo")
        assert deleted["ok"] is True
        assert deleted["reverted_to_builtin"] is False

        reimported = host.import_skill_zip(exported["data_base64"], True)
        assert reimported["ok"] is True
        assert reimported["skill"]["name"] == "gui-demo"
        assert reimported["skill"]["has_scripts"] is True
        host.delete_skill("gui-demo")
    finally:
        skill_store.set_active_user_skills_dir(prev)
        reload_skills(user_dir=prev)


def test_gui_skill_api_contract_matches_api_js() -> None:
    api_js = Path("argusai/webui/src/api.js").read_text(encoding="utf-8")
    section = api_js.split("// Agent Skills", 1)[1].split("// User-level", 1)[0]
    section = section.split("setUiContext:", 1)[0]
    methods = re.findall(r'call\("([a-z0-9_]+)"', section)
    assert methods
    for name in methods:
        assert hasattr(Api, name), f"Missing Api.{name} referenced in api.js"


def test_gui_skill_marketplace_bridge_annotates_installed(tmp_path: Path, monkeypatch) -> None:
    from argusai.core.infra import skill_registry

    host = _FakeSkillsHost(tmp_path / "data")
    monkeypatch.setattr(
        skill_registry,
        "search_skill_marketplace",
        lambda source="skills_sh", query="", limit=40: {
            "ok": True,
            "source": source,
            "skills": [{"source": source, "repo": "a/b", "skill_id": "js-reverse", "name": "js-reverse"}],
        },
    )
    res = host.search_skill_marketplace("skills_sh", "reverse", 20)
    assert res["ok"] is True
    assert res["skills"][0]["installed_source"] == "builtin"

    monkeypatch.setattr(
        skill_registry,
        "fetch_marketplace_skill_preview",
        lambda repo, skill_id, skill_path="", source="skills_sh": {
            "ok": True,
            "source": source,
            "repo": repo,
            "skill_id": skill_id,
            "name": skill_id,
            "description": "Preview",
        },
    )
    prev = host.preview_marketplace_skill("skills_sh", "a/b", "js-reverse", "")
    assert prev["ok"] is True
    assert prev["installed_source"] == "builtin"
