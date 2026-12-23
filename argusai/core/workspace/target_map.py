"""Target asset & relation map (mindmap + topology + compaction digest + case codecs).

Stored directly inside ``case.json`` (under ``assets``, ``links``, ``codecs``,
``session_ids``, ``task_ids``) so every conversation, subagent, and scan task
shares one durable, compaction-proof picture of the target.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from .cases import CaseStore, _new_id, now_iso

log = logging.getLogger("argusai.workspace.target_map")

MAP_NODE_KINDS: frozenset[str] = frozenset({
    "target",
    "host",
    "subdomain",
    "service",
    "url",
    "api",
    "auth_role",
    "crypto_signer",
    "code_module",
    "data_object",
    "hypothesis",
    "finding",
    "other",
})

_KIND_ALIASES: dict[str, str] = {
    "domain": "host",
    "ip": "host",
    "server": "host",
    "port": "service",
    "endpoint": "api",
    "route": "api",
    "path": "api",
    "role": "auth_role",
    "auth": "auth_role",
    "session": "auth_role",
    "identity": "auth_role",
    "Account": "auth_role",
    "signer": "crypto_signer",
    "codec": "crypto_signer",
    "crypto": "crypto_signer",
    "js": "crypto_signer",
    "module": "code_module",
    "file": "code_module",
    "source": "code_module",
    "repository": "code_module",
    "entity": "data_object",
    "model": "data_object",
    "table": "data_object",
    "lead": "hypothesis",
    "vuln": "finding",
    "vulnerability": "finding",
}

MAP_NODE_STATUSES: frozenset[str] = frozenset({
    "untested",
    "probing",
    "clean",
    "suspect",
    "confirmed",
    "blocked",
})

_STATUS_ALIASES: dict[str, str] = {
    "pending": "untested",
    "new": "untested",
    "unknown": "untested",
    "discovered": "untested",
    "in_progress": "probing",
    "testing": "probing",
    "active": "probing",
    "verified_clean": "clean",
    "safe": "clean",
    "ruled_out": "clean",
    "excluded": "clean",
    "negative": "clean",
    "suspected": "suspect",
    "lead": "suspect",
    "candidate": "suspect",
    "vulnerable": "confirmed",
    "verified": "confirmed",
    "exploitable": "confirmed",
    "done": "clean",
}

_STATUS_RANK: dict[str, int] = {
    "untested": 0,
    "blocked": 1,
    "probing": 2,
    "clean": 3,
    "suspect": 4,
    "confirmed": 5,
}

_KIND_GROUP_LABELS_ZH: dict[str, str] = {
    "host": "主机与子域",
    "subdomain": "主机与子域",
    "service": "端口与服务",
    "api": "API 与路由",
    "url": "页面与入口",
    "auth_role": "认证与角色",
    "crypto_signer": "加密与签名",
    "code_module": "代码模块",
    "data_object": "核心数据实体",
    "hypothesis": "测试假设",
    "finding": "风险与发现",
    "other": "其他资产",
}

_STATUS_BADGE_ZH: dict[str, str] = {
    "confirmed": "[已确认]",
    "suspect": "[可疑]",
    "probing": "[测试中]",
    "clean": "[已排除]",
    "blocked": "[受阻]",
    "untested": "",
}


def normalize_map_kind(raw: Any) -> str:
    text = str(raw or "").strip().lower()
    if not text:
        return "other"
    text = _KIND_ALIASES.get(text, text)
    return text if text in MAP_NODE_KINDS else "other"


def normalize_map_status(raw: Any, *, default: str = "untested") -> str:
    text = str(raw or "").strip().lower()
    if not text:
        return default if default in MAP_NODE_STATUSES else "untested"
    text = _STATUS_ALIASES.get(text, text)
    return text if text in MAP_NODE_STATUSES else default


def canonical_node_id(raw_id: Any = "", kind: str = "other", value: str = "") -> str:
    cid = str(raw_id or "").strip()
    norm_kind = normalize_map_kind(kind)
    val = str(value or "").strip()
    if cid:
        if ":" in cid:
            prefix, rest = cid.split(":", 1)
            p_norm = normalize_map_kind(prefix)
            if p_norm != "other" or prefix.strip().lower() == "other":
                return f"{p_norm}:{rest.strip()}"[:240]
        return cid[:240]
    if not val:
        return ""
    return f"{norm_kind}:{val}"[:240]


def _merge_str_list(existing: list[Any] | None, incoming: list[Any] | None, *, cap: int = 64) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for seq in (existing or [], incoming or []):
        if isinstance(seq, (str, bytes)):
            seq = [seq]
        if not isinstance(seq, list):
            continue
        for item in seq:
            s = str(item or "").strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
                if len(out) >= cap:
                    return out
    return out


def _extract_host(value: str) -> str:
    s = str(value or "").strip()
    if not s:
        return ""
    if "://" in s:
        try:
            return (urlparse(s).hostname or "").lower()
        except Exception:
            return ""
    if "/" not in s and ":" in s:
        host_part = s.split(":", 1)[0].strip().lower()
        if "." in host_part or host_part == "localhost":
            return host_part
    if "/" not in s and ("." in s or s.lower() == "localhost"):
        return s.lower()
    return ""


def upsert_target_map_data(
    case_data: dict[str, Any],
    *,
    nodes: list[dict[str, Any]] | None = None,
    relations: list[dict[str, Any]] | None = None,
    remove_node_ids: list[str] | None = None,
    session_id: str = "",
    task_id: str = "",
    target: str = "",
    title: str = "",
    note: str = "",
    explicit: bool = True,
) -> dict[str, int]:
    """Mutate ``case_data`` in-place with idempotent asset node & relation updates."""
    now = now_iso()
    if title and (not case_data.get("title") or str(case_data.get("title", "")).startswith(("case-", "Assistant web investigation:"))):
        case_data["title"] = str(title).strip()[:160]
    if note:
        case_data["note"] = str(note).strip()[:2000]
    if target:
        tgt = case_data.get("target")
        if not isinstance(tgt, dict) or not str(tgt.get("value") or "").strip():
            is_local_path = target.startswith(("/", "\\")) or (len(target) > 2 and target[1] == ":")
            target_type = "url" if "://" in target else ("repository" if is_local_path else "host")
            case_data["target"] = {
                "type": target_type,
                "value": str(target).strip()[:500],
                "name": str(title or "").strip()[:160],
                "scope": (tgt.get("scope") if isinstance(tgt, dict) else []) or [],
                "labels": (tgt.get("labels") if isinstance(tgt, dict) else []) or [],
                "metadata": (tgt.get("metadata") if isinstance(tgt, dict) else {}) or {},
            }

    if session_id:
        case_data["session_ids"] = _merge_str_list(case_data.get("session_ids"), [session_id], cap=64)
    if task_id:
        case_data["task_ids"] = _merge_str_list(case_data.get("task_ids"), [task_id], cap=64)

    existing_assets: list[dict[str, Any]] = [
        dict(a) for a in (case_data.get("assets") or []) if isinstance(a, dict) and a.get("id")
    ]
    by_id: dict[str, dict[str, Any]] = {str(a["id"]): a for a in existing_assets}

    removed = 0
    remove_set = {str(rid or "").strip() for rid in (remove_node_ids or []) if str(rid or "").strip()}
    if remove_set:
        for rid in list(by_id):
            if rid in remove_set:
                del by_id[rid]
                removed += 1
        if removed:
            case_data["links"] = [
                lk for lk in (case_data.get("links") or [])
                if isinstance(lk, dict)
                and lk.get("source_ref") not in remove_set
                and lk.get("target_ref") not in remove_set
            ]

    added_nodes = 0
    updated_nodes = 0
    for raw in nodes or []:
        if not isinstance(raw, dict):
            continue
        raw_kind = raw.get("kind") or raw.get("type") or ""
        if not raw_kind and isinstance(raw.get("id"), str) and ":" in raw["id"]:
            raw_kind = raw["id"].split(":", 1)[0]
        kind = normalize_map_kind(raw_kind or "other")
        value = str(
            raw.get("value")
            or raw.get("url")
            or raw.get("path")
            or raw.get("endpoint")
            or raw.get("name")
            or raw.get("label")
            or raw.get("title")
            or ""
        ).strip()
        nid = canonical_node_id(raw.get("id"), kind, value)
        if not nid:
            continue
        if ":" in nid and not value:
            value = nid.split(":", 1)[1]
        label = str(raw.get("label") or raw.get("title") or raw.get("name") or value or nid).strip()[:180]
        has_incoming_status = raw.get("status") not in (None, "")
        incoming_status = normalize_map_status(raw.get("status"), default="untested")
        summary = str(raw.get("summary") or raw.get("note") or raw.get("description") or "").strip()[:1000]
        parent_id = str(raw.get("parent_id") or raw.get("parent") or "").strip()[:240]
        incoming_meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}

        prev = by_id.get(nid)
        if prev is None:
            by_id[nid] = {
                "id": nid,
                "kind": kind,
                "value": value[:500],
                "label": label,
                "status": incoming_status,
                "parent_id": parent_id,
                "summary": summary,
                "tags": _merge_str_list([], raw.get("tags"), cap=32),
                "artifact_refs": _merge_str_list([], raw.get("artifact_refs"), cap=32),
                "evidence_refs": _merge_str_list([], raw.get("evidence_refs"), cap=32),
                "finding_refs": _merge_str_list([], raw.get("finding_refs"), cap=32),
                "metadata": dict(incoming_meta),
                "created_at": now,
                "updated_at": now,
            }
            added_nodes += 1
        else:
            changed = False
            if kind != "other" and prev.get("kind") != kind:
                prev["kind"] = kind
                changed = True
            if value and prev.get("value") != value[:500]:
                prev["value"] = value[:500]
                changed = True
            if (raw.get("label") or raw.get("title") or raw.get("name")) and prev.get("label") != label:
                prev["label"] = label
                changed = True
            if has_incoming_status:
                if explicit:
                    if prev.get("status") != incoming_status:
                        prev["status"] = incoming_status
                        changed = True
                else:
                    old_rank = _STATUS_RANK.get(str(prev.get("status") or "untested"), 0)
                    new_rank = _STATUS_RANK.get(incoming_status, 0)
                    if new_rank > old_rank:
                        prev["status"] = incoming_status
                        changed = True
            if parent_id and prev.get("parent_id") != parent_id:
                prev["parent_id"] = parent_id
                changed = True
            if summary and (explicit or not prev.get("summary")) and prev.get("summary") != summary:
                prev["summary"] = summary
                changed = True
            new_tags = _merge_str_list(prev.get("tags"), raw.get("tags"), cap=32)
            if new_tags != (prev.get("tags") or []):
                prev["tags"] = new_tags
                changed = True
            new_art = _merge_str_list(prev.get("artifact_refs"), raw.get("artifact_refs"), cap=32)
            if new_art != (prev.get("artifact_refs") or []):
                prev["artifact_refs"] = new_art
                changed = True
            new_ev = _merge_str_list(prev.get("evidence_refs"), raw.get("evidence_refs"), cap=32)
            if new_ev != (prev.get("evidence_refs") or []):
                prev["evidence_refs"] = new_ev
                changed = True
            new_find = _merge_str_list(prev.get("finding_refs"), raw.get("finding_refs"), cap=32)
            if new_find != (prev.get("finding_refs") or []):
                prev["finding_refs"] = new_find
                changed = True
            if incoming_meta:
                old_meta = dict(prev.get("metadata") or {})
                merged_meta = dict(old_meta)
                merged_meta.update(incoming_meta)
                if merged_meta != old_meta:
                    prev["metadata"] = merged_meta
                    changed = True
            if changed:
                prev["updated_at"] = now
                updated_nodes += 1

    case_data["assets"] = list(by_id.values())

    existing_links: list[dict[str, Any]] = [
        dict(lk) for lk in (case_data.get("links") or []) if isinstance(lk, dict)
    ]
    link_index: dict[tuple[str, str, str], dict[str, Any]] = {}
    for lk in existing_links:
        key = (
            str(lk.get("source_ref") or "").strip(),
            str(lk.get("relation") or "").strip().lower(),
            str(lk.get("target_ref") or "").strip(),
        )
        if all(key):
            link_index[key] = lk

    added_edges = 0
    for rel in relations or []:
        if not isinstance(rel, dict):
            continue
        src = str(rel.get("source_ref") or rel.get("source") or rel.get("from") or "").strip()[:240]
        dst = str(rel.get("target_ref") or rel.get("target") or rel.get("to") or "").strip()[:240]
        rname = str(rel.get("relation") or rel.get("type") or "related_to").strip().lower()[:80]
        if not (src and dst and rname) or src == dst:
            continue
        rnote = str(rel.get("note") or rel.get("summary") or "").strip()[:1000]
        rmeta = rel.get("metadata") if isinstance(rel.get("metadata"), dict) else {}
        key = (src, rname, dst)
        if key in link_index:
            if rnote:
                link_index[key]["note"] = rnote
            if rmeta:
                m = dict(link_index[key].get("metadata") or {})
                m.update(rmeta)
                link_index[key]["metadata"] = m
        else:
            link_index[key] = {
                "id": _new_id("link"),
                "source_ref": src,
                "relation": rname,
                "target_ref": dst,
                "note": rnote,
                "metadata": dict(rmeta),
                "created_at": now,
            }
            added_edges += 1

    case_data["links"] = list(link_index.values())
    return {
        "added_nodes": added_nodes,
        "updated_nodes": updated_nodes,
        "removed_nodes": removed,
        "added_edges": added_edges,
    }


def synthesize_task_nodes_and_edges(task_obj: Any) -> tuple[str, str, list[dict[str, Any]], list[dict[str, Any]]]:
    """Project a scan Task (meta + findings) into asset nodes and relation edges."""
    if task_obj is None:
        return "", "", [], []
    meta = getattr(task_obj, "meta", None)
    meta_dict = meta.to_dict() if hasattr(meta, "to_dict") else (meta if isinstance(meta, dict) else {})
    target_url = str(meta_dict.get("target_url") or meta_dict.get("params", {}).get("url") or "").strip()
    task_name = str(meta_dict.get("name") or target_url or getattr(task_obj, "id", "")).strip()
    findings_raw = getattr(task_obj, "findings", None)
    if findings_raw is None and isinstance(task_obj, dict):
        findings_raw = task_obj.get("findings") or []
    findings = [
        f.to_dict() if hasattr(f, "to_dict") else (f if isinstance(f, dict) else {})
        for f in (findings_raw or [])
    ]

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    host = _extract_host(target_url)
    host_id = f"host:{host}" if host else ""
    if host_id:
        nodes.append({
            "id": host_id,
            "kind": "host",
            "value": host,
            "label": host,
            "status": "probing" if meta_dict.get("status") == "running" else "clean",
            "summary": f"扫描目标主机 ({meta_dict.get('status') or 'done'})",
        })
        parsed = urlparse(target_url) if "://" in target_url else None
        if parsed and parsed.scheme:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            svc_id = f"service:{host}:{port}"
            nodes.append({
                "id": svc_id,
                "kind": "service",
                "value": f"{host}:{port}",
                "label": f"{parsed.scheme.upper()} :{port}",
                "parent_id": host_id,
                "status": "probing" if meta_dict.get("status") == "running" else "clean",
            })
            edges.append({"source_ref": host_id, "relation": "exposes", "target_ref": svc_id})

    for idx, f in enumerate(findings[:120]):
        if not isinstance(f, dict):
            continue
        sev = str(f.get("severity") or "info").lower()
        title = str(f.get("title") or f.get("id") or f"Finding {idx + 1}").strip()
        f_url = str(f.get("url") or target_url or "").strip()
        fid = str(f.get("uid") or f.get("id") or f"f-{idx + 1}").strip()
        conf = str(f.get("confidence") or "").lower()
        f_status = (
            "confirmed"
            if sev in {"critical", "high"} or conf in {"confirmed", "high"}
            else ("suspect" if sev in {"medium", "low"} else "clean")
        )
        parent_ref = host_id
        if f_url and "://" in f_url:
            p = urlparse(f_url)
            ep_path = p.path or "/"
            ep_id = f"api:{ep_path}"
            nodes.append({
                "id": ep_id,
                "kind": "api",
                "value": ep_path,
                "label": ep_path[:90],
                "parent_id": host_id,
                "status": f_status,
                "finding_refs": [fid],
            })
            if host_id:
                edges.append({"source_ref": host_id, "relation": "exposes", "target_ref": ep_id})
            parent_ref = ep_id

        f_node_id = f"finding:{fid}"
        nodes.append({
            "id": f_node_id,
            "kind": "finding",
            "value": fid,
            "label": f"[{sev.upper()}] {title}"[:120],
            "parent_id": parent_ref,
            "status": f_status,
            "summary": str(f.get("description") or f.get("evidence") or "")[:300],
            "finding_refs": [fid],
            "metadata": {"severity": sev, "check": f.get("check") or "", "cwe": f.get("cwe") or "", "url": f_url},
        })
        if parent_ref:
            edges.append({"source_ref": parent_ref, "relation": "has_finding", "target_ref": f_node_id})

    return target_url, task_name, nodes, edges


def _sanitize_mindmap_line(text: str) -> str:
    clean = " ".join(str(text or "").replace("\r", " ").replace("\n", " ").split())
    # Avoid accidental markdown list/heading collisions inside mindmap lines.
    clean = clean.lstrip("#-*+ ")
    return clean[:110] or "node"


def build_target_map_view(
    case_data: dict[str, Any] | None,
    *,
    extra_nodes: list[dict[str, Any]] | None = None,
    extra_edges: list[dict[str, Any]] | None = None,
    fallback_title: str = "",
    fallback_target: str = "",
    status_filter: str = "",
    kind_filter: str = "",
    include_mindmap: bool = True,
    max_mindmap_per_group: int = 24,
) -> dict[str, Any]:
    """Assemble a unified Target Map view (nodes, edges, stats, digest, mindmap)."""
    working: dict[str, Any] = {
        "id": (case_data or {}).get("id") or "",
        "title": (case_data or {}).get("title") or fallback_title or fallback_target or "未命名目标",
        "domain": (case_data or {}).get("domain") or "",
        "target": dict((case_data or {}).get("target") or {"type": "other", "value": fallback_target}),
        "assets": [dict(a) for a in ((case_data or {}).get("assets") or []) if isinstance(a, dict)],
        "links": [dict(l) for l in ((case_data or {}).get("links") or []) if isinstance(l, dict)],
        "artifacts": list((case_data or {}).get("artifacts") or []),
        "evidence": list((case_data or {}).get("evidence") or []),
        "codecs": list((case_data or {}).get("codecs") or []),
        "updated_at": (case_data or {}).get("updated_at") or "",
    }
    if extra_nodes or extra_edges:
        upsert_target_map_data(
            working,
            nodes=extra_nodes,
            relations=extra_edges,
            target=fallback_target,
            title=fallback_title,
            explicit=False,
        )

    # Also project any Evidence items that were added via `evidence_add` without
    # an explicit asset node so older Cases still render rich maps automatically.
    existing_ids = {str(a.get("id")) for a in working["assets"]}
    for ev in working["evidence"][:80]:
        if not isinstance(ev, dict) or not ev.get("id"):
            continue
        ev_id = f"finding:{ev['id']}"
        if ev_id in existing_ids:
            continue
        conf = str(ev.get("confidence") or "suspected").lower()
        st = "confirmed" if conf in {"confirmed", "high"} else ("clean" if conf == "negative" else "suspect")
        working["assets"].append({
            "id": ev_id,
            "kind": "finding",
            "value": str(ev["id"]),
            "label": str(ev.get("title") or ev["id"])[:120],
            "status": st,
            "parent_id": "",
            "summary": str(ev.get("summary") or "")[:300],
            "tags": [str(ev.get("kind") or "evidence")],
            "artifact_refs": [str(x) for x in (ev.get("artifact_refs") or [])],
            "evidence_refs": [str(ev["id"])],
            "finding_refs": [str(ev["finding_uid"])] if ev.get("finding_uid") else [],
            "metadata": dict(ev.get("metadata") or {}),
            "updated_at": str(ev.get("created_at") or ""),
        })
        existing_ids.add(ev_id)

    all_nodes: list[dict[str, Any]] = working["assets"]
    all_edges: list[dict[str, Any]] = working["links"]

    # Stats always reflect full target map before optional filter.
    by_status: dict[str, int] = {k: 0 for k in ("confirmed", "suspect", "probing", "untested", "clean", "blocked")}
    by_kind: dict[str, int] = {}
    for n in all_nodes:
        st = normalize_map_status(n.get("status"))
        kd = normalize_map_kind(n.get("kind"))
        by_status[st] = by_status.get(st, 0) + 1
        by_kind[kd] = by_kind.get(kd, 0) + 1

    sf = {s.strip().lower() for s in str(status_filter or "").split(",") if s.strip()}
    kf = {normalize_map_kind(k) for k in str(kind_filter or "").split(",") if k.strip()}

    filtered_nodes = [
        n for n in all_nodes
        if (not sf or normalize_map_status(n.get("status")) in sf)
        and (not kf or normalize_map_kind(n.get("kind")) in kf)
    ]
    visible_ids = {str(n.get("id")) for n in filtered_nodes}
    filtered_edges = [
        e for e in all_edges
        if (not sf and not kf)
        or (str(e.get("source_ref")) in visible_ids and str(e.get("target_ref")) in visible_ids)
    ]

    target_val = str((working.get("target") or {}).get("value") or fallback_target or "").strip()
    root_label = _sanitize_mindmap_line(target_val or working.get("title") or "目标资产图谱")

    # Build hierarchical mindmap text.
    mindmap_text = ""
    if include_mindmap:
        lines: list[str] = ["mindmap", f"  {root_label}"]
        if filtered_nodes:
            node_map = {str(n["id"]): n for n in filtered_nodes}
            # Infer parent from explicit parent_id or incoming structural edge.
            inferred_parent: dict[str, str] = {}
            structural_rels = {"exposes", "hosts", "contains", "has_finding", "calls"}
            for e in filtered_edges:
                if str(e.get("relation") or "") in structural_rels:
                    src = str(e.get("source_ref") or "")
                    dst = str(e.get("target_ref") or "")
                    if src in node_map and dst in node_map and dst not in inferred_parent and src != dst:
                        inferred_parent[dst] = src
            children_by_parent: dict[str, list[dict[str, Any]]] = {}
            top_by_group: dict[str, list[dict[str, Any]]] = {}
            for n in filtered_nodes:
                nid = str(n["id"])
                pid = str(n.get("parent_id") or "") or inferred_parent.get(nid, "")
                if pid and pid in node_map and pid != nid:
                    children_by_parent.setdefault(pid, []).append(n)
                else:
                    grp = _KIND_GROUP_LABELS_ZH.get(normalize_map_kind(n.get("kind")), "其他资产")
                    top_by_group.setdefault(grp, []).append(n)

            def _fmt_node(node: dict[str, Any]) -> str:
                badge = _STATUS_BADGE_ZH.get(normalize_map_status(node.get("status")), "")
                lbl = _sanitize_mindmap_line(str(node.get("label") or node.get("value") or node.get("id")))
                return f"{badge} {lbl}".strip() if badge else lbl

            def _emit_children(parent_key: str, depth: int, visited: set[str]) -> None:
                if depth > 6:
                    return
                kids = children_by_parent.get(parent_key) or []
                kids_sorted = sorted(
                    kids,
                    key=lambda x: (-_STATUS_RANK.get(normalize_map_status(x.get("status")), 0), str(x.get("label") or "")),
                )
                indent = "  " * depth
                for child in kids_sorted[:max_mindmap_per_group]:
                    cid = str(child["id"])
                    if cid in visited:
                        continue
                    visited.add(cid)
                    lines.append(f"{indent}{_fmt_node(child)}")
                    _emit_children(cid, depth + 1, visited)
                if len(kids_sorted) > max_mindmap_per_group:
                    lines.append(f"{indent}… 另有 {len(kids_sorted) - max_mindmap_per_group} 项")

            group_order = [
                "主机与子域", "端口与服务", "API 与路由", "页面与入口",
                "认证与角色", "加密与签名", "代码模块", "核心数据实体",
                "风险与发现", "测试假设", "其他资产",
            ]
            visited_ids: set[str] = set()
            for grp in group_order:
                items = top_by_group.get(grp)
                if not items:
                    continue
                lines.append(f"    {grp} ({len(items)})")
                items_sorted = sorted(
                    items,
                    key=lambda x: (-_STATUS_RANK.get(normalize_map_status(x.get("status")), 0), str(x.get("label") or "")),
                )
                for item in items_sorted[:max_mindmap_per_group]:
                    iid = str(item["id"])
                    if iid in visited_ids:
                        continue
                    visited_ids.add(iid)
                    lines.append(f"      {_fmt_node(item)}")
                    _emit_children(iid, 4, visited_ids)
                if len(items_sorted) > max_mindmap_per_group:
                    lines.append(f"      … 另有 {len(items_sorted) - max_mindmap_per_group} 项")
        mindmap_text = "\n".join(lines) if len(lines) > 2 else ""

    # Compact prompt digest for Agent & Compaction survival.
    digest_lines: list[str] = []
    if all_nodes or working.get("id"):
        cid_label = working.get("id") or "unbound"
        digest_lines.append(
            f"目标图谱 ({cid_label}, 目标={target_val or working['title']}): "
            f"共 {len(all_nodes)} 节点 / {len(all_edges)} 关系 "
            f"[已确认={by_status['confirmed']}, 可疑={by_status['suspect']}, "
            f"测试中={by_status['probing']}, 未测={by_status['untested']}, 已排除={by_status['clean']}]"
        )
        priority_nodes = sorted(
            all_nodes,
            key=lambda x: (-_STATUS_RANK.get(normalize_map_status(x.get("status")), 0), str(x.get("id") or "")),
        )
        highlights = [
            f"{normalize_map_status(n.get('status'))}:{n.get('id')} ({str(n.get('summary') or n.get('label') or '')[:48]})"
            for n in priority_nodes
            if normalize_map_status(n.get("status")) in {"confirmed", "suspect", "probing", "untested"}
        ][:8]
        if highlights:
            digest_lines.append("重点节点: " + " | ".join(highlights))
        active_codecs = [c.get("name") for c in working["codecs"] if isinstance(c, dict) and c.get("enabled", True)]
        if active_codecs:
            digest_lines.append("已挂载编解码器: " + ", ".join(str(x) for x in active_codecs))

    import hashlib

    sig_payload = json.dumps(
        {
            "n": [
                (
                    n.get("id"),
                    n.get("kind"),
                    n.get("status"),
                    n.get("label"),
                    n.get("parent_id"),
                    n.get("summary"),
                    len(n.get("finding_refs") or []),
                    len(n.get("evidence_refs") or []),
                )
                for n in sorted(all_nodes, key=lambda x: str(x.get("id") or ""))
            ],
            "e": [
                (e.get("source_ref"), e.get("relation"), e.get("target_ref"), e.get("note"))
                for e in sorted(
                    all_edges,
                    key=lambda x: (str(x.get("source_ref") or ""), str(x.get("relation") or ""), str(x.get("target_ref") or "")),
                )
            ],
            "c": len(working["codecs"]),
            "ev": len(working["evidence"]),
            "art": len(working["artifacts"]),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    revision = hashlib.sha1(sig_payload.encode("utf-8", errors="ignore")).hexdigest()[:16]

    return {
        "ok": True,
        "has_map": bool(all_nodes or all_edges),
        "case_id": str(working.get("id") or ""),
        "title": str(working.get("title") or ""),
        "target": working.get("target") or {},
        "updated_at": str(working.get("updated_at") or ""),
        "revision": revision,
        "stats": {
            "total_nodes": len(all_nodes),
            "total_edges": len(all_edges),
            "artifact_count": len(working["artifacts"]),
            "evidence_count": len(working["evidence"]),
            "codec_count": len(working["codecs"]),
            "by_status": by_status,
            "by_kind": by_kind,
        },
        "nodes": filtered_nodes,
        "edges": filtered_edges,
        "codecs": [
            {k: v for k, v in c.items() if k != "script"}
            for c in working["codecs"]
            if isinstance(c, dict)
        ],
        "mindmap": mindmap_text,
        "digest": "\n".join(digest_lines),
    }


def resolve_case_for_context(
    store: CaseStore,
    *,
    api: Any = None,
    case_id: str = "",
    session_id: str = "",
    task_id: str = "",
    target: str = "",
) -> tuple[dict[str, Any] | None, Any, str, str]:
    """Locate the best matching Case + scan Task + fallback target/title."""
    cid = str(case_id or "").strip()
    sid = str(session_id or "").strip()
    tid = str(task_id or "").strip()
    tgt = str(target or "").strip()
    fallback_title = ""
    task_obj = None

    if tid and api is not None and hasattr(api, "tasks"):
        try:
            task_obj = api.tasks.get(tid)
            if task_obj is not None:
                meta = task_obj.meta.to_dict() if hasattr(task_obj.meta, "to_dict") else {}
                tgt = tgt or str(meta.get("target_url") or meta.get("params", {}).get("url") or "").strip()
                fallback_title = str(meta.get("name") or tgt or tid).strip()
        except Exception:
            task_obj = None

    # 1. Explicit case_id
    if cid:
        try:
            return store.get_case(cid), task_obj, tgt, fallback_title
        except FileNotFoundError:
            pass

    # 2. Session's current_case_id (live in memory or persisted session JSON)
    if sid and api is not None:
        live_sess = getattr(api, "_assistant_sessions", {}).get(sid)
        if live_sess is not None:
            scid = str(getattr(live_sess, "current_case_id", "") or "").strip()
            if scid:
                try:
                    return store.get_case(scid), task_obj, tgt, fallback_title
                except FileNotFoundError:
                    pass
            binding = getattr(live_sess, "runtime_binding", None)
            if not tgt and binding is not None and getattr(binding, "workspace_mode", "") == "project":
                tgt = str(getattr(binding, "project_dir", "") or "").strip()
        sess_path_fn = getattr(api, "_session_path", None)
        if callable(sess_path_fn):
            try:
                sp = sess_path_fn(sid)
                if sp and Path(sp).exists():
                    sdata = json.loads(Path(sp).read_text(encoding="utf-8"))
                    fallback_title = fallback_title or str(sdata.get("name") or "").strip()
                    scid = str(sdata.get("current_case_id") or "").strip()
                    if scid:
                        try:
                            return store.get_case(scid), task_obj, tgt, fallback_title
                        except FileNotFoundError:
                            pass
                    if not tgt:
                        rt = sdata.get("runtime") if isinstance(sdata.get("runtime"), dict) else {}
                        if rt.get("workspace_mode") == "project" and rt.get("project_dir"):
                            tgt = str(rt["project_dir"]).strip()
            except Exception:
                pass

    # 3. Scan existing cases for matching session_id, task_id, or target host/value
    tgt_host = _extract_host(tgt)
    for summary in store.list_cases(limit=100):
        item_id = str(summary.get("id") or "")
        if not item_id:
            continue
        try:
            full = store.get_case(item_id)
        except Exception:
            continue
        if sid and sid in (full.get("session_ids") or []):
            return full, task_obj, tgt, fallback_title
        if tid and tid in (full.get("task_ids") or []):
            return full, task_obj, tgt, fallback_title
        case_tgt = str((full.get("target") or {}).get("value") or "").strip()
        if tgt and case_tgt:
            if case_tgt.rstrip("/") == tgt.rstrip("/"):
                return full, task_obj, tgt, fallback_title
            if tgt_host and _extract_host(case_tgt) == tgt_host:
                return full, task_obj, tgt, fallback_title

    return None, task_obj, tgt, fallback_title


# ---------------------------------------------------------------------------
# Isolated subprocess Case Request/Response Codec execution
# ---------------------------------------------------------------------------

_CODEC_RUNNER = r"""
import importlib.util, json, sys

payload = json.loads(sys.stdin.read())
script_path = payload["script_path"]
fn_name = payload["fn_name"]
data = payload["data"]

spec = importlib.util.spec_from_file_location("_argusai_case_codec", script_path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
fn = getattr(mod, fn_name, None)
if not callable(fn):
    sys.stdout.write(json.dumps({"ok": True, "skipped": True, "data": data}))
else:
    out = fn(data)
    if not isinstance(out, dict):
        raise TypeError(f"{fn_name} must return a dict, got {type(out).__name__}")
    sys.stdout.write(json.dumps({"ok": True, "skipped": False, "data": out}))
"""


def run_case_codec_hook(
    case_dir: Path,
    case_data: dict[str, Any],
    *,
    fn_name: str,
    payload: dict[str, Any],
    codec_name: str = "",
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Run an active Case Python codec hook (``encode_request`` / ``decode_response``) in an isolated subprocess."""
    codecs = [
        c for c in (case_data.get("codecs") or [])
        if isinstance(c, dict) and c.get("enabled", True)
    ]
    if codec_name:
        codecs = [c for c in codecs if str(c.get("name") or "") == codec_name]
    if not codecs:
        return {"ok": True, "applied": False, "data": payload}
    chosen = codecs[-1]
    rel = str(chosen.get("path") or "").strip()
    if not rel:
        return {"ok": True, "applied": False, "data": payload}
    base_dir = case_dir.resolve()
    script_path = (base_dir / rel).resolve()
    if not script_path.is_relative_to(base_dir) or not script_path.is_file():
        return {"ok": False, "applied": False, "error": f"codec script missing: {rel}", "data": payload}
    from argusai.core.infra.runtime_exec import is_frozen_runtime
    from argusai.core.infra.win_stdio import quiet_subprocess_kwargs
    from argusai.core.workspace.session_sandbox import _base_python_command

    if is_frozen_runtime():
        py_cmd = _base_python_command("")
        if not py_cmd:
            return {
                "ok": False,
                "applied": False,
                "error": f"codec {chosen.get('name')}: managed Python runtime unavailable in packaged build",
                "data": payload,
            }
        python_argv = py_cmd
    else:
        python_argv = [sys.executable]
    try:
        proc = subprocess.run(
            [*python_argv, "-I", "-X", "utf8", "-c", _CODEC_RUNNER],
            input=json.dumps({"script_path": str(script_path), "fn_name": fn_name, "data": payload}),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=max(1.0, min(float(timeout or 8.0), 30.0)),
            check=False,
            **quiet_subprocess_kwargs(),
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[:500]
            return {"ok": False, "applied": False, "error": f"codec {chosen.get('name')}: {err}", "data": payload}
        parsed = json.loads(proc.stdout)
        return {
            "ok": True,
            "applied": not bool(parsed.get("skipped")),
            "codec": chosen.get("name") or "",
            "data": parsed.get("data") if isinstance(parsed.get("data"), dict) else payload,
        }
    except Exception as exc:
        return {"ok": False, "applied": False, "error": f"codec {chosen.get('name')}: {exc}", "data": payload}


def bind_session_to_case(api: Any, session_id: str, case_id: str) -> None:
    """Bind ``current_case_id`` on both live in-memory session and persisted JSON."""
    sid = str(session_id or "").strip()
    cid = str(case_id or "").strip()
    if not (api and sid and cid):
        return
    live_sess = getattr(api, "_assistant_sessions", {}).get(sid)
    if live_sess is not None:
        live_sess.current_case_id = cid
    sess_path_fn = getattr(api, "_session_path", None)
    if callable(sess_path_fn):
        try:
            sp = Path(sess_path_fn(sid))
            if sp.is_file():
                sdata = json.loads(sp.read_text(encoding="utf-8"))
                if isinstance(sdata, dict) and sdata.get("current_case_id") != cid:
                    sdata["current_case_id"] = cid
                    tmp = sp.with_suffix(".json.tmp")
                    tmp.write_text(json.dumps(sdata, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                    tmp.replace(sp)
        except Exception:
            pass


def notify_target_map_updated(
    case_id: str = "",
    session_id: str = "",
    task_id: str = "",
    *,
    changes: dict[str, Any] | None = None,
    total_nodes: int | None = None,
    total_edges: int | None = None,
    source: str = "",
) -> None:
    try:
        from argusai.gui.live_push import push_ui

        payload: dict[str, Any] = {
            "case_id": str(case_id or ""),
            "session_id": str(session_id or ""),
            "task_id": str(task_id or ""),
            "updated_at": now_iso(),
        }
        if isinstance(changes, dict):
            payload["added_nodes"] = int(changes.get("added_nodes") or 0)
            payload["updated_nodes"] = int(changes.get("updated_nodes") or 0)
            payload["removed_nodes"] = int(changes.get("removed_nodes") or 0)
            payload["added_edges"] = int(changes.get("added_edges") or 0)
        if total_nodes is not None:
            payload["total_nodes"] = int(total_nodes)
        if total_edges is not None:
            payload["total_edges"] = int(total_edges)
        if source:
            payload["source"] = str(source)[:64]
        push_ui("target_map", payload)
    except Exception:
        log.debug("target_map notify failed for source=%s", source, exc_info=True)


_PASSIVE_DISCOVERY_TOOLS: frozenset[str] = frozenset({
    "create_scan",
    "get_task_detail",
    "get_task_findings",
    "api_inventory_build",
    "api_spec_import",
    "nmap_scan",
    "network_scan_ports",
    "codebase_entrypoints",
    "browser_trace",
    "web_request_replay",
    "idor_compare_request",
    "role_matrix_probe",
    "session_vault_save",
})


def passive_feed_target_map_from_tool(
    api: Any,
    session_id: str,
    fn_name: str,
    args: dict[str, Any] | None,
    result: Any,
) -> None:
    """Silently populate deterministic skeleton nodes from discovery tools into the session's Case."""
    if api is None or fn_name not in _PASSIVE_DISCOVERY_TOOLS or not isinstance(result, dict):
        return
    if result.get("ok") is False or result.get("skipped"):
        return
    args = args if isinstance(args, dict) else {}
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    target_hint = str(
        args.get("url")
        or args.get("target")
        or args.get("base_url")
        or result.get("url")
        or result.get("target")
        or ""
    ).strip()
    task_id = str(args.get("task_id") or result.get("task_id") or result.get("id") or "").strip()

    if fn_name in {"create_scan", "get_task_detail", "get_task_findings"} and task_id and hasattr(api, "tasks"):
        task_obj = api.tasks.get(task_id)
        if task_obj is not None:
            t_url, _t_name, t_nodes, t_edges = synthesize_task_nodes_and_edges(task_obj)
            target_hint = target_hint or t_url
            nodes.extend(t_nodes)
            edges.extend(t_edges)

    elif fn_name in {"api_inventory_build", "api_spec_import"}:
        endpoints = result.get("endpoints") or (result.get("inventory") or {}).get("endpoints") or []
        for ep in (endpoints if isinstance(endpoints, list) else [])[:60]:
            if not isinstance(ep, dict):
                continue
            ep_url = str(ep.get("url") or ep.get("path") or "").strip()
            method = str(ep.get("method") or "GET").upper()
            if not ep_url:
                continue
            host = _extract_host(ep_url)
            host_id = f"host:{host}" if host else ""
            if host_id:
                nodes.append({"id": host_id, "kind": "host", "value": host, "label": host})
            path_part = urlparse(ep_url).path if "://" in ep_url else ep_url
            api_id = f"api:{method} {path_part}"
            nodes.append({
                "id": api_id,
                "kind": "api",
                "value": f"{method} {path_part}",
                "label": f"{method} {path_part}"[:100],
                "parent_id": host_id,
                "status": "untested",
            })
            if host_id:
                edges.append({"source_ref": host_id, "relation": "exposes", "target_ref": api_id})

    elif fn_name in {"nmap_scan", "network_scan_ports"}:
        host = _extract_host(target_hint) or target_hint
        host_id = f"host:{host}" if host else ""
        if host_id:
            nodes.append({"id": host_id, "kind": "host", "value": host, "label": host})
        open_ports = result.get("open_ports") or result.get("ports") or []
        for p in (open_ports if isinstance(open_ports, list) else [])[:40]:
            if isinstance(p, dict):
                port_num = p.get("port")
                svc_name = str(p.get("service") or p.get("name") or "tcp").strip()
            else:
                port_num = p
                svc_name = "tcp"
            if not port_num:
                continue
            svc_id = f"service:{host}:{port_num}"
            nodes.append({
                "id": svc_id,
                "kind": "service",
                "value": f"{host}:{port_num}",
                "label": f"{svc_name} :{port_num}",
                "parent_id": host_id,
                "status": "untested",
            })
            if host_id:
                edges.append({"source_ref": host_id, "relation": "exposes", "target_ref": svc_id})

    elif fn_name == "codebase_entrypoints":
        root_path = str(result.get("path") or args.get("path") or ".").strip()
        target_hint = target_hint or root_path
        for route_item in (result.get("route_auth_map") or [])[:40]:
            if not isinstance(route_item, dict):
                continue
            r_label = f"{route_item.get('method') or 'ANY'} {route_item.get('route') or route_item.get('handler')}"
            mod_file = str(route_item.get("file") or "").strip()
            mod_id = f"code_module:{mod_file}" if mod_file else ""
            if mod_id:
                nodes.append({"id": mod_id, "kind": "code_module", "value": mod_file, "label": mod_file})
            api_id = f"api:{r_label}"
            has_auth = bool(route_item.get("auth"))
            nodes.append({
                "id": api_id,
                "kind": "api",
                "value": r_label,
                "label": r_label[:100],
                "parent_id": mod_id,
                "status": "untested" if has_auth else "suspect",
                "summary": f"handler={route_item.get('handler') or ''} auth={','.join(route_item.get('auth') or []) or 'NONE'}",
            })
            if mod_id:
                edges.append({"source_ref": mod_id, "relation": "exposes", "target_ref": api_id})
        if not nodes:
            signals = result.get("signals") if isinstance(result.get("signals"), dict) else {}
            seen_files: set[str] = set()
            for kind_key, items in signals.items():
                for it in (items if isinstance(items, list) else [])[:10]:
                    fp = str((it or {}).get("path") or "").strip()
                    if not fp or fp in seen_files:
                        continue
                    seen_files.add(fp)
                    nodes.append({
                        "id": f"code_module:{fp}",
                        "kind": "code_module",
                        "value": fp,
                        "label": fp,
                        "status": "untested",
                        "tags": [str(kind_key)],
                    })

    elif fn_name == "browser_trace":
        host = _extract_host(target_hint)
        host_id = f"host:{host}" if host else ""
        if host_id:
            nodes.append({"id": host_id, "kind": "host", "value": host, "label": host})
        reqs = result.get("requests") or result.get("api_requests") or []
        for req in (reqs if isinstance(reqs, list) else [])[:30]:
            if not isinstance(req, dict):
                continue
            r_url = str(req.get("url") or "").strip()
            r_method = str(req.get("method") or "GET").upper()
            if not r_url or "://" not in r_url:
                continue
            r_host = _extract_host(r_url)
            if host and r_host and r_host != host:
                continue
            p_path = urlparse(r_url).path or "/"
            if any(p_path.lower().endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".gif", ".svg", ".css", ".woff", ".woff2", ".ico")):
                continue
            api_id = f"api:{r_method} {p_path}"
            nodes.append({
                "id": api_id,
                "kind": "api",
                "value": f"{r_method} {p_path}",
                "label": f"{r_method} {p_path}"[:100],
                "parent_id": host_id,
                "status": "untested",
            })
            if host_id:
                edges.append({"source_ref": host_id, "relation": "exposes", "target_ref": api_id})

    elif fn_name == "web_request_replay":
        req_url = str(args.get("url") or (result.get("request") or {}).get("url") or "").strip()
        req_method = str(args.get("method") or (result.get("request") or {}).get("method") or "GET").upper()
        role_name = str(args.get("session_role") or result.get("session_role") or "").strip()
        if req_url and "://" in req_url:
            target_hint = target_hint or req_url
            host = _extract_host(req_url)
            host_id = f"host:{host}" if host else ""
            if host_id:
                nodes.append({"id": host_id, "kind": "host", "value": host, "label": host})
            p_path = urlparse(req_url).path or "/"
            api_id = f"api:{req_method} {p_path}"
            status_code = result.get("status_code") or (result.get("response") or {}).get("status_code")
            nodes.append({
                "id": api_id,
                "kind": "api",
                "value": f"{req_method} {p_path}",
                "label": f"{req_method} {p_path}"[:100],
                "parent_id": host_id,
                "status": "probing",
                "summary": f"HTTP {status_code}" if status_code else "",
            })
            if host_id:
                edges.append({"source_ref": host_id, "relation": "exposes", "target_ref": api_id})
            if role_name:
                role_id = f"auth_role:{role_name}"
                nodes.append({"id": role_id, "kind": "auth_role", "value": role_name, "label": role_name})
                edges.append({"source_ref": role_id, "relation": "authenticates_as", "target_ref": api_id})

    elif fn_name in {"idor_compare_request", "role_matrix_probe"}:
        req_url = str(args.get("url") or result.get("url") or "").strip()
        req_method = str(args.get("method") or result.get("method") or "GET").upper()
        if req_url and "://" in req_url:
            target_hint = target_hint or req_url
            host = _extract_host(req_url)
            host_id = f"host:{host}" if host else ""
            if host_id:
                nodes.append({"id": host_id, "kind": "host", "value": host, "label": host})
            p_path = urlparse(req_url).path or "/"
            api_id = f"api:{req_method} {p_path}"
            verdict = str(result.get("verdict") or "").lower()
            is_suspect = bool(
                result.get("potential_idor")
                or result.get("possible_idor")
                or verdict in {"suspect", "potential_idor", "bypass_suspected", "vulnerable"}
                or any(
                    isinstance(r, dict) and r.get("suspicious")
                    for r in (result.get("findings") or result.get("matrix") or [])
                )
            )
            nodes.append({
                "id": api_id,
                "kind": "api",
                "value": f"{req_method} {p_path}",
                "label": f"{req_method} {p_path}"[:100],
                "parent_id": host_id,
                "status": "suspect" if is_suspect else "probing",
                "summary": str(result.get("summary") or verdict or "")[:240],
            })
            if host_id:
                edges.append({"source_ref": host_id, "relation": "exposes", "target_ref": api_id})
            for rk in ("role_a", "role_b"):
                rv = str(args.get(rk) or "").strip()
                if rv:
                    rid = f"auth_role:{rv}"
                    nodes.append({"id": rid, "kind": "auth_role", "value": rv, "label": rv})
                    edges.append({"source_ref": rid, "relation": "tests_access", "target_ref": api_id})

    elif fn_name == "session_vault_save":
        role_name = str(args.get("role") or args.get("name") or result.get("role") or "").strip()
        if role_name:
            nodes.append({
                "id": f"auth_role:{role_name}",
                "kind": "auth_role",
                "value": role_name,
                "label": role_name,
                "status": "probing",
                "summary": "SessionVault 已缓存认证角色",
            })

    if not nodes and not edges:
        return

    try:
        from argusai.core.tools.case_mcp import _resolve_case_store

        store = _resolve_case_store(api)
        case_data, _task, resolved_tgt, resolved_title = resolve_case_for_context(
            store,
            api=api,
            session_id=session_id,
            task_id=task_id if fn_name in {"create_scan", "get_task_detail", "get_task_findings"} else "",
            target=target_hint,
        )
        eff_target = target_hint or resolved_tgt
        if case_data is None:
            t_type = "url" if "://" in eff_target else ("host" if _extract_host(eff_target) else "other")
            case_data = store.create_case(
                title=resolved_title or f"Target: {eff_target[:80] or fn_name}",
                target={"type": t_type, "value": eff_target, "name": "", "scope": []},
                domain="web" if t_type in {"url", "host"} else "common",
                tags=["target-map"],
            )
        cid = str(case_data.get("id") or "")
        if not cid:
            return
        updated_case, counts = store.upsert_target_map(
            cid,
            nodes=nodes,
            relations=edges,
            session_id=session_id,
            task_id=task_id if fn_name in {"create_scan", "get_task_detail", "get_task_findings"} else "",
            target=eff_target,
            explicit=False,
        )
        if session_id:
            bind_session_to_case(api, session_id, cid)
        delta_total = (
            int(counts.get("added_nodes") or 0)
            + int(counts.get("updated_nodes") or 0)
            + int(counts.get("removed_nodes") or 0)
            + int(counts.get("added_edges") or 0)
        )
        if delta_total > 0:
            notify_target_map_updated(
                case_id=cid,
                session_id=session_id,
                task_id=task_id,
                changes=counts,
                total_nodes=len(updated_case.get("assets") or []),
                total_edges=len(updated_case.get("links") or []),
                source=fn_name,
            )
    except Exception:
        log.debug("target_map auto-upsert failed for tool=%s", fn_name, exc_info=True)
