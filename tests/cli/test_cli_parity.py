"""Regression tests for CLI parity across skills, team, agent, proxy, map, and doctor."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from typer.testing import CliRunner

from argusai.cli.commands import agent as agent_cli
from argusai.cli.commands import map_cmd, proxy as proxy_cli, team as team_cli
from argusai.cli.shell import dispatch


def test_team_acp_worktree_and_single_member_stop(monkeypatch) -> None:
    calls: list[tuple[str, tuple]] = []

    class _FakeApi:
        def list_teams(self):
            return {"ok": True, "teams": [{"team_id": "t1", "name": "Alpha"}]}

        def get_team(self, team_id: str):
            return {
                "ok": True,
                "team": {
                    "team_id": "t1",
                    "name": "Alpha",
                    "members": [{"agent_id": "a1", "role": "coder"}],
                },
            }

        def add_team_member(self, team_id: str, payload: dict):
            calls.append(("add", (team_id, payload)))
            return {"ok": True, "agent": {"agent_id": "a2", "role": payload["role"]}}

        def stop_team_members(self, team_id: str, agent_ids=None):
            calls.append(("stop", (team_id, agent_ids)))
            return {"ok": True, "stopped": agent_ids or ["a1"], "stopped_count": 1}

        def get_team_member_diff(self, team_id: str, agent_id: str):
            calls.append(("diff", (team_id, agent_id)))
            return {"ok": True, "diff": "+hello"}

        def merge_team_member_worktree(self, team_id: str, agent_id: str, strategy: str = "merge"):
            calls.append(("merge", (team_id, agent_id, strategy)))
            return {"ok": True}

        def cleanup_team_member_worktree(self, team_id: str, agent_id: str, delete_branch: bool = False):
            calls.append(("cleanup", (team_id, agent_id, delete_branch)))
            return {"ok": True}

        def shutdown_background_services(self) -> None:
            pass

    monkeypatch.setattr(team_cli, "headless_api", lambda: _FakeApi())
    runner = CliRunner()

    r1 = runner.invoke(
        team_cli.app,
        ["add-member", "t1", "--role", "coder", "--objective", "fix bug", "--backend", "acp", "--runtime-id", "codex-acp", "--worktree", "--json"],
    )
    assert r1.exit_code == 0, r1.output
    assert calls[0][1][1]["backend"] == "acp"
    assert calls[0][1][1]["runtime_id"] == "codex-acp"
    assert calls[0][1][1]["use_worktree"] is True

    r2 = runner.invoke(team_cli.app, ["stop", "t1", "--member", "coder", "--json"])
    assert r2.exit_code == 0, r2.output
    assert calls[1] == ("stop", ("t1", ["a1"]))

    r3 = runner.invoke(team_cli.app, ["diff", "t1", "coder", "--json"])
    assert r3.exit_code == 0 and "+hello" in r3.output

    r4 = runner.invoke(team_cli.app, ["merge", "t1", "coder", "--strategy", "patch", "--json"])
    assert r4.exit_code == 0 and calls[3] == ("merge", ("t1", "a1", "patch"))

    r5 = runner.invoke(team_cli.app, ["cleanup", "t1", "coder", "--delete-branch", "--json"])
    assert r5.exit_code == 0 and calls[4] == ("cleanup", ("t1", "a1", True))


def test_agent_warm_and_map_export(tmp_path: Path, monkeypatch) -> None:
    class _FakeAgentApi:
        def list_acp_warm_runtimes(self):
            return {"ok": True, "runtimes": [{"runtime_id": "codex-acp", "session_id": "s1", "alive": True, "idle_seconds": 4.2}]}

        def shutdown_background_services(self) -> None:
            pass

    monkeypatch.setattr(agent_cli, "headless_api", lambda: _FakeAgentApi())
    r = CliRunner().invoke(agent_cli.app, ["warm", "--json"])
    assert r.exit_code == 0 and "codex-acp" in r.output

    class _FakeMapApi:
        def get_target_map(self, params: dict):
            return {
                "ok": True,
                "has_map": True,
                "case_id": "c1",
                "stats": {"total_nodes": 1, "total_edges": 0},
                "nodes": [{"id": "n1", "kind": "host", "status": "confirmed", "label": "api.example.com"}],
                "markdown": "# Map\n- api.example.com\n",
            }

        def shutdown_background_services(self) -> None:
            pass

    monkeypatch.setattr(map_cmd, "headless_api", lambda: _FakeMapApi())
    out = tmp_path / "map.md"
    rm = CliRunner().invoke(map_cmd.app, ["export", "-o", str(out), "--case", "c1", "--json"])
    assert rm.exit_code == 0, rm.output
    assert "api.example.com" in out.read_text(encoding="utf-8")


def test_proxy_outbound_set_status_clear(tmp_path: Path, monkeypatch) -> None:
    from argusai.core.settings import SettingsManager

    mgr = SettingsManager(path=tmp_path / "settings.json")
    monkeypatch.setattr("argusai.core.settings.SettingsManager", lambda *a, **kw: mgr)
    runner = CliRunner()

    r_set = runner.invoke(
        proxy_cli.app,
        ["outbound", "set", "--mode", "custom", "--url", "socks5h://user:secret@127.0.0.1:1080", "--no-shell", "--json"],
    )
    assert r_set.exit_code == 0, r_set.output
    assert "secret" not in r_set.output

    r_ai = runner.invoke(proxy_cli.app, ["outbound", "ai", "--mode", "system", "--json"])
    assert r_ai.exit_code == 0, r_ai.output

    r_st = runner.invoke(proxy_cli.app, ["outbound", "status", "--json"])
    assert r_st.exit_code == 0, r_st.output
    assert "secret" not in r_st.output
    assert json.loads(r_st.output)["outbound_proxy"]["apply_to_shell"] is False

    r_clr = runner.invoke(proxy_cli.app, ["outbound", "clear", "--json"])
    assert r_clr.exit_code == 0 and mgr.get().outbound_proxy.mode == "direct"


def test_repl_skills_and_map_commands() -> None:
    api = SimpleNamespace(
        list_skills=lambda inc=True: {"ok": True, "skills": [{"name": "js-reverse", "source": "builtin", "enabled": True, "has_references": True, "description": "JS rev"}]},
        set_skill_enabled=lambda name, en: {"ok": True, "skill": {"name": name, "enabled": en}},
        get_skill=lambda name: {"ok": True, "skill": {"raw": "---\nname: js-reverse\n---\nbody"}},
        get_target_map=lambda params: {"ok": True, "has_map": True, "case_id": "c1", "stats": {"total_nodes": 1, "total_edges": 0}, "nodes": [{"id": "n1", "kind": "host", "status": "confirmed", "label": "app.example.com"}]},
    )
    res_list = dispatch(api, "s1", "/skills list")
    assert res_list.handled is True and any("js-reverse" in l for l in res_list.lines)

    res_dis = dispatch(api, "s1", "/skills disable js-reverse")
    assert res_dis.handled is True and any("disabled" in l for l in res_dis.lines)

    res_map = dispatch(api, "s1", "/map")
    assert res_map.handled is True and any("app.example.com" in l for l in res_map.lines)
