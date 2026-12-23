"""GUI bridge methods for Agent Skills management (built-in + user overrides)."""

from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from argusai.core.assistant import skill_store
from argusai.core.assistant.skills import reload_skills

_MAX_ZIP_UPLOAD_BYTES = 12 * 1024 * 1024


def _summary(rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": rec["name"],
        "dir_name": rec["dir_name"],
        "source": rec["source"],
        "enabled": bool(rec.get("enabled", True)),
        "description": rec["description"],
        "trigger_tools": list(rec.get("trigger_tools") or []),
        "trigger_keywords": list(rec.get("trigger_keywords") or []),
        "inject_priority": int(rec.get("inject_priority") or 0),
        "disable_model_invocation": bool(rec.get("disable_model_invocation")),
        "user_invocable": rec.get("user_invocable", True) is not False,
        "has_scripts": bool(rec.get("has_scripts")),
        "has_references": bool(rec.get("has_references")),
        "has_assets": bool(rec.get("has_assets")),
        "resources": rec.get("resources") or {"scripts": [], "references": [], "assets": []},
        "line_count": int(rec.get("line_count") or 0),
        "body_chars": int(rec.get("body_chars") or 0),
        "path": rec.get("path", ""),
        "dir": rec.get("dir", ""),
    }


def _open_dir(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    if sys.platform.startswith("win"):
        os.startfile(str(target))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.run(["open", str(target)], check=False, timeout=10)
    else:
        subprocess.run(["xdg-open", str(target)], check=False, timeout=10)


class SkillsMixin:
    """Bridge methods backing the standalone Skills sidebar page."""

    def _skills_user_dir(self) -> Path:
        root = skill_store.resolve_user_skills_dir(api=self)
        skill_store.set_active_user_skills_dir(root)
        return root

    def _reload_skills_live(self, user_dir: Path) -> None:
        reload_skills(user_dir=user_dir)
        from argusai.gui.live_push import push_ui

        try:
            push_ui("skills", {"reason": "updated"})
        except Exception:
            pass
        # Preserve optional test/host hook if installed.
        notify = getattr(self, "_emit_live_event", None)
        if callable(notify):
            try:
                notify("skills", {"reason": "updated"})
            except Exception:
                pass

    def list_skills(self, include_disabled: bool = True) -> dict[str, Any]:
        try:
            u_dir = self._skills_user_dir()
            items = skill_store.load_all_skills(
                user_dir=u_dir,
                include_disabled=bool(include_disabled),
            )
            return {
                "ok": True,
                "skills": [_summary(item) for item in items],
                "root": str(u_dir),
                "builtin_root": str(skill_store.BUILTIN_SKILLS_DIR),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc), "skills": []}

    def get_skill(self, name: str) -> dict[str, Any]:
        try:
            u_dir = self._skills_user_dir()
            rec = skill_store.find_skill(str(name or ""), user_dir=u_dir, include_disabled=True)
            if rec is None:
                return {"ok": False, "error": "skill_not_found"}
            return {"ok": True, "skill": rec}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def save_skill(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            data = dict(payload or {})
            u_dir = self._skills_user_dir()
            name = str(data.get("name") or data.get("dir_name") or "").strip()
            raw = data.get("raw")
            if isinstance(raw, str) and raw.strip():
                markdown = raw
            else:
                markdown = skill_store.compose_skill_markdown(
                    name=name,
                    description=str(data.get("description") or "").strip(),
                    body=str(data.get("body") or ""),
                    trigger_keywords=list(data.get("trigger_keywords") or []),
                    trigger_tools=list(data.get("trigger_tools") or []),
                    inject_priority=int(data.get("inject_priority") or 0),
                    disable_model_invocation=bool(data.get("disable_model_invocation")),
                    user_invocable=data.get("user_invocable", True) is not False,
                )
            rec = skill_store.save_skill(name, markdown, user_dir=u_dir)
            self._reload_skills_live(u_dir)
            return {"ok": True, "skill": rec}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def delete_skill(self, name: str) -> dict[str, Any]:
        try:
            u_dir = self._skills_user_dir()
            res = skill_store.delete_skill(str(name or ""), user_dir=u_dir)
            self._reload_skills_live(u_dir)
            return res
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def set_skill_enabled(self, name: str, enabled: bool) -> dict[str, Any]:
        try:
            u_dir = self._skills_user_dir()
            rec = skill_store.set_skill_enabled(str(name or ""), bool(enabled), user_dir=u_dir)
            self._reload_skills_live(u_dir)
            return {"ok": True, "skill": _summary(rec)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def read_skill_file(self, name: str, rel_path: str) -> dict[str, Any]:
        try:
            u_dir = self._skills_user_dir()
            return skill_store.read_skill_file(
                str(name or ""),
                str(rel_path or ""),
                max_chars=200000,
                offset=0,
                user_dir=u_dir,
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def save_skill_file(self, name: str, rel_path: str, content: str) -> dict[str, Any]:
        try:
            u_dir = self._skills_user_dir()
            res = skill_store.save_skill_file(
                str(name or ""),
                str(rel_path or ""),
                str(content if content is not None else ""),
                user_dir=u_dir,
            )
            self._reload_skills_live(u_dir)
            rec = skill_store.find_skill(str(name or ""), user_dir=u_dir, include_disabled=True)
            if rec is not None:
                res["skill"] = rec
            return res
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def delete_skill_file(self, name: str, rel_path: str) -> dict[str, Any]:
        try:
            u_dir = self._skills_user_dir()
            res = skill_store.delete_skill_file(
                str(name or ""),
                str(rel_path or ""),
                user_dir=u_dir,
            )
            self._reload_skills_live(u_dir)
            rec = skill_store.find_skill(str(name or ""), user_dir=u_dir, include_disabled=True)
            if rec is not None:
                res["skill"] = rec
            return res
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def export_skill_zip(self, name: str) -> dict[str, Any]:
        try:
            u_dir = self._skills_user_dir()
            clean = skill_store.validate_skill_name(name)
            data = skill_store.export_skill_zip(clean, user_dir=u_dir)
            return {
                "ok": True,
                "filename": f"{clean}.zip",
                "data_base64": base64.b64encode(data).decode("ascii"),
                "size": len(data),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def import_skill_zip(self, data_base64: str, override_existing: bool = True) -> dict[str, Any]:
        try:
            u_dir = self._skills_user_dir()
            raw_b64 = str(data_base64 or "").strip()
            if not raw_b64:
                return {"ok": False, "error": "empty archive data"}
            # Strip optional data URL prefix.
            if "," in raw_b64 and raw_b64.lower().startswith("data:"):
                raw_b64 = raw_b64.split(",", 1)[1]
            data = base64.b64decode(raw_b64, validate=True)
            if len(data) > _MAX_ZIP_UPLOAD_BYTES:
                return {"ok": False, "error": "archive exceeds 12 MiB upload limit"}
            rec = skill_store.import_skill_zip(
                data,
                override_existing=bool(override_existing),
                user_dir=u_dir,
            )
            self._reload_skills_live(u_dir)
            return {"ok": True, "skill": rec}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def list_skill_tool_names(self) -> dict[str, Any]:
        try:
            from argusai.core.assistant.tools import build_tool_registry

            registry = build_tool_registry(api=self, allow_web_search=True)
            return {"ok": True, "tools": sorted(registry._tools.keys())}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "tools": []}

    def open_skills_dir(self, name: str = "") -> dict[str, Any]:
        try:
            u_dir = self._skills_user_dir()
            target = u_dir
            if str(name or "").strip():
                rec = skill_store.find_skill(str(name), user_dir=u_dir, include_disabled=True)
                if rec is not None:
                    target = Path(rec["dir"])
            _open_dir(target)
            return {"ok": True, "path": str(target)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _installed_skill_sources(self, user_dir: Path) -> dict[str, str]:
        mapping: dict[str, str] = {}
        try:
            for rec in skill_store.load_all_skills(user_dir=user_dir, include_disabled=True):
                src = str(rec.get("source") or "builtin")
                mapping[str(rec.get("dir_name") or "").lower()] = src
                mapping[str(rec.get("name") or "").lower()] = src
        except Exception:
            pass
        return mapping

    def search_skill_marketplace(
        self,
        source: str = "skills_sh",
        query: str = "",
        limit: int = 40,
    ) -> dict[str, Any]:
        try:
            from argusai.core.infra import skill_registry

            u_dir = self._skills_user_dir()
            res = skill_registry.search_skill_marketplace(
                source=str(source or "skills_sh"),
                query=str(query or ""),
                limit=int(limit or 40),
            )
            installed = self._installed_skill_sources(u_dir)
            for item in res.get("skills") or []:
                key = str(item.get("skill_id") or item.get("name") or "").lower()
                item["installed_source"] = installed.get(key, "")
            return res
        except Exception as exc:
            return {"ok": False, "error": str(exc), "skills": []}

    def preview_marketplace_skill(
        self,
        source: str = "skills_sh",
        repo: str = "",
        skill_id: str = "",
        skill_path: str = "",
    ) -> dict[str, Any]:
        try:
            from argusai.core.infra import skill_registry

            u_dir = self._skills_user_dir()
            res = skill_registry.fetch_marketplace_skill_preview(
                repo=str(repo or ""),
                skill_id=str(skill_id or ""),
                skill_path=str(skill_path or ""),
                source=str(source or "skills_sh"),
            )
            installed = self._installed_skill_sources(u_dir)
            name_key = str(res.get("name") or "").lower()
            id_key = str(res.get("skill_id") or "").lower()
            res["installed_source"] = installed.get(name_key) or installed.get(id_key) or ""
            return res
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def install_marketplace_skill(
        self,
        source: str = "skills_sh",
        repo: str = "",
        skill_id: str = "",
        skill_path: str = "",
        override_existing: bool = True,
    ) -> dict[str, Any]:
        try:
            from argusai.core.infra import skill_registry

            _ = source  # Reserved for future marketplace backends.
            u_dir = self._skills_user_dir()
            rec = skill_registry.install_marketplace_skill(
                repo=str(repo or ""),
                skill_id=str(skill_id or ""),
                skill_path=str(skill_path or ""),
                override_existing=bool(override_existing),
                user_dir=u_dir,
            )
            self._reload_skills_live(u_dir)
            return {"ok": True, "skill": rec}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
