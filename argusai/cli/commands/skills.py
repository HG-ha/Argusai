"""``argusai skills`` — manage built-in, overridden, and custom Agent Skills."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import typer
from rich.table import Table

from argusai.cli.commands._host import fail, headless_api, ok_payload
from argusai.cli.ui import OPS_BORDER, get_console, set_json_mode

app = typer.Typer(
    name="skills",
    help="List, inspect, toggle, import, export, or remove Agent Skills.",
    rich_markup_mode="rich",
)


def _print_skills(rows: list[dict[str, Any]]) -> None:
    table = Table(
        title="Skills",
        show_header=True,
        header_style="accent",
        border_style=OPS_BORDER,
        box=None,
    )
    table.add_column("Name", style="meta", no_wrap=True)
    table.add_column("Source", no_wrap=True)
    table.add_column("State", no_wrap=True)
    table.add_column("Extras", style="hud.dim", no_wrap=True)
    table.add_column("Description")
    for row in rows:
        extras = []
        if row.get("has_scripts"):
            extras.append("scripts")
        if row.get("has_references"):
            extras.append("refs")
        if row.get("has_assets"):
            extras.append("assets")
        table.add_row(
            str(row.get("name") or ""),
            str(row.get("source") or "builtin"),
            "enabled" if row.get("enabled", True) else "disabled",
            ",".join(extras) or "-",
            str(row.get("description") or "")[:72],
        )
    get_console().print(table)


@app.command("list")
def list_cmd(
    source: str = typer.Option("", "--source", "-s", help="Filter: builtin/override/custom."),
    include_disabled: bool = typer.Option(True, "--all/--enabled-only", help="Include disabled skills."),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """List Agent Skills."""
    set_json_mode(json_out)
    api = headless_api()
    try:
        res = api.list_skills(include_disabled)
    finally:
        api.shutdown_background_services()
    if not isinstance(res, dict) or not res.get("ok"):
        fail(str((res or {}).get("error") or "list failed"), json_out=json_out)
    rows = [r for r in list(res.get("skills") or []) if isinstance(r, dict)]
    src = source.strip().lower()
    if src:
        rows = [r for r in rows if str(r.get("source") or "").lower() == src]
    if json_out:
        ok_payload({"skills": rows, "count": len(rows), "root": res.get("root", "")}, json_out=True)
        return
    _print_skills(rows)


@app.command("show")
def show_cmd(
    name: str = typer.Argument(..., help="Skill name or directory name."),
    resource: str = typer.Option("", "--resource", "-r", help="Optional relative file path (e.g. references/guide.md)."),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Print a skill's SKILL.md or one bundled resource file."""
    set_json_mode(json_out)
    api = headless_api()
    try:
        res = api.read_skill_file(name, resource) if resource.strip() else api.get_skill(name)
    finally:
        api.shutdown_background_services()
    if not isinstance(res, dict) or not res.get("ok"):
        fail(str((res or {}).get("error") or "skill not found"), json_out=json_out)
    if json_out:
        ok_payload(res, json_out=True)
        return
    if resource.strip():
        get_console().print(str(res.get("content") or ""))
    else:
        skill = dict(res.get("skill") or {})
        get_console().print(str(skill.get("raw") or skill.get("body") or ""))


@app.command("enable")
def enable_cmd(
    name: str = typer.Argument(..., help="Skill name or directory name."),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Enable a skill."""
    set_json_mode(json_out)
    api = headless_api()
    try:
        res = api.set_skill_enabled(name, True)
    finally:
        api.shutdown_background_services()
    if not isinstance(res, dict) or not res.get("ok"):
        fail(str((res or {}).get("error") or "enable failed"), json_out=json_out)
    ok_payload({"skill": res.get("skill")}, json_out=json_out, human=f"Enabled skill: {name}")


@app.command("disable")
def disable_cmd(
    name: str = typer.Argument(..., help="Skill name or directory name."),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Disable a skill."""
    set_json_mode(json_out)
    api = headless_api()
    try:
        res = api.set_skill_enabled(name, False)
    finally:
        api.shutdown_background_services()
    if not isinstance(res, dict) or not res.get("ok"):
        fail(str((res or {}).get("error") or "disable failed"), json_out=json_out)
    ok_payload({"skill": res.get("skill")}, json_out=json_out, human=f"Disabled skill: {name}")


@app.command("import")
def import_cmd(
    zip_path: Path = typer.Argument(..., exists=True, dir_okay=False, readable=True, help="Path to a skill .zip archive."),
    override: bool = typer.Option(True, "--override/--no-override", help="Replace existing user skill with same name."),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Import a skill .zip archive into the user skills directory."""
    set_json_mode(json_out)
    b64 = base64.b64encode(zip_path.read_bytes()).decode("ascii")
    api = headless_api()
    try:
        res = api.import_skill_zip(b64, override)
    finally:
        api.shutdown_background_services()
    if not isinstance(res, dict) or not res.get("ok"):
        fail(str((res or {}).get("error") or "import failed"), json_out=json_out)
    skill = dict(res.get("skill") or {})
    note = f"Imported skill: {skill.get('name')}"
    if skill.get("has_scripts"):
        note += " (contains scripts/ — review code before running)"
    ok_payload({"skill": skill}, json_out=json_out, human=note)


@app.command("export")
def export_cmd(
    name: str = typer.Argument(..., help="Skill name or directory name."),
    output: Path = typer.Option(..., "--output", "-o", help="Destination .zip path."),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Export a skill (SKILL.md + resources) to a .zip archive."""
    set_json_mode(json_out)
    api = headless_api()
    try:
        res = api.export_skill_zip(name)
    finally:
        api.shutdown_background_services()
    if not isinstance(res, dict) or not res.get("ok"):
        fail(str((res or {}).get("error") or "export failed"), json_out=json_out)
    raw = base64.b64decode(str(res.get("data_base64") or ""))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(raw)
    ok_payload({"path": str(output), "size": len(raw)}, json_out=json_out, human=f"Exported {name} -> {output} ({len(raw)} bytes)")


@app.command("remove")
def remove_cmd(
    name: str = typer.Argument(..., help="Custom or overridden skill name."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt."),
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Delete a custom skill or revert an overridden skill back to built-in."""
    set_json_mode(json_out)
    if not yes and not json_out:
        typer.confirm(f"Remove user copy/override of '{name}'?", abort=True)
    api = headless_api()
    try:
        res = api.delete_skill(name)
    finally:
        api.shutdown_background_services()
    if not isinstance(res, dict) or not res.get("ok"):
        fail(str((res or {}).get("error") or "remove failed"), json_out=json_out)
    verb = "Reverted to built-in" if res.get("reverted_to_builtin") else "Deleted"
    ok_payload(res, json_out=json_out, human=f"{verb}: {name}")


@app.command("dir")
def dir_cmd(
    json_out: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Print the active user skills directory path."""
    set_json_mode(json_out)
    api = headless_api()
    try:
        res = api.list_skills(True)
    finally:
        api.shutdown_background_services()
    if not isinstance(res, dict) or not res.get("ok"):
        fail(str((res or {}).get("error") or "dir lookup failed"), json_out=json_out)
    root = str(res.get("root") or "")
    ok_payload({"root": root, "builtin_root": res.get("builtin_root", "")}, json_out=json_out, human=root)
