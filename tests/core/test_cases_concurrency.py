"""Concurrency tests for CaseStore atomic persistence and per-case locking."""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor

from argusai.core.workspace.cases import CaseStore


def test_case_store_concurrent_mutations_preserve_all_records(tmp_path) -> None:
    store = CaseStore(tmp_path / "cases")
    case = store.create_case(title="Concurrent case")
    case_id = case["id"]
    case_dir = tmp_path / "cases" / case_id

    num_threads = 10
    per_thread = 5
    barrier = threading.Barrier(num_threads)

    expected_art_titles: set[str] = set()
    expected_ev_titles: set[str] = set()
    expected_link_sources: set[str] = set()
    expected_asset_ids: set[str] = set()
    expected_lock = threading.Lock()

    def worker(worker_idx: int) -> None:
        barrier.wait(timeout=10.0)
        for item_idx in range(per_thread):
            art_title = f"art-{worker_idx}-{item_idx}"
            ev_title = f"ev-{worker_idx}-{item_idx}"
            link_src = f"todo:worker-{worker_idx}-{item_idx}"
            asset_id = f"api:worker-{worker_idx}-{item_idx}"

            artifact = store.add_artifact(
                case_id,
                kind="note",
                title=art_title,
                content=f"payload-{worker_idx}-{item_idx}",
                filename=f"art_{worker_idx}_{item_idx}.txt",
            )
            evidence = store.add_evidence(
                case_id,
                kind="note",
                title=ev_title,
                artifact_refs=[artifact["id"]],
                summary=f"summary-{worker_idx}-{item_idx}",
            )
            store.add_link(
                case_id,
                source_ref=link_src,
                relation="produced",
                target_ref=f"evidence:{evidence['id']}",
            )
            store.upsert_target_map(
                case_id,
                nodes=[
                    {
                        "id": asset_id,
                        "kind": "api",
                        "value": f"/api/w{worker_idx}/item-{item_idx}",
                        "label": f"Endpoint {worker_idx}-{item_idx}",
                    }
                ],
                explicit=True,
            )
            with expected_lock:
                expected_art_titles.add(art_title)
                expected_ev_titles.add(ev_title)
                expected_link_sources.add(link_src)
                expected_asset_ids.add(asset_id)

    with ThreadPoolExecutor(max_workers=num_threads) as executor:
        futures = [executor.submit(worker, idx) for idx in range(num_threads)]
        for fut in futures:
            fut.result()

    case_json_path = case_dir / "case.json"
    assert case_json_path.exists()
    persisted = json.loads(case_json_path.read_text(encoding="utf-8"))

    # No leftover atomic write temp files anywhere under the case directory.
    assert list(case_dir.rglob("*.tmp")) == []

    expected_total = num_threads * per_thread
    artifacts = persisted["artifacts"]
    evidence = persisted["evidence"]
    links = persisted["links"]
    assets = persisted["assets"]

    assert len(artifacts) == expected_total
    assert len(evidence) == expected_total
    assert len(links) == expected_total
    assert len(assets) == expected_total

    assert {item["title"] for item in artifacts} == expected_art_titles
    assert {item["title"] for item in evidence} == expected_ev_titles
    assert {item["source_ref"] for item in links} == expected_link_sources
    assert {item["id"] for item in assets} == expected_asset_ids

    events_path = case_dir / "events.jsonl"
    assert events_path.exists()
    event_rows = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(event_rows) == 1 + 4 * expected_total
    assert sum(1 for row in event_rows if row.get("kind") == "created") == 1
    assert sum(1 for row in event_rows if row.get("kind") == "link_added") == expected_total
    assert sum(1 for row in event_rows if row.get("kind") == "target_map_updated") == expected_total
    # Note: CaseStore._event spreads **data after "kind", so artifact/evidence
    # events carry the item kind ("note") rather than "artifact_added"/"evidence_added".
    assert sum(1 for row in event_rows if row.get("kind") == "note" and "path" in row) == expected_total
    assert sum(1 for row in event_rows if row.get("kind") == "note" and "path" not in row) == expected_total
