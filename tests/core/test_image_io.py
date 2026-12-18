"""Raster image reads for assistant tools — host/project paths, not sandbox-only."""

from __future__ import annotations

from pathlib import Path

from argusai.core.assistant.image_io import (
    image_read_tool_result,
    is_raster_image_path,
    load_image_file,
    resolve_inspectable_image,
)
from argusai.core.tools.sandbox_code import read_text_file, sandbox_read_file

TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc``\x00\x00"
    b"\x00\x04\x00\x01\xa3\n\x15\xe3\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_is_raster_image_path_accepts_common_stills() -> None:
    assert is_raster_image_path("C:/shots/a.png")
    assert is_raster_image_path("photo.JPEG")
    assert is_raster_image_path(Path("x.webp"))
    assert not is_raster_image_path("icon.svg")
    assert not is_raster_image_path("notes.txt")


def test_resolve_inspectable_image_prefers_absolute_host_path(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    host = tmp_path / "host.png"
    host.write_bytes(TINY_PNG)
    (sandbox / "host.png").write_bytes(b"not-the-host")
    found = resolve_inspectable_image(str(host), search_roots=[sandbox])
    assert found == host.resolve()


def test_resolve_inspectable_image_tries_search_roots(tmp_path: Path) -> None:
    project = tmp_path / "proj"
    project.mkdir()
    target = project / "ui.png"
    target.write_bytes(TINY_PNG)
    found = resolve_inspectable_image("ui.png", search_roots=[tmp_path / "missing", project])
    assert found == target.resolve()


def test_load_image_file_and_attach_payload(tmp_path: Path) -> None:
    path = tmp_path / "a.png"
    path.write_bytes(TINY_PNG)
    loaded = load_image_file(path)
    assert loaded["ok"] is True
    assert loaded["mime"] == "image/png"
    payload = image_read_tool_result(path)
    assert payload["kind"] == "image"
    assert payload["attached_to_model"] is True
    assert payload["_assistant_attachments"][0]["data_base64"]


def test_read_text_file_attaches_host_image(tmp_path: Path) -> None:
    path = tmp_path / "desk.png"
    path.write_bytes(TINY_PNG)
    out = read_text_file(api=None, path=str(path))
    assert out["ok"] is True
    assert out["kind"] == "image"
    assert out["attached_to_model"] is True
    assert "sandbox" in out["hint"].lower()


def test_sandbox_read_file_attaches_sandbox_image(tmp_path: Path, monkeypatch) -> None:
    img = tmp_path / "shot.png"
    img.write_bytes(TINY_PNG)
    monkeypatch.setattr(
        "argusai.core.tools.sandbox_code._session_sandbox_root",
        lambda api, kwargs: tmp_path,
    )
    out = sandbox_read_file(api=None, path="shot.png")
    assert out["ok"] is True
    assert out["kind"] == "image"
    assert out["relative_path"] == "shot.png"
    assert out["_assistant_attachments"]


def test_prepare_model_image_attachment_downscales_and_reencodes_jpeg() -> None:
    import base64
    import io
    from PIL import Image

    from argusai.core.assistant.image_io import prepare_model_image_attachment

    big = Image.new("RGBA", (2400, 1200), (20, 100, 200, 255))
    buf = io.BytesIO()
    big.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    att, err = prepare_model_image_attachment(
        png_bytes,
        name="shot.png",
        mime="image/png",
        path="screenshots/shot.png",
        url="https://example.com/",
        tool_name="browser_screenshot",
    )
    assert err == ""
    assert att is not None
    assert att["mime"] == "image/jpeg"
    assert att["width"] == 1568
    assert att["height"] == 784
    assert att["tool"] == "browser_screenshot"
    assert att["path"] == "screenshots/shot.png"
    assert att["url"] == "https://example.com/"
    decoded = base64.b64decode(att["data_base64"])
    with Image.open(io.BytesIO(decoded)) as out_img:
        assert out_img.format == "JPEG"
        assert max(out_img.size) == 1568


def test_prepare_model_image_attachment_falls_back_without_pillow(monkeypatch) -> None:
    import builtins
    from argusai.core.assistant.image_io import prepare_model_image_attachment

    real_import = builtins.__import__

    def _no_pil(name, *args, **kwargs):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("no pillow")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_pil)
    att, err = prepare_model_image_attachment(TINY_PNG, name="tiny.png", mime="image/png")
    assert err == ""
    assert att is not None
    assert att["mime"] == "image/png"


def test_browser_screenshot_keeps_full_png_on_disk_and_attaches_downscaled_jpeg(tmp_path: Path, monkeypatch) -> None:
    import io
    from types import SimpleNamespace
    from PIL import Image

    from argusai.core.tools import browser_attach
    from argusai.core.browser import browser_pool

    big = Image.new("RGB", (2400, 1600), (10, 40, 80))
    buf = io.BytesIO()
    big.save(buf, format="PNG")
    png_bytes = buf.getvalue()

    class _FakeHub:
        async def acall_with_page(self, fn, fresh_context=False):  # noqa: ANN001
            return {
                "ok": True,
                "bytes": png_bytes,
                "mode": "viewport",
                "title": "Demo",
                "url": "https://example.com/app",
                "tab": {"title": "Demo", "url": "https://example.com/app"},
                "navigated": True,
                "navigation_error": "",
            }

    monkeypatch.setattr(browser_pool, "get_attached_hub", lambda: None)
    monkeypatch.setattr(browser_pool, "get_browser_hub", lambda **_kw: _FakeHub())
    monkeypatch.setattr(
        browser_attach,
        "_resolve_session_output_path",
        lambda api, kwargs, raw: (tmp_path / "screenshots" / "shot.png", "session_sandbox", str(tmp_path)),
    )
    api = SimpleNamespace(settings_mgr=SimpleNamespace(get=lambda: SimpleNamespace(data_root=str(tmp_path))))

    import asyncio
    res = asyncio.run(browser_attach.browser_screenshot(api, url="https://example.com/app"))
    assert res["ok"] is True
    assert res["attached_to_model"] is True
    # Disk retains full-resolution PNG.
    on_disk = tmp_path / "screenshots" / "shot.png"
    with Image.open(on_disk) as disk_img:
        assert disk_img.format == "PNG"
        assert disk_img.size == (2400, 1600)
    # Model attachment is downscaled JPEG.
    att = res["_assistant_attachments"][0]
    assert att["mime"] == "image/jpeg"
    assert att["width"] == 1568
    assert att["tool"] == "browser_screenshot"
    assert att["url"] == "https://example.com/app"
