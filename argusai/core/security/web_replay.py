"""Web-domain request parsing, replay, mutation and response diff primitives."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field, asdict
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

from argusai.core.infra.command import in_scope, normalize_scope


@dataclass
class WebRequest:
    url: str
    method: str = "GET"
    headers: dict[str, str] = field(default_factory=dict)
    body: str = ""
    interaction_id: str = ""
    source: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["method"] = (data.get("method") or "GET").upper()
        return data


def parse_request(
    *,
    url: str = "",
    method: str = "GET",
    headers: dict[str, str] | str | None = None,
    body: str = "",
    raw: str = "",
    source: str = "",
) -> dict[str, Any]:
    """Parse a raw HTTP request or explicit fields into a canonical request."""
    if raw:
        parsed = _parse_raw_http(raw, fallback_url=url)
        if parsed.get("ok"):
            parsed["request"]["source"] = source or "raw"
            return parsed
        return parsed
    req = WebRequest(
        url=str(url or ""),
        method=str(method or "GET").upper(),
        headers=_parse_headers(headers),
        body=str(body or ""),
        source=source,
    )
    return {"ok": True, "request": req.to_dict(), "injection_points": discover_injection_points(req.to_dict())}


def discover_injection_points(request: dict[str, Any]) -> list[dict[str, Any]]:
    url = str(request.get("url") or "")
    headers = {str(k): str(v) for k, v in (request.get("headers") or {}).items()}
    body = str(request.get("body") or "")
    points: list[dict[str, Any]] = []
    parsed = urlparse(url)
    for key, _value in parse_qsl(parsed.query, keep_blank_values=True):
        points.append({"location": "query", "name": key})
    for key in headers:
        if key.lower() in {"user-agent", "referer", "origin", "x-forwarded-for", "x-forwarded-host"}:
            points.append({"location": "header", "name": key})
    cookie = headers.get("Cookie") or headers.get("cookie") or ""
    for item in cookie.split(";"):
        if "=" in item:
            points.append({"location": "cookie", "name": item.split("=", 1)[0].strip()})
    content_type = next((v for k, v in headers.items() if k.lower() == "content-type"), "")
    if body and "json" in content_type.lower():
        try:
            obj = json.loads(body)
            points.extend({"location": "json", "name": p} for p in _json_paths(obj))
        except Exception:
            pass
    elif body and ("x-www-form-urlencoded" in content_type.lower() or "=" in body):
        for key, _value in parse_qsl(body, keep_blank_values=True):
            points.append({"location": "form", "name": key})
    path_parts = [p for p in parsed.path.split("/") if p]
    for idx, part in enumerate(path_parts):
        if any(ch.isdigit() for ch in part):
            points.append({"location": "path", "name": str(idx), "value": part})
    return points


def mutate_request(request: dict[str, Any], *, location: str, name: str, value: str) -> dict[str, Any]:
    """Return a mutated copy of a canonical request."""
    req = {
        "url": str(request.get("url") or ""),
        "method": str(request.get("method") or "GET").upper(),
        "headers": dict(request.get("headers") or {}),
        "body": str(request.get("body") or ""),
        "source": request.get("source") or "",
        "metadata": dict(request.get("metadata") or {}),
    }
    loc = str(location or "").lower()
    if loc == "query":
        req["url"] = _mutate_query(req["url"], name, value)
    elif loc == "header":
        req["headers"][name] = value
    elif loc == "cookie":
        req["headers"]["Cookie"] = _mutate_cookie(req["headers"].get("Cookie") or req["headers"].get("cookie") or "", name, value)
    elif loc == "json":
        req["body"] = _mutate_json(req["body"], name, value)
        req["headers"].setdefault("Content-Type", "application/json")
    elif loc == "form":
        req["body"] = _mutate_form(req["body"], name, value)
        req["headers"].setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif loc == "path":
        req["url"] = _mutate_path(req["url"], name, value)
    else:
        return {"ok": False, "error": f"unsupported mutation location: {location}", "request": req}
    return {"ok": True, "request": req, "mutation": {"location": loc, "name": name, "value": value}}


_VOLATILE_JSON_KEYS = frozenset({
    "timestamp", "ts", "time", "created_at", "updated_at", "server_time",
    "nonce", "trace_id", "traceid", "request_id", "requestid", "span_id",
    "correlation_id", "_t", "csrf", "csrf_token", "xsrf_token",
})


def _strip_volatile_json(value: Any, *, depth: int = 0) -> Any:
    if depth > 12:
        return value
    if isinstance(value, dict):
        return {
            str(k): _strip_volatile_json(v, depth=depth + 1)
            for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
            if str(k).lower() not in _VOLATILE_JSON_KEYS
        }
    if isinstance(value, list):
        return [_strip_volatile_json(item, depth=depth + 1) for item in value[:200]]
    return value


def _merge_vault_session(headers: dict[str, str], vault_entry: dict[str, Any] | None) -> dict[str, str]:
    if not isinstance(vault_entry, dict):
        return headers
    merged = dict(vault_entry.get("headers") or {})
    merged.update(headers)
    cookies = vault_entry.get("cookies")
    if isinstance(cookies, dict) and cookies:
        cookie_str = "; ".join(f"{k}={v}" for k, v in cookies.items() if k)
        existing_cookie = merged.get("Cookie") or merged.get("cookie") or ""
        if cookie_str:
            merged["Cookie"] = f"{existing_cookie}; {cookie_str}".strip("; ") if existing_cookie else cookie_str
            merged.pop("cookie", None)
    return merged


async def replay_request(
    request: dict[str, Any],
    *,
    scope: str | list[str] | None = None,
    timeout: float = 20.0,
    follow_redirects: bool = True,
    vault_entry: dict[str, Any] | None = None,
    case_dir: Any = None,
    case_data: dict[str, Any] | None = None,
    apply_codec: bool = True,
    codec_name: str = "",
) -> dict[str, Any]:
    """Replay a canonical request with scope enforcement, optional vault credentials, and Case codec hooks."""
    working_req = {
        "url": str(request.get("url") or ""),
        "method": str(request.get("method") or "GET").upper(),
        "headers": _merge_vault_session(_parse_headers(request.get("headers")), vault_entry),
        "body": request.get("body") if request.get("body") is not None else "",
    }
    codec_meta: dict[str, Any] = {}
    if apply_codec and case_dir is not None and isinstance(case_data, dict) and case_data.get("codecs"):
        from pathlib import Path
        from argusai.core.workspace.target_map import run_case_codec_hook

        enc = run_case_codec_hook(
            Path(case_dir),
            case_data,
            fn_name="encode_request",
            payload=working_req,
            codec_name=codec_name,
        )
        if enc.get("applied") and isinstance(enc.get("data"), dict):
            working_req.update(enc["data"])
            codec_meta["request_codec"] = enc.get("codec") or "default"
        elif not enc.get("ok"):
            codec_meta["request_codec_error"] = enc.get("error")

    url = str(working_req.get("url") or "")
    if not in_scope(url, normalize_scope(scope)):
        return {"ok": False, "error": f"target out of authorized scope: {url}", "url": url}

    method = str(working_req.get("method") or "GET").upper()
    headers = _parse_headers(working_req.get("headers"))
    body_val = working_req.get("body")
    files_spec = request.get("files") if isinstance(request.get("files"), list) else None

    started = time.time()
    try:
        from argusai.core.infra.httpx_client import target_async_client

        async with target_async_client(
            timeout=max(1.0, min(float(timeout or 20.0), 120.0)),
            verify=False,
            follow_redirects=bool(follow_redirects),
        ) as client:
            if files_spec:
                httpx_files = []
                form_data: dict[str, str] = {}
                if isinstance(body_val, dict):
                    form_data = {str(k): str(v) for k, v in body_val.items()}
                for f_item in files_spec[:10]:
                    if not isinstance(f_item, dict):
                        continue
                    field_name = str(f_item.get("field") or "file")
                    filename = str(f_item.get("filename") or "upload.txt")
                    content_bytes = str(f_item.get("content") or "").encode("utf-8")
                    ctype = str(f_item.get("content_type") or "application/octet-stream")
                    httpx_files.append((field_name, (filename, content_bytes, ctype)))
                clean_headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
                resp = await client.request(method, url, headers=clean_headers, data=form_data or None, files=httpx_files)
            else:
                if isinstance(body_val, (dict, list)):
                    raw_bytes = json.dumps(body_val, ensure_ascii=False).encode("utf-8")
                    headers.setdefault("Content-Type", "application/json")
                elif body_val:
                    raw_bytes = str(body_val).encode("utf-8")
                else:
                    raw_bytes = None
                resp = await client.request(method, url, headers=headers, content=raw_bytes)
    except Exception as exc:
        return {"ok": False, "error": str(exc), "url": url}
    elapsed = time.time() - started
    resp_dict: dict[str, Any] = {
        "status_code": resp.status_code,
        "url": str(resp.url),
        "headers": dict(resp.headers),
        "body": resp.text[:20000],
        "body_len": len(resp.text),
        "elapsed_ms": round(elapsed * 1000, 2),
    }
    if apply_codec and case_dir is not None and isinstance(case_data, dict) and case_data.get("codecs"):
        from pathlib import Path
        from argusai.core.workspace.target_map import run_case_codec_hook

        dec = run_case_codec_hook(
            Path(case_dir),
            case_data,
            fn_name="decode_response",
            payload=resp_dict,
            codec_name=codec_name,
        )
        if dec.get("applied") and isinstance(dec.get("data"), dict):
            resp_dict.update(dec["data"])
            codec_meta["response_codec"] = dec.get("codec") or "default"
        elif not dec.get("ok"):
            codec_meta["response_codec_error"] = dec.get("error")

    out: dict[str, Any] = {
        "ok": True,
        "request": {
            "url": url,
            "method": method,
            "headers": headers,
            "body_len": len(str(body_val or "")),
        },
        "response": resp_dict,
    }
    if codec_meta:
        out["codec"] = codec_meta
    return out


def diff_responses(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    ra = a.get("response") if "response" in a else a
    rb = b.get("response") if "response" in b else b
    body_a = str(ra.get("body") or "")
    body_b = str(rb.get("body") or "")
    len_a = int(ra.get("body_len") or len(body_a))
    len_b = int(rb.get("body_len") or len(body_b))
    status_a = ra.get("status_code")
    status_b = rb.get("status_code")
    length_delta = len_b - len_a
    ratio = 0.0 if max(len_a, len_b) == 0 else abs(length_delta) / max(len_a, len_b)
    common_prefix = 0
    for ca, cb in zip(body_a, body_b):
        if ca != cb:
            break
        common_prefix += 1
    signals = []
    if status_a != status_b:
        signals.append("status_changed")
    json_diff: dict[str, Any] | None = None
    try:
        ja = json.loads(body_a) if body_a.lstrip().startswith(("{", "[")) else None
        jb = json.loads(body_b) if body_b.lstrip().startswith(("{", "[")) else None
    except Exception:
        ja, jb = None, None
    if ja is not None and jb is not None:
        ca_norm = _strip_volatile_json(ja)
        cb_norm = _strip_volatile_json(jb)
        same_denoised = ca_norm == cb_norm
        code_a = ja.get("code") if isinstance(ja, dict) else None
        code_b = jb.get("code") if isinstance(jb, dict) else None
        keys_a = set(ca_norm.keys()) if isinstance(ca_norm, dict) else set()
        keys_b = set(cb_norm.keys()) if isinstance(cb_norm, dict) else set()
        json_diff = {
            "same_after_denoise": same_denoised,
            "business_code_a": code_a,
            "business_code_b": code_b,
            "added_keys": sorted(keys_b - keys_a)[:20],
            "removed_keys": sorted(keys_a - keys_b)[:20],
        }
        if not same_denoised:
            signals.append("json_semantic_diff")
        if code_a != code_b:
            signals.append("business_code_changed")
    else:
        if ratio > 0.2:
            signals.append("length_delta_gt_20pct")
        if body_a and body_b and common_prefix < min(len(body_a), len(body_b), 200):
            signals.append("early_body_difference")
    out = {
        "ok": True,
        "status_a": status_a,
        "status_b": status_b,
        "len_a": len_a,
        "len_b": len_b,
        "length_delta": length_delta,
        "length_delta_ratio": round(ratio, 4),
        "common_prefix_chars": common_prefix,
        "signals": signals,
        "interesting": bool(signals),
    }
    if json_diff is not None:
        out["json_diff"] = json_diff
    return out


def request_to_curl(request: dict[str, Any]) -> dict[str, Any]:
    parts = ["curl", "-i", "-X", str(request.get("method") or "GET").upper()]
    for key, value in (request.get("headers") or {}).items():
        parts += ["-H", json.dumps(f"{key}: {value}")]
    body = str(request.get("body") or "")
    if body:
        parts += ["--data-binary", json.dumps(body)]
    parts.append(json.dumps(str(request.get("url") or "")))
    return {"ok": True, "curl": " ".join(parts)}


def _parse_headers(headers: dict[str, str] | str | None) -> dict[str, str]:
    if isinstance(headers, dict):
        return {str(k): str(v) for k, v in headers.items()}
    if isinstance(headers, str) and headers.strip():
        try:
            raw = json.loads(headers)
            if isinstance(raw, dict):
                return {str(k): str(v) for k, v in raw.items()}
        except Exception:
            pass
        out = {}
        for line in headers.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                out[k.strip()] = v.strip()
        return out
    return {}


def _parse_raw_http(raw: str, fallback_url: str = "") -> dict[str, Any]:
    lines = raw.replace("\r\n", "\n").split("\n")
    if not lines or " " not in lines[0]:
        return {"ok": False, "error": "raw HTTP request must start with a request line"}
    method, target, *_ = lines[0].split()
    headers: dict[str, str] = {}
    body_lines: list[str] = []
    in_body = False
    for line in lines[1:]:
        if in_body:
            body_lines.append(line)
            continue
        if line == "":
            in_body = True
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip()] = v.strip()
    host = headers.get("Host") or headers.get("host") or ""
    url = target
    if not url.startswith(("http://", "https://")):
        if fallback_url.startswith(("http://", "https://")):
            base = urlparse(fallback_url)
            scheme = base.scheme
            host = host or base.netloc
        else:
            scheme = "https"
        url = f"{scheme}://{host}{target}" if host else target
    req = WebRequest(url=url, method=method.upper(), headers=headers, body="\n".join(body_lines))
    return {"ok": True, "request": req.to_dict(), "injection_points": discover_injection_points(req.to_dict())}


def _mutate_query(url: str, name: str, value: str) -> str:
    p = urlparse(url)
    params = parse_qsl(p.query, keep_blank_values=True)
    found = False
    new_params = []
    for k, v in params:
        if k == name:
            new_params.append((k, value))
            found = True
        else:
            new_params.append((k, v))
    if not found:
        new_params.append((name, value))
    return urlunparse((p.scheme, p.netloc, p.path, p.params, urlencode(new_params), p.fragment))


def _mutate_cookie(cookie: str, name: str, value: str) -> str:
    parts = []
    found = False
    for item in cookie.split(";"):
        item = item.strip()
        if not item:
            continue
        if "=" in item and item.split("=", 1)[0].strip() == name:
            parts.append(f"{name}={value}")
            found = True
        else:
            parts.append(item)
    if not found:
        parts.append(f"{name}={value}")
    return "; ".join(parts)


def _mutate_form(body: str, name: str, value: str) -> str:
    params = parse_qsl(body, keep_blank_values=True)
    found = False
    out = []
    for k, v in params:
        if k == name:
            out.append((k, value))
            found = True
        else:
            out.append((k, v))
    if not found:
        out.append((name, value))
    return urlencode(out)


def _mutate_path(url: str, name: str, value: str) -> str:
    p = urlparse(url)
    parts = p.path.split("/")
    idx = int(name)
    non_empty_positions = [i for i, part in enumerate(parts) if part]
    if 0 <= idx < len(non_empty_positions):
        parts[non_empty_positions[idx]] = value
    return urlunparse((p.scheme, p.netloc, "/".join(parts), p.params, p.query, p.fragment))


def _json_paths(obj: Any, prefix: str = "") -> list[str]:
    paths: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            p = f"{prefix}.{key}" if prefix else str(key)
            paths.append(p)
            paths.extend(_json_paths(value, p))
    elif isinstance(obj, list):
        for idx, value in enumerate(obj[:20]):
            p = f"{prefix}[{idx}]"
            paths.append(p)
            paths.extend(_json_paths(value, p))
    return paths


def _mutate_json(body: str, path: str, value: str) -> str:
    obj = json.loads(body or "{}")
    if not path:
        return json.dumps(value)
    parts = path.replace("[", ".[").split(".")
    cur = obj
    for part in parts[:-1]:
        if not part:
            continue
        if part.startswith("[") and part.endswith("]"):
            cur = cur[int(part[1:-1])]
        else:
            cur = cur.setdefault(part, {})
    last = parts[-1]
    if last.startswith("[") and last.endswith("]"):
        cur[int(last[1:-1])] = value
    else:
        cur[last] = value
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
