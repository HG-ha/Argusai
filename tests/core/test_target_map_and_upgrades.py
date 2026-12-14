"""Regression tests for Case Target Asset & Relation Map, resident tools, and engine upgrades."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from argusai.core.agent_runtimes.tool_broker import ACP_CORE_TOOL_NAMES, advertised_mcp_tool_names
from argusai.core.assistant import AssistantSession
from argusai.core.assistant.skills import ALWAYS_LOADED_TOOLS, _build_system_prompt
from argusai.core.assistant.streaming import _CONFIRM_TOOLS, tool_kind
from argusai.core.assistant.tools import build_tool_registry
from argusai.core.security.auth_flow import _looks_like_business_denial
from argusai.core.security.web_replay import _merge_vault_session, diff_responses
from argusai.core.tools.case_mcp import case_codec_register, target_map_get, target_map_upsert
from argusai.core.tools.sandbox_code import codebase_entrypoints, codebase_scope_set
from argusai.core.workspace.cases import CaseStore
from argusai.core.workspace.target_map import (
    passive_feed_target_map_from_tool,
    run_case_codec_hook,
)
from argusai.gui import Api
from argusai.gui.assistant_sessions import AssistantSessionsMixin

ROOT = Path(__file__).resolve().parents[2]
MINDMAP_PARSE = ROOT / "argusai" / "webui" / "src" / "components" / "assistant" / "mindmapParse.js"
GRAPH_ENGINE = ROOT / "argusai" / "webui" / "src" / "components" / "targetMapGraphEngine.js"
NODE = shutil.which("node")


class _FakeApi(AssistantSessionsMixin):
    def __init__(self, tmp_path: Path) -> None:
        self._root = tmp_path
        self.settings_mgr = SimpleNamespace(
            get=lambda: SimpleNamespace(
                data_root=str(tmp_path / "data"),
                sessions_dir=str(tmp_path / "sessions"),
                assistant_enable_web_search=False,
            )
        )
        self._assistant_sessions: dict[str, AssistantSession] = {}
        self._tasks_map: dict[str, Any] = {}
        self.tasks = SimpleNamespace(get=lambda tid: self._tasks_map.get(tid))

    def _session_path(self, sid: str) -> Path:
        p = self._root / "sessions" / f"{sid}.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p


def test_resident_target_map_tools_and_taxonomy(tmp_path: Path) -> None:
    api = _FakeApi(tmp_path)
    reg = build_tool_registry(api, session_id="sess-1")

    for name in ("target_map_get", "target_map_upsert"):
        assert name in ALWAYS_LOADED_TOOLS
        assert name in ACP_CORE_TOOL_NAMES
        assert name in advertised_mcp_tool_names(reg)
        assert name not in _CONFIRM_TOOLS
        assert tool_kind(name) == "control"
        tool = reg.get(name)
        assert tool is not None
        assert tool.risk == "low"
        assert tool.dedupe is False

    codec_tool = reg.get("case_codec_register")
    assert codec_tool is not None
    assert codec_tool.risk == "high"
    assert "case_codec_register" in _CONFIRM_TOOLS

    native_prompt = _build_system_prompt(reg.catalog(["target_map_get", "target_map_upsert"]), "")
    acp_prompt = _build_system_prompt("", "", external_agent=True)
    assert "## Target asset map" in native_prompt
    assert "target_map_get" in acp_prompt and "target_map_upsert" in acp_prompt


def test_target_map_auto_binds_session_merges_idempotently_and_survives_compaction(tmp_path: Path) -> None:
    api = _FakeApi(tmp_path)
    reg = build_tool_registry(api, session_id="sess-map")
    session = AssistantSession(registry=reg)
    api._assistant_sessions["sess-map"] = session

    up1 = target_map_upsert(
        api,
        target="https://api.target.example",
        title="Target Portal",
        nodes=[
            {"kind": "host", "value": "api.target.example", "status": "probing"},
            {
                "kind": "api",
                "value": "POST /v1/orders",
                "parent_id": "host:api.target.example",
                "status": "suspect",
                "summary": "Missing tenant filter check",
            },
            {"kind": "auth_role", "value": "tenant_a", "status": "clean", "summary": "Bearer JWT role"},
        ],
        relations=[
            {"source_ref": "host:api.target.example", "relation": "exposes", "target_ref": "api:POST /v1/orders"},
            {"source_ref": "api:POST /v1/orders", "relation": "requires_auth", "target_ref": "auth_role:tenant_a"},
        ],
        _session_id="sess-map",
    )
    assert up1["ok"] is True
    cid = up1["case_id"]
    assert cid.startswith("case-")
    assert session.current_case_id == cid
    assert up1["stats"]["total_nodes"] == 3
    assert up1["stats"]["total_edges"] == 2

    # Passive discovery must NOT downgrade explicit `suspect` node back to `untested`.
    passive_feed_target_map_from_tool(
        api,
        "sess-map",
        "api_inventory_build",
        {},
        {
            "ok": True,
            "endpoints": [
                {"method": "POST", "url": "https://api.target.example/v1/orders"},
                {"method": "GET", "url": "https://api.target.example/v1/health"},
            ],
        },
    )

    view = target_map_get(api, _session_id="sess-map")
    assert view["ok"] is True
    assert view["has_map"] is True
    assert view["case_id"] == cid
    by_id = {n["id"]: n for n in view["nodes"]}
    assert by_id["api:POST /v1/orders"]["status"] == "suspect"
    assert by_id["api:GET /v1/health"]["status"] == "untested"
    assert "mindmap" in view["mindmap"]
    assert "[可疑] POST /v1/orders" in view["mindmap"]

    # Compaction digest AND live per-turn memory_prompt both carry the target map anchor.
    digest = session._format_context_digest(["Audit target"], [], {})
    assert "目标资产与关系图:" in digest
    assert cid in digest
    assert "target_map_get" in digest
    live_mem = session.memory_prompt("continue testing orders")
    assert "## Active Target Map" in live_mem
    assert cid in live_mem

    # Removal cleans up both node and attached edges.
    target_map_upsert(api, remove_node_ids=["api:GET /v1/health"], _session_id="sess-map")
    after_rm = target_map_get(api, _session_id="sess-map")
    assert "api:GET /v1/health" not in {n["id"] for n in after_rm["nodes"]}


def test_get_target_map_synthesizes_scan_task_and_merges_case(tmp_path: Path) -> None:
    api = _FakeApi(tmp_path)
    api._tasks_map["task-101"] = SimpleNamespace(
        id="task-101",
        meta=SimpleNamespace(
            to_dict=lambda: {
                "id": "task-101",
                "name": "Portal Scan",
                "target_url": "https://portal.example.org/app",
                "status": "done",
            }
        ),
        findings=[
            SimpleNamespace(
                to_dict=lambda: {
                    "id": "sqli-1",
                    "uid": "uid-sqli-1",
                    "severity": "high",
                    "title": "Error-based SQL error reflection",
                    "url": "https://portal.example.org/api/items?id=1",
                    "confidence": "confirmed",
                }
            )
        ],
    )

    res = api.get_target_map({"task_id": "task-101"})
    assert res["ok"] is True
    assert res["has_map"] is True
    ids = {n["id"] for n in res["nodes"]}
    assert "host:portal.example.org" in ids
    assert "service:portal.example.org:443" in ids
    assert "api:/api/items" in ids
    assert "finding:uid-sqli-1" in ids
    assert res["stats"]["by_status"]["confirmed"] >= 1


@pytest.mark.skipif(not NODE or not MINDMAP_PARSE.exists(), reason="Node required")
def test_generated_mindmap_parses_cleanly_in_frontend_parser(tmp_path: Path) -> None:
    api = _FakeApi(tmp_path)
    target_map_upsert(
        api,
        target="https://shop.example.com",
        nodes=[
            {"kind": "host", "value": "shop.example.com", "status": "clean"},
            {"kind": "api", "value": "POST /checkout", "parent_id": "host:shop.example.com", "status": "confirmed"},
        ],
        _session_id="sess-mm",
    )
    mm = target_map_get(api, _session_id="sess-mm")["mindmap"]
    script = f"""
import assert from 'node:assert/strict';
import {{ parseMindmap }} from {json.dumps(MINDMAP_PARSE.as_uri())};

const tree = parseMindmap({json.dumps(mm)});
assert.ok(tree && tree.text.includes('shop.example.com'));
assert.ok(Array.isArray(tree.children) && tree.children.length >= 1);
"""
    proc = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr


def test_case_codec_isolated_subprocess_and_denoised_json_diff(tmp_path: Path) -> None:
    api = _FakeApi(tmp_path)
    reg_res = case_codec_register(
        api,
        name="hmac_v1",
        script=(
            "def encode_request(req):\n"
            "    h = dict(req.get('headers') or {})\n"
            "    h['X-Signed'] = 'sig-' + str(len(str(req.get('body') or '')))\n"
            "    return {**req, 'headers': h}\n\n"
            "def decode_response(resp):\n"
            "    return {**resp, 'body': resp.get('body', '').replace('ENC:', 'DEC:')}\n"
        ),
        description="Test request signer",
        _session_id="sess-codec",
    )
    assert reg_res["ok"] is True
    cid = reg_res["case_id"]
    store = CaseStore(tmp_path / "data" / "cases")
    case_data = store.get_case(cid)
    case_dir = store._case_dir(cid)

    enc = run_case_codec_hook(
        case_dir,
        case_data,
        fn_name="encode_request",
        payload={"url": "https://a.test", "method": "POST", "headers": {}, "body": "hello"},
    )
    assert enc["ok"] is True and enc["applied"] is True
    assert enc["data"]["headers"]["X-Signed"] == "sig-5"

    dec = run_case_codec_hook(
        case_dir,
        case_data,
        fn_name="decode_response",
        payload={"status_code": 200, "body": "ENC:secret"},
    )
    assert dec["ok"] is True and dec["data"]["body"] == "DEC:secret"

    # Denoised JSON diff ignores timestamps/traceIds while catching business code changes.
    d_same = diff_responses(
        {"status_code": 200, "body": '{"code": 0, "data": {"id": 1}, "timestamp": 100, "traceId": "aaa"}'},
        {"status_code": 200, "body": '{"code": 0, "data": {"id": 1}, "timestamp": 999, "traceId": "bbb"}'},
    )
    assert d_same["json_diff"]["same_after_denoise"] is True
    assert d_same["interesting"] is False

    d_denied = diff_responses(
        {"status_code": 200, "body": '{"code": 0, "data": {"id": 1}}'},
        {"status_code": 200, "body": '{"code": 403, "message": "permission denied"}'},
    )
    assert "business_code_changed" in d_denied["signals"]
    assert _looks_like_business_denial('{"code": 403, "message": "permission denied"}') is True
    assert _looks_like_business_denial('{"code": 0, "data": "ok"}') is False

    merged = _merge_vault_session({"X-Custom": "1"}, {"headers": {"Authorization": "Bearer t"}, "cookies": {"sid": "abc"}})
    assert merged["Authorization"] == "Bearer t"
    assert merged["Cookie"] == "sid=abc"


def test_codebase_entrypoints_extracts_ast_routes_and_auth_gaps(tmp_path: Path) -> None:
    api = _FakeApi(tmp_path)
    repo = tmp_path / "sample_repo"
    repo.mkdir()
    (repo / "app.py").write_text(
        "from fastapi import APIRouter, Depends\n"
        "router = APIRouter()\n\n"
        "@router.get('/public/orders')\n"
        "async def list_orders():\n"
        "    return db_query()\n\n"
        "@router.post('/admin/users')\n"
        "@require_admin_role\n"
        "async def create_user(current_user=Depends(get_auth_user)):\n"
        "    return save_user()\n",
        encoding="utf-8",
    )
    (repo / "routes.js").write_text(
        "router.post('/api/pay', authMiddleware, handlePay);\n"
        "router.get('/api/debug/export', handleDebugExport);\n",
        encoding="utf-8",
    )

    scope_res = codebase_scope_set(api, root=str(repo), _session_id="sess-code")
    assert scope_res["ok"] is True
    ep = codebase_entrypoints(api, _session_id="sess-code")
    assert ep["ok"] is True
    routes = {r["route"]: r for r in ep["route_auth_map"]}
    assert "/public/orders" in routes and not routes["/public/orders"]["auth"]
    assert "/admin/users" in routes and routes["/admin/users"]["auth"]
    assert "/api/pay" in routes and routes["/api/pay"]["auth"]
    assert "/api/debug/export" in routes and not routes["/api/debug/export"]["auth"]
    unauth_paths = {r["route"] for r in ep["unauthenticated_route_candidates"]}
    assert "/public/orders" in unauth_paths and "/api/debug/export" in unauth_paths


def test_api_js_and_python_api_contract_parity() -> None:
    api_js = (ROOT / "argusai" / "webui" / "src" / "api.js").read_text(encoding="utf-8")
    js_calls = set(re.findall(r"call\(\s*['\"]([a-zA-Z0-9_]+)['\"]", api_js))
    py_methods = {m for m in dir(Api) if not m.startswith("_") and callable(getattr(Api, m))}
    assert "get_target_map" in js_calls
    assert js_calls - py_methods == set()


def test_target_map_accurate_diff_revision_and_expanded_passive_feed(tmp_path: Path) -> None:
    api = _FakeApi(tmp_path)
    first = target_map_upsert(
        api,
        target="https://demo.example.net",
        nodes=[
            {"kind": "host", "value": "demo.example.net", "status": "probing"},
            {"kind": "api", "value": "GET /v1/profile", "parent_id": "host:demo.example.net", "status": "untested"},
        ],
        _session_id="sess-diff",
    )
    assert first["changes"]["added_nodes"] == 2
    rev1 = target_map_get(api, _session_id="sess-diff")["revision"]
    assert len(rev1) == 16

    # Re-upserting identical payload produces 0 updated_nodes and identical revision.
    same = target_map_upsert(
        api,
        nodes=[
            {"kind": "host", "value": "demo.example.net", "status": "probing"},
            {"kind": "api", "value": "GET /v1/profile", "parent_id": "host:demo.example.net", "status": "untested"},
        ],
        _session_id="sess-diff",
    )
    assert same["changes"]["added_nodes"] == 0
    assert same["changes"]["updated_nodes"] == 0
    assert target_map_get(api, _session_id="sess-diff")["revision"] == rev1

    # Passive feed from web_request_replay, idor_compare_request, and session_vault_save.
    passive_feed_target_map_from_tool(
        api,
        "sess-diff",
        "session_vault_save",
        {"role": "member_a"},
        {"ok": True, "role": "member_a"},
    )
    passive_feed_target_map_from_tool(
        api,
        "sess-diff",
        "web_request_replay",
        {"url": "https://demo.example.net/v1/profile", "method": "GET", "session_role": "member_a"},
        {"ok": True, "status_code": 200},
    )
    passive_feed_target_map_from_tool(
        api,
        "sess-diff",
        "idor_compare_request",
        {"url": "https://demo.example.net/v1/profile", "method": "GET", "role_a": "member_a", "role_b": "member_b"},
        {"ok": True, "potential_idor": True, "summary": "Cross-account data returned"},
    )
    view = target_map_get(api, _session_id="sess-diff")
    assert view["revision"] != rev1
    by_id = {n["id"]: n for n in view["nodes"]}
    assert by_id["api:GET /v1/profile"]["status"] == "suspect"
    assert "auth_role:member_a" in by_id
    assert "auth_role:member_b" in by_id
    assert any(e["relation"] == "authenticates_as" for e in view["edges"])
    assert any(e["relation"] == "tests_access" for e in view["edges"])


@pytest.mark.skipif(not NODE or not GRAPH_ENGINE.exists(), reason="Node required")
def test_neural_graph_engine_incremental_sync_layouts_and_relations() -> None:
    script = f"""
import assert from 'node:assert/strict';
import {{
  createGraphEngine,
  syncEngineState,
  setLayoutMode,
  stepSimulation,
  computeFocusNeighborhood,
  hitTestNode,
  hitTestEdge,
  pointOnEdge,
}} from {json.dumps(GRAPH_ENGINE.as_uri())};

const engine = createGraphEngine('neural');
const snap1 = {{
  title: 'Shop Portal',
  target: {{ value: 'https://shop.test' }},
  nodes: [
    {{ id: 'host:shop.test', kind: 'host', label: 'shop.test', status: 'probing' }},
    {{ id: 'api:POST /pay', kind: 'api', label: 'POST /pay', parent_id: 'host:shop.test', status: 'untested' }},
    {{ id: 'auth_role:vip', kind: 'auth_role', label: 'vip', status: 'clean' }},
  ],
  edges: [
    {{ source_ref: 'auth_role:vip', relation: 'authenticates_as', target_ref: 'api:POST /pay' }},
  ],
}};

const d1 = syncEngineState(engine, snap1, 1000);
assert.equal(d1.isInitial, true);
assert.ok(engine.nodes.length >= 3);
// Implicit parent_id edge host -> api should be synthesized
assert.ok(engine.edges.some(e => e.source === 'host:shop.test' && e.target === 'api:POST /pay'));
for (const n of engine.nodes) {{
  assert.ok(Number.isFinite(n.x) && Number.isFinite(n.y));
}}

// Pin an existing node and remember its coordinates before incremental live update
const apiNode = engine.nodesById.get('api:POST /pay');
apiNode.x = 120;
apiNode.y = -45;
apiNode.pinned = true;
apiNode.fx = 120;
apiNode.fy = -45;

const snap2 = {{
  ...snap1,
  nodes: [
    snap1.nodes[0],
    {{ ...snap1.nodes[1], status: 'confirmed', summary: 'Price tampering confirmed' }},
    snap1.nodes[2],
    {{ id: 'finding:f1', kind: 'finding', label: 'Amount Manipulation', parent_id: 'api:POST /pay', status: 'confirmed' }},
  ],
  edges: [
    ...snap1.edges,
    {{ source_ref: 'api:POST /pay', relation: 'has_finding', target_ref: 'finding:f1' }},
  ],
}};

const d2 = syncEngineState(engine, snap2, 2000);
assert.equal(d2.isInitial, false);
assert.equal(d2.changed, true);
assert.deepEqual(d2.addedNodeIds, ['finding:f1']);
assert.deepEqual(d2.updatedNodeIds, ['api:POST /pay']);
assert.equal(d2.addedEdgeKeys.length, 1);

// Existing node preserves exact position & pin; new node spawns near parent with active pulse
const apiAfter = engine.nodesById.get('api:POST /pay');
assert.equal(apiAfter.x, 120);
assert.equal(apiAfter.y, -45);
assert.equal(apiAfter.pinned, true);
assert.ok(apiAfter.pulseUntil > 2000);

const findingNode = engine.nodesById.get('finding:f1');
assert.ok(findingNode.pulseUntil > 2000);
const spawnDist = Math.hypot(findingNode.x - apiAfter.x, findingNode.y - apiAfter.y);
assert.ok(spawnDist >= 60 && spawnDist <= 140, 'new node should spawn near parent, got ' + spawnDist);

// 1-hop vs 2-hop neighborhood queries
const hop1 = computeFocusNeighborhood(engine, 'finding:f1', 1);
assert.ok(hop1.nodeIds.has('api:POST /pay'));
assert.ok(!hop1.nodeIds.has('auth_role:vip'));
const hop2 = computeFocusNeighborhood(engine, 'finding:f1', 2);
assert.ok(hop2.nodeIds.has('auth_role:vip'));

// Switch layouts to radial and hierarchy smoothly
setLayoutMode(engine, 'radial');
assert.equal(engine.layoutTargets.size, engine.nodes.length);
for (let i = 0; i < 40; i += 1) stepSimulation(engine, 1);
for (const n of engine.nodes) {{
  assert.ok(Number.isFinite(n.x) && Number.isFinite(n.y));
}}

setLayoutMode(engine, 'hierarchy');
assert.equal(engine.layoutTargets.size, engine.nodes.length);
for (let i = 0; i < 40; i += 1) stepSimulation(engine, 1);

// Hit-test node and hierarchy cubic S-curve midpoint
const hitN = hitTestNode(engine, apiAfter.x, apiAfter.y);
assert.equal(hitN?.id, 'api:POST /pay');
const targetEdge = engine.edges.find(e => e.source === 'api:POST /pay' && e.target === 'finding:f1');
const mid = pointOnEdge(apiAfter, findingNode, targetEdge, engine.layoutMode, 0.5);
const hitE = hitTestEdge(engine, mid.x, mid.y);
assert.equal(hitE?.key, targetEdge.key);
"""
    proc = subprocess.run([NODE, "--input-type=module", "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
