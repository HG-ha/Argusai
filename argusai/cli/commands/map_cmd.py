"""``argusai map`` — inspect or export target asset and relation maps."""

from __future__ import annotations

import json
from pathlib import Path

import typer
from rich.table import Table

from argusai.cli.commands._host import fail, headless_api, ok_payload
from argusai.cli.ui import OPS_BORDER, get_console, set_json_mode

app = typer.Typer(
    name="map",
    help="Inspect or export the target asset & relation map (target_map).",
    rich_markup_mode="rich",
)


def _load_map(
    *,
    case_id: str = "",
    session_id: str = "",
    task_id: str = "",
    target: str = "",
    status_filter: str = "",
    kind_filter: str = "",
) -> dict:
    api = headless_api()
    try:
        return api.get_target_map({
            "case_id": case_id,
            "session_id": session_id,
            "task_id": task_id,
            "target": target,
            "status_filter": status_filter,
            "kind_filter": kind_filter,
        })
    finally:
        api.shutdown_background_services()


@app.command("show")
def show_cmd(
    case_id: str = typer.Option("", "--case", "-c", help="Case id."),
    session_id: str = typer.Option("", "--session", "-s", help="Assistant session id."),
    task_id: str = typer.Option("", "--task", "-t", help="Scan task id."),
    target: str = typer.Option("", "--target", help="Target host or URL."),
    status: str = typer.Option("", "--status", help="Filter node status."),
    kind: str = typer.Option("", "--kind", help="Filter node kind."),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Show target asset map summary and nodes."""
    set_json_mode(json_out)
    res = _load_map(
        case_id=case_id,
        session_id=session_id,
        task_id=task_id,
        target=target,
        status_filter=status,
        kind_filter=kind,
    )
    if not isinstance(res, dict) or res.get("ok") is False:
        fail(str((res or {}).get("error") or "failed to load target map"), json_out=json_out)
    if json_out:
        ok_payload(res, json_out=True)
        return
    stats = dict(res.get("stats") or {})
    nodes = [n for n in list(res.get("nodes") or []) if isinstance(n, dict)]
    if not nodes and not res.get("has_map"):
        get_console().print("[muted](no target map found for selector)[/]")
        return
    table = Table(
        title=f"Target Map · {res.get('case_id') or res.get('target') or ''} "
              f"(nodes={stats.get('total_nodes', len(nodes))}, edges={stats.get('total_edges', 0)})",
        show_header=True,
        header_style="accent",
        border_style=OPS_BORDER,
        box=None,
    )
    table.add_column("ID", style="meta", no_wrap=True)
    table.add_column("Kind", no_wrap=True)
    table.add_column("Status", no_wrap=True)
    table.add_column("Label")
    for node in nodes[:120]:
        table.add_row(
            str(node.get("id") or "")[:20],
            str(node.get("kind") or ""),
            str(node.get("status") or ""),
            str(node.get("label") or node.get("name") or "")[:64],
        )
    get_console().print(table)


@app.command("export")
def export_cmd(
    output: Path = typer.Option(..., "--output", "-o", help="Output file path (.md or .json)."),
    case_id: str = typer.Option("", "--case", "-c", help="Case id."),
    session_id: str = typer.Option("", "--session", "-s", help="Assistant session id."),
    task_id: str = typer.Option("", "--task", "-t", help="Scan task id."),
    target: str = typer.Option("", "--target", help="Target host or URL."),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Export target asset map as Markdown or JSON."""
    set_json_mode(json_out)
    res = _load_map(case_id=case_id, session_id=session_id, task_id=task_id, target=target)
    if not isinstance(res, dict) or res.get("ok") is False:
        fail(str((res or {}).get("error") or "failed to load target map"), json_out=json_out)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.suffix.lower() == ".json":
        output.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        md = str(res.get("markdown") or "").strip()
        if not md:
            lines = [f"# Target Map: {res.get('case_id') or res.get('target') or ''}"]
            for node in list(res.get("nodes") or []):
                if isinstance(node, dict):
                    lines.append(f"- [{node.get('status') or ''}] ({node.get('kind') or ''}) {node.get('label') or node.get('id')}")
            md = "\n".join(lines) + "\n"
        output.write_text(md, encoding="utf-8")
    ok_payload({"path": str(output), "case_id": res.get("case_id", "")}, json_out=json_out, human=f"[ok]exported[/] {output}")
