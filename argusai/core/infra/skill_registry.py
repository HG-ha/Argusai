"""Read-only client and safe zip-staged installer for public Agent Skill catalogues.

Supports:
- ``skills.sh`` public search API (``https://skills.sh/api/search``)
- Direct GitHub repository browsing via the recursive Git tree API
  (``https://api.github.com/repos/<owner>/<repo>/git/trees/HEAD?recursive=1``)
  and raw file fetches from ``https://raw.githubusercontent.com``.

Remote skill content is untrusted input. Installation downloads only
``SKILL.md`` and validated companion files under ``scripts/``, ``references/``,
and ``assets/``, packs them into an in-memory archive, and delegates extraction
and validation to :func:`argusai.core.assistant.skill_store.import_skill_zip`.
Downloaded scripts are never executed automatically.
"""

from __future__ import annotations

import io
import json
import re
import threading
import time
import zipfile
from pathlib import PurePosixPath
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urljoin, urlparse
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener, urlopen

_STDLIB_URLOPEN = urlopen

from argusai.core.assistant import skill_store

SKILLS_SH_BASE_URL = "https://skills.sh"
GITHUB_API_BASE_URL = "https://api.github.com"
RAW_GITHUB_BASE_URL = "https://raw.githubusercontent.com"
DEFAULT_SEARCH_QUERY = "security"
MAX_JSON_RESPONSE_BYTES = 4_000_000
_TREE_CACHE_TTL_SECONDS = 600.0
_TREE_CACHE_MAX_REPOS = 64
_USER_AGENT = "ArgusAI-SkillMarketplace/1.0"

_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
_SKIP_TREE_SEGMENTS = {".git", ".github", "node_modules", "__pycache__", ".venv"}

CURATED_GITHUB_REPOS: tuple[dict[str, str], ...] = (
    {
        "repo": "cloudflare/security-audit-skill",
        "label": "Cloudflare Security Audit",
        "hint": "Security guidance and codebase audit workflows",
    },
    {
        "repo": "addyosmani/agent-skills",
        "label": "Addy Osmani Agent Skills",
        "hint": "Engineering, security hardening, and review skills",
    },
    {
        "repo": "firebase/agent-skills",
        "label": "Firebase Agent Skills",
        "hint": "Firebase rules auditing and backend workflows",
    },
    {
        "repo": "vercel-labs/agent-skills",
        "label": "Vercel Labs Agent Skills",
        "hint": "Frontend, React, and web guidelines",
    },
    {
        "repo": "mattpocock/skills",
        "label": "Matt Pocock Skills",
        "hint": "Code review and TypeScript development workflows",
    },
)

QUICK_SEARCH_TOPICS: tuple[str, ...] = (
    "security",
    "audit",
    "pentest",
    "reverse",
    "cloud",
    "code-review",
    "web",
    "testing",
    "python",
)

_CACHE_LOCK = threading.Lock()
_TREE_CACHE: dict[str, tuple[float, list[dict[str, Any]], bool]] = {}


def _text(value: Any, cap: int = 500) -> str:
    return str(value or "").strip()[:cap]


def _nonnegative_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def parse_github_repo(raw: str) -> str:
    """Normalize ``owner/repo`` or a ``github.com`` URL into strict ``owner/repo``."""
    text = str(raw or "").strip()
    if not text:
        raise ValueError("GitHub repository is required (owner/repo)")
    if "://" in text:
        parsed = urlparse(text)
        if parsed.scheme.lower() not in {"http", "https"}:
            raise ValueError("Only http/https GitHub repository URLs are supported")
        host = (parsed.hostname or "").lower()
        if host not in {"github.com", "www.github.com"}:
            raise ValueError("Only github.com repositories are supported")
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) < 2:
            raise ValueError("GitHub URL must include owner and repository name")
        text = f"{parts[0]}/{parts[1]}"
    if text.endswith(".git"):
        text = text[:-4]
    text = text.strip("/")
    if not _REPO_RE.match(text):
        raise ValueError("Repository must match owner/repo")
    owner, repo = text.split("/", 1)
    if owner in {".", ".."} or repo in {".", ".."}:
        raise ValueError("Invalid repository path segment")
    return f"{owner}/{repo}"


_ALLOWED_MARKETPLACE_HOSTS = frozenset({
    "skills.sh",
    "api.github.com",
    "raw.githubusercontent.com",
})


def _validate_marketplace_url(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme.lower() != "https" or host not in _ALLOWED_MARKETPLACE_HOSTS:
        raise ValueError("Blocked non-allowlisted marketplace host")
    return host


class _AllowlistedRedirectHandler(HTTPRedirectHandler):
    """Re-validate scheme and host allowlist on every redirect hop."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urljoin(req.full_url, newurl)
        _validate_marketplace_url(target)
        return super().redirect_request(req, fp, code, msg, headers, target)


def _decode_skill_markdown(raw_bytes: bytes) -> str:
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Remote SKILL.md is not valid UTF-8") from exc


def _read_url_bytes(url: str, *, max_bytes: int, accept: str = "*/*", timeout: float = 15.0) -> bytes:
    host = _validate_marketplace_url(url)
    req = Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": accept,
        },
    )
    try:
        from argusai.core.infra.tls import create_tls_context

        tls_ctx = create_tls_context()
        if urlopen is not _STDLIB_URLOPEN:
            response_cm = urlopen(req, timeout=timeout, context=tls_ctx)
        else:
            opener = build_opener(_AllowlistedRedirectHandler(), HTTPSHandler(context=tls_ctx))
            response_cm = opener.open(req, timeout=timeout)
        with response_cm as resp:
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"Response exceeds {max_bytes} byte limit")
                chunks.append(chunk)
            return b"".join(chunks)
    except HTTPError as exc:
        if host == "api.github.com" and exc.code == 403:
            raise RuntimeError("GitHub API rate limit reached; try again later") from exc
        if exc.code == 404:
            raise FileNotFoundError(f"Marketplace resource not found ({url})") from exc
        raise RuntimeError(f"Marketplace HTTP {exc.code} error") from exc
    except URLError as exc:
        raise RuntimeError(f"Network error contacting marketplace: {exc.reason}") from exc


def _default_json_get(url: str) -> dict[str, Any]:
    raw = _read_url_bytes(url, max_bytes=MAX_JSON_RESPONSE_BYTES, accept="application/json")
    data = json.loads(raw.decode("utf-8", errors="replace"))
    if not isinstance(data, dict):
        raise ValueError("Marketplace returned unexpected JSON payload")
    return data


def _default_bytes_get(url: str) -> bytes:
    return _read_url_bytes(url, max_bytes=skill_store.MAX_IMPORT_FILE_BYTES)


def _fetch_repo_tree(
    repo: str,
    *,
    json_requester: Callable[[str], dict[str, Any]] | None = None,
    bypass_cache: bool = False,
) -> tuple[list[dict[str, Any]], bool]:
    clean_repo = parse_github_repo(repo)
    now = time.monotonic()
    if json_requester is None and not bypass_cache:
        with _CACHE_LOCK:
            cached = _TREE_CACHE.get(clean_repo)
            if cached and (now - cached[0]) < _TREE_CACHE_TTL_SECONDS:
                return cached[1], cached[2]

    url = f"{GITHUB_API_BASE_URL}/repos/{clean_repo}/git/trees/HEAD?recursive=1"
    payload = json_requester(url) if json_requester is not None else _default_json_get(url)
    raw_tree = payload.get("tree")
    if not isinstance(raw_tree, list):
        raise ValueError("GitHub repository tree response is invalid")
    blobs: list[dict[str, Any]] = []
    for entry in raw_tree:
        if not isinstance(entry, dict) or entry.get("type") != "blob":
            continue
        path = str(entry.get("path") or "").replace("\\", "/").strip("/")
        if not path:
            continue
        pure = PurePosixPath(path)
        if any(p in {"", ".", ".."} or p in _SKIP_TREE_SEGMENTS for p in pure.parts):
            continue
        blobs.append({"path": pure.as_posix(), "size": _nonnegative_int(entry.get("size"))})
    truncated = bool(payload.get("truncated"))

    if json_requester is None:
        with _CACHE_LOCK:
            if len(_TREE_CACHE) >= _TREE_CACHE_MAX_REPOS:
                oldest = min(_TREE_CACHE.items(), key=lambda item: item[1][0])[0]
                _TREE_CACHE.pop(oldest, None)
            _TREE_CACHE[clean_repo] = (now, blobs, truncated)
    return blobs, truncated


def _collect_companions(
    blobs: list[dict[str, Any]],
    skill_dir: str,
) -> dict[str, list[dict[str, Any]]]:
    buckets: dict[str, list[dict[str, Any]]] = {d: [] for d in skill_store.RESOURCE_DIRS}
    seen_rels: set[str] = set()
    prefix = f"{skill_dir}/" if skill_dir else ""
    for item in blobs:
        path = item["path"]
        if prefix:
            if not path.startswith(prefix):
                continue
            rel = path[len(prefix):]
        else:
            rel = path
        if rel == "SKILL.md":
            continue
        parts = PurePosixPath(rel).parts
        if not parts:
            continue
        if any(p in skill_store._IGNORED_NAMES or p.startswith(".") for p in parts):
            continue
        if PurePosixPath(rel).suffix.lower() in skill_store._IGNORED_SUFFIXES:
            continue
        bucket_name = parts[0]
        dest_rel = rel
        if bucket_name not in skill_store.RESOURCE_DIRS:
            # Many community skills (e.g. cloudflare/security-audit-skill) store
            # reference markdown docs directly beside SKILL.md. Map only flat
            # sibling prose docs inside a nested skill_dir into references/;
            # never relocate arbitrary scripts or repo-root files.
            fname = parts[0]
            if (
                skill_dir
                and len(parts) == 1
                and PurePosixPath(fname).suffix.lower() in {".md", ".markdown", ".txt"}
                and not fname.upper().startswith(("README", "LICENSE", "NOTICE", "CHANGELOG"))
            ):
                bucket_name = "references"
                dest_rel = f"references/{fname}"
            else:
                continue
        try:
            clean_rel = skill_store.validate_resource_relpath(dest_rel, allow_skill_md=False)
        except ValueError:
            continue
        if clean_rel in seen_rels:
            continue
        seen_rels.add(clean_rel)
        buckets[bucket_name].append({"path": path, "rel": clean_rel, "size": item["size"]})
    for bucket in buckets.values():
        bucket.sort(key=lambda row: row["rel"])
    return buckets


def _discover_skills_in_tree(repo: str, blobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    repo_name = repo.split("/", 1)[1]
    out: list[dict[str, Any]] = []
    for item in blobs:
        path = item["path"]
        if path != "SKILL.md" and not path.endswith("/SKILL.md"):
            continue
        pure = PurePosixPath(path)
        if any(p.startswith(".") for p in pure.parts[:-1]):
            continue
        skill_dir = "" if path == "SKILL.md" else pure.parent.as_posix()
        slug = pure.parent.name if skill_dir else repo_name
        companions = _collect_companions(blobs, skill_dir)
        scripts = companions["scripts"]
        refs = companions["references"]
        assets = companions["assets"]
        gh_url = (
            f"https://github.com/{repo}/blob/HEAD/{quote(path, safe='/')}"
            if path
            else f"https://github.com/{repo}"
        )
        out.append(
            {
                "source": "github",
                "id": f"{repo}/{skill_dir or slug}",
                "repo": repo,
                "skill_id": slug,
                "name": slug,
                "skill_dir": skill_dir,
                "skill_path": path,
                "installs": 0,
                "scripts_count": len(scripts),
                "references_count": len(refs),
                "assets_count": len(assets),
                "has_scripts": bool(scripts),
                "has_resources": bool(refs or assets),
                "github_url": gh_url,
                "skills_sh_url": f"{SKILLS_SH_BASE_URL}/{quote(repo, safe='/')}/{quote(slug, safe='')}",
                "_companions": companions,
            }
        )
    out.sort(key=lambda row: (row["name"].lower(), row["skill_path"].lower()))
    return out


def _resolve_skill_entry(
    repo: str,
    skill_id: str,
    skill_path: str = "",
    *,
    json_requester: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    clean_repo = parse_github_repo(repo)
    blobs, _ = _fetch_repo_tree(clean_repo, json_requester=json_requester)
    candidates = _discover_skills_in_tree(clean_repo, blobs)
    if not candidates:
        raise FileNotFoundError(f"No SKILL.md found in {clean_repo}")

    want_path = str(skill_path or "").replace("\\", "/").strip("/")
    want_id = str(skill_id or "").strip().lower()
    if want_path:
        hit = next((c for c in candidates if c["skill_path"] == want_path), None)
        if hit is not None:
            return hit

    if want_id:
        preferred = (
            f"skills/{want_id}/skill.md",
            f"{want_id}/skill.md",
        )
        for pref in preferred:
            hit = next((c for c in candidates if c["skill_path"].lower() == pref), None)
            if hit is not None:
                return hit
        hit = next((c for c in candidates if c["skill_id"].lower() == want_id), None)
        if hit is not None:
            return hit

    non_example = [
        c for c in candidates
        if not c["skill_path"].lower().startswith(("bench/", "test/", "tests/", "examples/"))
    ]
    if len(non_example) == 1:
        return non_example[0]
    root_hit = next((c for c in candidates if c["skill_path"] == "SKILL.md"), None)
    if root_hit is not None:
        return root_hit
    if len(candidates) == 1:
        return candidates[0]
    raise FileNotFoundError(
        f"Could not locate skill '{skill_id or skill_path}' in {clean_repo}"
    )


def _public_entry(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if not k.startswith("_")}


def search_skills_sh(
    query: str = "",
    limit: int = 40,
    *,
    json_requester: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Search the public ``skills.sh`` index (minimum query length is 2)."""
    clean_q = _text(query, 120)
    effective_q = clean_q if len(clean_q) >= 2 else DEFAULT_SEARCH_QUERY
    clean_limit = max(1, min(int(limit or 40), 100))
    url = f"{SKILLS_SH_BASE_URL}/api/search?{urlencode({'q': effective_q, 'limit': clean_limit})}"
    payload = json_requester(url) if json_requester is not None else _default_json_get(url)
    raw_items = payload.get("skills")
    if not isinstance(raw_items, list):
        raise ValueError("skills.sh returned unexpected payload")

    skills: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in raw_items:
        if not isinstance(row, dict):
            continue
        raw_repo = _text(row.get("source"), 220)
        try:
            repo = parse_github_repo(raw_repo)
        except ValueError:
            continue
        skill_id = _text(row.get("skillId") or row.get("name"), 120)
        name = _text(row.get("name") or skill_id, 120)
        entry_id = _text(row.get("id") or f"{repo}/{skill_id}", 320)
        if not skill_id or entry_id in seen:
            continue
        seen.add(entry_id)
        skills.append(
            {
                "source": "skills_sh",
                "id": entry_id,
                "repo": repo,
                "skill_id": skill_id,
                "name": name,
                "skill_dir": "",
                "skill_path": "",
                "installs": _nonnegative_int(row.get("installs")),
                "scripts_count": 0,
                "references_count": 0,
                "assets_count": 0,
                "has_scripts": False,
                "has_resources": False,
                "github_url": f"https://github.com/{repo}",
                "skills_sh_url": f"{SKILLS_SH_BASE_URL}/{quote(repo, safe='/')}/{quote(skill_id, safe='')}",
            }
        )

    return {
        "ok": True,
        "source": "skills_sh",
        "query": clean_q,
        "effective_query": effective_q,
        "limit": clean_limit,
        "count": len(skills),
        "skills": skills,
        "topics": list(QUICK_SEARCH_TOPICS),
        "curated_repos": [dict(r) for r in CURATED_GITHUB_REPOS],
    }


def list_github_repo_skills(
    repo: str,
    query: str = "",
    limit: int = 100,
    *,
    json_requester: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Discover all ``SKILL.md`` packages in a public GitHub repository."""
    raw_repo = _text(repo, 300) or CURATED_GITHUB_REPOS[0]["repo"]
    clean_repo = parse_github_repo(raw_repo)
    blobs, truncated = _fetch_repo_tree(clean_repo, json_requester=json_requester)
    discovered = [_public_entry(row) for row in _discover_skills_in_tree(clean_repo, blobs)]
    clean_q = _text(query, 120).lower()
    if clean_q:
        discovered = [
            item for item in discovered
            if clean_q in f"{item['name']} {item['skill_id']} {item['skill_path']}".lower()
        ]
    clean_limit = max(1, min(int(limit or 100), 200))
    return {
        "ok": True,
        "source": "github",
        "repo": clean_repo,
        "query": _text(query, 120),
        "effective_query": clean_repo,
        "limit": clean_limit,
        "count": len(discovered[:clean_limit]),
        "total": len(discovered),
        "truncated": truncated,
        "skills": discovered[:clean_limit],
        "topics": list(QUICK_SEARCH_TOPICS),
        "curated_repos": [dict(r) for r in CURATED_GITHUB_REPOS],
    }


def search_skill_marketplace(
    source: str = "skills_sh",
    query: str = "",
    limit: int = 40,
    *,
    json_requester: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Dispatch marketplace search to ``skills_sh`` or direct ``github`` repo browsing."""
    clean_source = _text(source, 40).lower() or "skills_sh"
    if clean_source == "skills_sh":
        return search_skills_sh(query=query, limit=limit, json_requester=json_requester)
    if clean_source == "github":
        return list_github_repo_skills(repo=query, limit=limit, json_requester=json_requester)
    raise ValueError(f"Unsupported skill marketplace source: {clean_source}")


def _raw_github_bytes(
    repo: str,
    path: str,
    *,
    bytes_requester: Callable[[str], bytes] | None = None,
) -> bytes:
    url = f"{RAW_GITHUB_BASE_URL}/{repo}/HEAD/{quote(path, safe='/')}"
    return bytes_requester(url) if bytes_requester is not None else _default_bytes_get(url)


def fetch_marketplace_skill_preview(
    repo: str,
    skill_id: str,
    skill_path: str = "",
    *,
    source: str = "skills_sh",
    json_requester: Callable[[str], dict[str, Any]] | None = None,
    bytes_requester: Callable[[str], bytes] | None = None,
) -> dict[str, Any]:
    """Fetch and parse a remote skill's ``SKILL.md`` and companion file inventory."""
    entry = _resolve_skill_entry(
        repo=repo,
        skill_id=skill_id,
        skill_path=skill_path,
        json_requester=json_requester,
    )
    raw_bytes = _raw_github_bytes(entry["repo"], entry["skill_path"], bytes_requester=bytes_requester)
    if len(raw_bytes) > skill_store.MAX_TEXT_FILE_BYTES:
        raise ValueError("Remote SKILL.md exceeds 2 MiB size limit")
    raw_text = _decode_skill_markdown(raw_bytes)

    validation_error = ""
    try:
        meta, body = skill_store.validate_skill_markdown(raw_text, expected_name=entry["skill_id"])
    except ValueError as exc:
        validation_error = str(exc)
        meta, body = skill_store._parse_frontmatter_lenient(raw_text)

    companions = entry["_companions"]
    name = _text(meta.get("name") or entry["skill_id"], 64) or entry["skill_id"]
    description = _text(meta.get("description"), 1000)
    if not description:
        description = body.splitlines()[0].strip()[:300] if body else name

    return {
        "ok": True,
        "source": _text(source, 40) or "skills_sh",
        "repo": entry["repo"],
        "skill_id": entry["skill_id"],
        "skill_path": entry["skill_path"],
        "name": name,
        "dir_name": name,
        "description": description,
        "body": body,
        "raw": raw_text,
        "line_count": len(raw_text.splitlines()),
        "trigger_keywords": skill_store._string_list(
            meta.get("trigger-keywords") or meta.get("trigger_keywords")
        ),
        "trigger_tools": skill_store._string_list(
            meta.get("trigger-tools") or meta.get("trigger_tools")
        ),
        "scripts": [c["rel"] for c in companions["scripts"]],
        "references": [c["rel"] for c in companions["references"]],
        "assets": [c["rel"] for c in companions["assets"]],
        "has_scripts": bool(companions["scripts"]),
        "has_resources": bool(companions["references"] or companions["assets"]),
        "github_url": entry["github_url"],
        "skills_sh_url": entry["skills_sh_url"],
        "validation_error": validation_error,
    }


def install_marketplace_skill(
    repo: str,
    skill_id: str,
    skill_path: str = "",
    *,
    override_existing: bool = True,
    user_dir: Any = None,
    builtin_dir: Any = None,
    api: Any = None,
    json_requester: Callable[[str], dict[str, Any]] | None = None,
    bytes_requester: Callable[[str], bytes] | None = None,
) -> dict[str, Any]:
    """Download a remote skill package and install it via ``skill_store.import_skill_zip``."""
    entry = _resolve_skill_entry(
        repo=repo,
        skill_id=skill_id,
        skill_path=skill_path,
        json_requester=json_requester,
    )
    companions = entry["_companions"]
    all_files = [
        item
        for bucket in skill_store.RESOURCE_DIRS
        for item in companions[bucket]
    ]
    if len(all_files) + 1 > skill_store.MAX_IMPORT_FILES:
        raise ValueError(
            f"Skill package contains too many files (max {skill_store.MAX_IMPORT_FILES})"
        )

    skill_md_bytes = _raw_github_bytes(
        entry["repo"],
        entry["skill_path"],
        bytes_requester=bytes_requester,
    )
    if len(skill_md_bytes) > skill_store.MAX_TEXT_FILE_BYTES:
        raise ValueError("Remote SKILL.md exceeds 2 MiB size limit")
    skill_md_text = _decode_skill_markdown(skill_md_bytes)
    meta, _ = skill_store.validate_skill_markdown(skill_md_text, expected_name=entry["skill_id"])
    raw_name = str(meta.get("name") or entry["skill_id"]).strip()
    target_name = skill_store.validate_skill_name(raw_name)

    total_bytes = len(skill_md_bytes)
    if total_bytes > skill_store.MAX_IMPORT_TOTAL_BYTES:
        raise ValueError("Skill package exceeds 10 MiB total limit")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{target_name}/SKILL.md", skill_md_bytes)
        for item in all_files:
            if item["size"] > skill_store.MAX_IMPORT_FILE_BYTES:
                raise ValueError(f"Resource file exceeds size limit: {item['rel']}")
            data = _raw_github_bytes(entry["repo"], item["path"], bytes_requester=bytes_requester)
            if len(data) > skill_store.MAX_IMPORT_FILE_BYTES:
                raise ValueError(f"Resource file exceeds size limit: {item['rel']}")
            total_bytes += len(data)
            if total_bytes > skill_store.MAX_IMPORT_TOTAL_BYTES:
                raise ValueError("Skill package exceeds 10 MiB total limit")
            zf.writestr(f"{target_name}/{item['rel']}", data)

    return skill_store.import_skill_zip(
        buf.getvalue(),
        override_existing=bool(override_existing),
        user_dir=user_dir,
        builtin_dir=builtin_dir,
        api=api,
    )


__all__ = [
    "CURATED_GITHUB_REPOS",
    "DEFAULT_SEARCH_QUERY",
    "GITHUB_API_BASE_URL",
    "QUICK_SEARCH_TOPICS",
    "RAW_GITHUB_BASE_URL",
    "SKILLS_SH_BASE_URL",
    "fetch_marketplace_skill_preview",
    "install_marketplace_skill",
    "list_github_repo_skills",
    "parse_github_repo",
    "search_skill_marketplace",
    "search_skills_sh",
]
