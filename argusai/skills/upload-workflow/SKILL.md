---
name: upload-workflow
description: Use for file upload testing, MIME/extension bypass planning, SVG/HTML stored XSS checks, archive traversal, storage ACL validation, and SSRF-via-upload verification.
trigger-keywords:
  - "\\b(file upload|mime bypass|extension bypass|svg xss|polyglot|zip slip|presigned url)\\b"
  - "文件上传|上传漏洞|任意文件上传|解析漏洞|上传绕过"
trigger-tools:
  - upload_surface_discover
  - upload_payload_matrix
  - upload_verify_access
---

## File Upload Workflow

Always use **harmless marker files** — never upload webshells, reverse shells, or destructive payloads.

### 1. Discover & map surface
1. Create or reuse a case (`case_create`) and inspect `target_map_get`.
2. Discover upload forms/endpoints with `upload_surface_discover` (and inspect JS/proxy traffic for presigned S3/OSS URLs, chunked uploads, or URL-fetch import endpoints).
3. Capture one legitimate upload request with `web_request_parse` and save it via `artifact_add`.

### 2. Safe test matrix
1. Generate safe markers with `upload_payload_matrix`.
2. Upload one marker at a time through the authorized UI/API and test:
   - **Extension / MIME / Content-Type mismatches** (`.html`, `.svg`, `.xhtml`, double extensions, case variants)
   - **Active browser rendering**: stored SVG/HTML served inline without `Content-Disposition: attachment` or restrictive CSP
   - **Path traversal & overwrite**: filename containing `../` or colliding with a benign test name (never overwrite real app files)
   - **Archive handling**: safe zip-slip/symlink test marker (non-destructive path outside target dir)
   - **Storage ACL & signed URLs**: verify whether `user_b` / `anonymous` can read `user_a`'s uploaded object via direct URL or predictable key
   - **Remote URL import**: if the app fetches an avatar/file from a user-supplied URL, test via `oob-workflow` for SSRF

### 3. Verify access & execution boundary
- Check every returned URL/key with `upload_verify_access`.
- Record final storage origin (same-origin vs isolated CDN domain — cross-origin CDN significantly reduces cookie-stealing XSS impact!), `Content-Type`, `Content-Disposition`, `X-Content-Type-Options: nosniff`, and CSP headers.
- Do not claim RCE simply because an extension was accepted — prove actual execution or readback impact with a harmless marker.

### 4. Evidence & closure
- Save form action, filename, MIME, marker, returned URL, access headers, and positive/negative readback via `artifact_add` + `evidence_add`, then update `target_map_upsert`.
