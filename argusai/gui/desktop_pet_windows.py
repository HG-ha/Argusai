"""Per-pixel alpha animation for the Windows desktop companion.

WebView2 in WinForms cannot reliably composite a transparent top-level window.
Keep the existing host/bridge but paint its companion with UpdateLayeredWindow.
"""
from __future__ import annotations

from collections import OrderedDict
import ctypes as ct
import logging
import time
from ctypes import wintypes as wt

from PIL import Image, ImageChops

log = logging.getLogger("argusai.gui.pet")

_FRAME_CACHE_MAX_ENTRIES = 200
_FRAME_CACHE_MAX_BYTES = 24 * 1024 * 1024


def _disable_system_backdrop(form):
    """Keep DWM material out of the per-pixel transparent companion surface."""
    setter = ct.windll.dwmapi.DwmSetWindowAttribute
    setter.argtypes = [wt.HWND, wt.DWORD, ct.c_void_p, wt.DWORD]
    setter.restype = ct.c_long
    value = ct.c_int(1)  # DWMSBT_NONE; unsupported Windows versions ignore it.
    setter(form.Handle.ToInt64(), 38, ct.byref(value), ct.sizeof(value))


def _ensure_transparent_surface(form, user=None):
    """Restore the native flags pywebview/DWM may reapply after creation."""
    user = user or ct.windll.user32
    hwnd = form.Handle.ToInt64()
    get_style = user.GetWindowLongW
    get_style.argtypes = [wt.HWND, ct.c_int]
    get_style.restype = wt.LONG
    set_style = user.SetWindowLongW
    set_style.argtypes = [wt.HWND, ct.c_int, wt.LONG]
    set_style.restype = wt.LONG
    style = get_style(hwnd, -20)
    layered = style | 0x80000  # WS_EX_LAYERED
    if layered != style:
        set_style(hwnd, -20, layered)
        set_position = user.SetWindowPos
        set_position.argtypes = [wt.HWND, wt.HWND, ct.c_int, ct.c_int,
                                 ct.c_int, ct.c_int, wt.UINT]
        set_position.restype = wt.BOOL
        # Make the changed extended style effective without moving, sizing,
        # activating or changing the companion's top-most order.
        set_position(hwnd, None, 0, 0, 0, 0, 0x27)
    webview = getattr(form, 'webview', None)
    if webview is not None:
        webview.Visible = False
    form.ShowInTaskbar = False
    _disable_system_backdrop(form)
    return hwnd


def _install_transparent_theme(form, repair=None):
    # pywebview reapplies Mica on every OS theme change, even for transparent
    # windows. Override only this form's theme callback, not the backend class.
    original = form.update_title_bar_theme

    def update_theme():
        original()
        (repair or _disable_system_backdrop)(form)

    form.update_title_bar_theme = update_theme
    (repair or _disable_system_backdrop)(form)
    return original


class WindowsPetAnimation:
    def __init__(self, controller):
        from System.Windows.Forms import Timer, MouseButtons, ToolTip
        self.controller = controller
        self.form = controller.window.native
        self.form.webview.Visible = False
        self.form.ShowInTaskbar = False
        self.closed = False
        self.state = ''
        self.clip_key = ''
        self.image = None
        self.frame = 0
        self.next_frame = 0
        self.next_status = 0
        self.drag = None
        self.drag_pointer = None
        self.drag_intro = False
        self.snap_timer = None
        self.work_area = None
        self.clip_started = 0
        self._last_frame_key = None
        self._frame_cache: OrderedDict[tuple, bytes] = OrderedDict()
        self._frame_cache_bytes = 0
        self._last_error_log = 0.0
        self._last_tooltip_text = ''
        self._tooltip = None
        try:
            self._tooltip = ToolTip()
            self._tooltip.InitialDelay = 400
            self._tooltip.ReshowDelay = 200
            self._tooltip.AutoPopDelay = 5000
            self._tooltip.ShowAlways = True
        except Exception:
            self._tooltip = None
        self.user = ct.windll.user32
        self.gdi = ct.windll.gdi32
        self.hwnd = self.form.Handle.ToInt64()
        self._original_theme = _install_transparent_theme(
            self.form, lambda _form: self._repair_surface()
        )
        from .desktop_pet import WINDOW_SIZE
        self.width, self.height = WINDOW_SIZE
        self.label = '点击小龙，开始聊天'

        class BitmapInfo(ct.Structure):
            _fields_ = [('size', wt.DWORD), ('width', wt.LONG), ('height', wt.LONG),
                       ('planes', wt.WORD), ('bits', wt.WORD), ('compression', wt.DWORD),
                       ('image_size', wt.DWORD), ('xppm', wt.LONG), ('yppm', wt.LONG),
                       ('used', wt.DWORD), ('important', wt.DWORD)]
        class Blend(ct.Structure):
            _fields_ = [('operation', ct.c_ubyte), ('flags', ct.c_ubyte),
                       ('alpha', ct.c_ubyte), ('format', ct.c_ubyte)]
        self.blend = Blend(0, 0, 255, 1)
        self.bitmap_info = BitmapInfo
        self.user.GetDC.argtypes = [wt.HWND]
        self.user.GetDC.restype = wt.HDC
        self.user.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
        self.gdi.CreateCompatibleDC.argtypes = [wt.HDC]
        self.gdi.CreateCompatibleDC.restype = wt.HDC
        self.gdi.CreateDIBSection.argtypes = [wt.HDC, ct.c_void_p, wt.UINT, ct.c_void_p, wt.HANDLE, wt.DWORD]
        self.gdi.CreateDIBSection.restype = wt.HBITMAP
        self.gdi.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
        self.gdi.SelectObject.restype = wt.HGDIOBJ
        self.gdi.DeleteObject.argtypes = [wt.HGDIOBJ]
        self.gdi.DeleteDC.argtypes = [wt.HDC]
        self.user.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ct.c_void_p, ct.c_void_p,
                                                  wt.HDC, ct.c_void_p, wt.DWORD, ct.c_void_p, wt.DWORD]
        self.user.IsWindowVisible.argtypes = [wt.HWND]
        self.user.IsWindowVisible.restype = wt.BOOL
        get_style = self.user.GetWindowLongW
        get_style.argtypes = [wt.HWND, ct.c_int]
        set_style = self.user.SetWindowLongW
        set_style.argtypes = [wt.HWND, ct.c_int, wt.LONG]
        set_style(self.hwnd, -20, get_style(self.hwnd, -20) | 0x80000)
        screen = self.user.GetDC(None)
        try:
            self.dc = self.gdi.CreateCompatibleDC(screen)
            self.pixels = ct.c_void_p()
            info = BitmapInfo(ct.sizeof(BitmapInfo), self.width, -self.height, 1, 32)
            self.bitmap = self.gdi.CreateDIBSection(screen, ct.byref(info), 0, ct.byref(self.pixels), None, 0)
            if not self.bitmap:
                raise ct.WinError()
            self.original = self.gdi.SelectObject(self.dc, self.bitmap)
        finally:
            self.user.ReleaseDC(None, screen)

        def down(sender, event):
            if event.Button == MouseButtons.Left:
                controller.snap_generation += 1
                controller.dock_side = None
                point = self.form.PointToScreen(event.Location)
                self.drag = (point.X, point.Y, self.form.Left, self.form.Top, False)
                self.drag_pointer = (point.X, point.Y)
                self.form.Capture = True
            elif event.Button == MouseButtons.Right and self.drag is None:
                import threading
                from .desktop_pet import _PetBridge
                threading.Thread(target=_PetBridge(controller).menu, daemon=True).start()
        def move(sender, event):
            if self.drag is None:
                return
            x, y, left, top, moved = self.drag
            point = self.form.PointToScreen(event.Location)
            dx, dy = point.X - x, point.Y - y
            moved = moved or abs(dx) + abs(dy) > 3
            self.drag = (x, y, left, top, moved)
            if moved:
                from .desktop_pet import drag_direction
                pointer = (point.X, point.Y)
                last = self.drag_pointer or pointer
                direction = drag_direction(pointer[0] - last[0], pointer[1] - last[1], controller.drag_direction)
                self.drag_pointer = pointer
                if direction != controller.drag_direction:
                    controller.drag_direction = direction
                    self.next_status = 0
                if not controller.dragging:
                    controller.dragging = True
                    self.next_status = 0
                    if controller.chat_visible:
                        import threading
                        from .desktop_pet import _PetBridge
                        threading.Thread(target=_PetBridge(controller).chat_hide, daemon=True).start()
                from System.Windows.Forms import Screen
                from .desktop_pet import contain_body, body_bounds
                area = Screen.FromPoint(point).WorkingArea
                new_area = (area.X, area.Y, area.Width, area.Height)
                if new_area != self.work_area:
                    self.work_area = new_area
                    self.next_status = 0
                self.form.Left, self.form.Top = contain_body(left+dx, top+dy,
                    body_bounds('drag-'+direction, self.width), self.work_area)
        def up(sender, event):
            if self.drag is None or event.Button != MouseButtons.Left:
                return
            point = self.form.PointToScreen(event.Location)
            moved = self.drag[-1] or abs(point.X-self.drag[0]) + abs(point.Y-self.drag[1]) > 3
            self._finish_pointer(moved=moved, clicked=True)
        self._on_mouse_down = down
        self._on_mouse_move = move
        self._on_mouse_up = up
        self.form.MouseDown += self._on_mouse_down
        self.form.MouseMove += self._on_mouse_move
        self.form.MouseUp += self._on_mouse_up
        self.form.MouseCaptureChanged += self._on_capture_changed
        self.form.VisibleChanged += self._on_visibility_changed
        self.form.FormClosing += self._on_form_closing
        self._update_size()
        self.timer = Timer()
        self.timer.Interval = 33
        self.timer.Tick += self._tick
        self.timer.Start()
        self._tick(None, None)
        self._contain()

    def _is_disposed(self) -> bool:
        form = getattr(self, 'form', None)
        return form is None or bool(getattr(form, 'IsDisposed', False) or getattr(form, 'Disposing', False))

    def _on_form_closing(self, *_):
        self.close()

    def _on_capture_changed(self, *_):
        if self.drag is not None and not self.form.Capture:
            self._finish_pointer(moved=self.drag[-1], clicked=False)

    def _finish_pointer(self, *, moved, clicked):
        self.drag = None
        self.drag_pointer = None
        if self.form.Capture:
            self.form.Capture = False
        self.controller.dragging = False
        self.next_status = 0
        if moved:
            from .desktop_pet import _PetBridge

            self.controller.release_until = time.monotonic() + .45
            _PetBridge(self.controller).save_position()
            if clicked:
                self.controller.snap_to_edge()
        elif clicked:
            self._open()

    def _repair_surface(self):
        if self.closed or self._is_disposed():
            return
        self.hwnd = _ensure_transparent_surface(self.form, self.user)

    def _on_visibility_changed(self, *_):
        if not self.closed and not self._is_disposed() and self.form.Visible:
            self._repair_surface()

    def _update_size(self) -> bool:
        if self.closed or self._is_disposed():
            return False
        from System.Windows.Forms import Screen
        from .desktop_pet import pet_dimensions
        rect = Screen.FromHandle(self.form.Handle).WorkingArea
        new_area = (rect.X, rect.Y, rect.Width, rect.Height)
        area_changed = new_area != self.work_area
        self.work_area = new_area
        scale = self.form._scale or 1
        logical = pet_dimensions((0, 0, rect.Width/scale, rect.Height/scale),
                                 user_scale=getattr(self.controller.api.settings_mgr.get(), 'gui_pet_scale', 1))
        width, height = (round(v*scale) for v in logical)
        self.controller.pet_width, self.controller.pet_height = logical
        if (width, height) == (self.width, self.height):
            return area_changed
        screen = self.user.GetDC(None)
        try:
            pixels = ct.c_void_p()
            info = self.bitmap_info(ct.sizeof(self.bitmap_info), width, -height, 1, 32)
            bitmap = self.gdi.CreateDIBSection(screen, ct.byref(info), 0, ct.byref(pixels), None, 0)
            if not bitmap:
                raise ct.WinError()
            self.gdi.SelectObject(self.dc, bitmap)
            self.gdi.DeleteObject(self.bitmap)
            self.bitmap, self.pixels = bitmap, pixels
            self.width, self.height = width, height
            self._frame_cache.clear()
            self._frame_cache_bytes = 0
            self._last_frame_key = None
        finally:
            self.user.ReleaseDC(None, screen)
        return True

    def _contain(self):
        if self.closed or self._is_disposed():
            return
        from System.Windows.Forms import Screen
        from .desktop_pet import contain_body, body_bounds, body_dock
        if self.work_area is None:
            area = Screen.FromHandle(self.form.Handle).WorkingArea
            self.work_area = (area.X, area.Y, area.Width, area.Height)
        bounds = body_bounds(self.state or 'idle', self.width, self.controller.dock_side == 'right' and not self.controller.dragging)
        x, y = contain_body(self.form.Left, self.form.Top, bounds, self.work_area)
        if self.controller.dock_side and not self.controller.dragging:
            _, x, y = body_dock(x, y, bounds, self.work_area, side=self.controller.dock_side)
        self.form.Left, self.form.Top = x, y

    def position_chat(self):
        from .tray import run_on_winforms_ui
        def place():
            chat = getattr(self.controller.chat_window, 'native', None)
            if chat is None or self.closed or self._is_disposed() or getattr(chat, 'IsDisposed', False):
                return
            from System.Windows.Forms import Screen
            from .desktop_pet import contain_position, body_bounds
            area = Screen.FromHandle(self.form.Handle).WorkingArea
            scale = self.form._scale or 1
            gap_side = round(8 * scale)
            gap_bar = round(6 * scale)
            left, top, right, bottom = body_bounds(self.state or 'idle', self.width, self.controller.dock_side == 'right' and not self.controller.dragging)
            x = self.form.Left+left-chat.Width-gap_side
            if x < area.Left:
                x = self.form.Left+right+gap_side
            y = self.form.Top+bottom-chat.Height
            if self.controller.chat_mode == 'toolbar':
                x = round(self.form.Left+(left+right-chat.Width)/2)
                y = self.form.Top+bottom+gap_bar
                if y+chat.Height > area.Bottom:
                    y = self.form.Top+top-chat.Height-gap_bar
            chat.Left, chat.Top = contain_position(x, y, chat.Width, chat.Height,
                                                   (area.X, area.Y, area.Width, area.Height))
        run_on_winforms_ui(place)

    def reset_position(self):
        from .tray import run_on_winforms_ui
        def reset():
            if self.closed or self._is_disposed():
                return
            from System.Windows.Forms import Screen
            area = Screen.PrimaryScreen.WorkingArea
            self.work_area = (area.X, area.Y, area.Width, area.Height)
            self.controller.dock_side = None
            self.drag = None
            self.form.Capture = False
            margin = round(24 * (self.form._scale or 1))
            self.form.Left = max(area.X, area.Right - self.width - margin)
            self.form.Top = max(area.Y, area.Bottom - self.height - margin)
            self.next_status = 0
            from .desktop_pet import _PetBridge
            _PetBridge(self.controller).save_position()
        run_on_winforms_ui(reset)

    def snap_to_edge(self):
        from .tray import run_on_winforms_ui
        def start():
            if self.closed or self._is_disposed():
                return
            from System.Windows.Forms import Timer
            from .desktop_pet import body_dock, body_bounds, _PetBridge
            self._contain()
            x, y = self.form.Left, self.form.Top
            # The attraction distance is a logical UI distance, independent of
            # the pet's user-selected size and the monitor's physical DPI.
            dock = body_dock(x, y, body_bounds(self.state or 'idle', self.width, self.controller.dock_side == 'right' and not self.controller.dragging),
                             self.work_area, threshold=120*(self.form._scale or 1))
            if dock is None:
                return
            side = dock[0]
            # Target uses post-snap mirroring so right-edge snap never jumps on completion.
            _, tx, ty = body_dock(
                x, y,
                body_bounds(self.state or 'idle', self.width, mirrored=(side == 'right')),
                self.work_area,
                side=side,
            )
            if self.snap_timer is not None:
                self.snap_timer.Stop()
                self.snap_timer.Dispose()
            generation = self.controller.snap_generation
            started = time.monotonic()
            timer = Timer()
            self.snap_timer = timer
            timer.Interval = 16
            def tick(*_):
                if self.closed or self._is_disposed() or generation != self.controller.snap_generation:
                    timer.Stop();timer.Dispose()
                    if self.snap_timer is timer:self.snap_timer = None
                    return
                progress = min(1, (time.monotonic()-started)/.22)
                eased = 1-(1-progress)**3
                self.form.Left = round(x+(tx-x)*eased)
                self.form.Top = round(y+(ty-y)*eased)
                if progress >= 1:
                    timer.Stop();timer.Dispose()
                    if self.snap_timer is timer:self.snap_timer = None
                    self.controller.dock_side = side
                    self._contain()
                    self.next_frame = 0
                    _PetBridge(self.controller).save_position()
            timer.Tick += tick
            timer.Start()
        run_on_winforms_ui(start)

    def _open(self):
        # Bridge evaluation marshals back to WinForms; keep it off its UI thread.
        import threading
        from .desktop_pet import _PetBridge
        threading.Thread(target=_PetBridge(self.controller).interact, daemon=True).start()

    def _open_main(self):
        import threading
        from .desktop_pet import _PetBridge
        threading.Thread(target=_PetBridge(self.controller).open_assistant, daemon=True).start()

    def _hide(self):
        import threading
        threading.Thread(target=lambda: self.controller.api.set_desktop_pet_enabled(False), daemon=True).start()

    def _open_asset(self, asset_dir, state: str):
        self.drag_intro = state == 'drag'
        primary = asset_dir / ('drag-start.webp' if self.drag_intro else f'{state}.webp')
        candidates = (primary, asset_dir / 'idle.webp', asset_dir / 'poster.png')
        last_exc = None
        for path in candidates:
            if not path.is_file():
                continue
            try:
                img = Image.open(path)
                return img, path.stem
            except Exception as exc:
                last_exc = exc
        if last_exc is not None:
            raise last_exc
        raise FileNotFoundError(f'Missing pet asset for state {state}')

    def _encode_frame(self, mirrored: bool) -> bytes:
        # Premultiply RGB by alpha BEFORE LANCZOS resize so dirty alpha=0 RGB pixels never bleed.
        premul = self.image.convert('RGBa').resize((self.width, self.width), Image.Resampling.LANCZOS)
        if mirrored:
            premul = premul.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        # LANCZOS ringing can leave RGB slightly > A; clamp so UpdateLayeredWindow AC_SRC_ALPHA stays clean.
        r, g, b, a = premul.split()
        clamped = Image.merge('RGBa', (ImageChops.darker(r, a), ImageChops.darker(g, a), ImageChops.darker(b, a), a))
        return clamped.tobytes('raw', 'BGRa')

    def _tick(self, *_):
        if self.closed or self._is_disposed():
            return
        if not self.form.Visible and not self.user.IsWindowVisible(self.hwnd):
            return
        now = time.monotonic()
        try:
            need_contain = False
            if now >= self.next_status:
                # Reassert per-pixel alpha surface after theme, DPI, monitor and show/hide changes.
                self._repair_surface()
                if self._update_size():
                    need_contain = True
                from .desktop_pet import _PetBridge, ASSET_DIR
                status = _PetBridge(self.controller).status()
                state = status.get('animation', status['state'])
                labels = {'idle': '点击小龙，开始聊天', 'sleep': '休息中 · 点击聊天',
                          'thinking': '正在思考', 'working': '正在执行', 'wave': '你好 · 点击聊天',
                          'complete': '任务完成', 'alert': '需要查看'}
                self.label = ('松手放下我' if state.startswith('drag-') else '放好啦' if state == 'release' else status.get('task') or labels.get(state, 'ArgusAI'))[:23]
                if self._tooltip is not None and not self.controller.dragging and self.label != self._last_tooltip_text:
                    self._last_tooltip_text = self.label
                    self._tooltip.SetToolTip(self.form, self.label)
                self.next_status = now + .75
                if state != self.state:
                    # Open the replacement BEFORE closing the old image so self.image is never left closed.
                    new_image, new_clip_key = self._open_asset(ASSET_DIR, state)
                    old_image, self.image = self.image, new_image
                    if old_image is not None:
                        old_image.close()
                    self.state, self.frame, self.next_frame = state, 0, now
                    self.clip_started = now
                    self.clip_key = new_clip_key
                    self._last_frame_key = None
                    need_contain = True
            if need_contain and not self.controller.dragging:
                self._contain()
            if self.image is None or now + .002 < self.next_frame:
                return
            from .desktop_pet import _bounds_manifest, animation_frame, frame_timeline
            durations = _bounds_manifest()['_durations'].get(self.clip_key) or [1000]
            timeline = frame_timeline(tuple(durations))
            elapsed = now - self.clip_started
            if self.state == 'release' and elapsed * 1000 >= timeline[-1]:
                self.controller.release_until = 0.0
                self.next_status = 0
            self.frame = animation_frame(elapsed, durations)
            mirrored = bool(self.controller.dock_side == 'right' and not self.controller.dragging)
            frame_key = (self.clip_key, self.frame, self.width, self.height, mirrored)
            if frame_key != self._last_frame_key:
                raw = self._frame_cache.get(frame_key)
                if raw is None:
                    if getattr(self.image, 'n_frames', 1) > 1 or self.frame > 0:
                        self.image.seek(self.frame)
                    raw = self._encode_frame(mirrored)
                    self._frame_cache[frame_key] = raw
                    self._frame_cache_bytes += len(raw)
                    while (len(self._frame_cache) > _FRAME_CACHE_MAX_ENTRIES
                           or self._frame_cache_bytes > _FRAME_CACHE_MAX_BYTES) and self._frame_cache:
                        _, evicted = self._frame_cache.popitem(last=False)
                        self._frame_cache_bytes -= len(evicted)
                else:
                    self._frame_cache.move_to_end(frame_key)
                max_bytes = self.width * self.height * 4
                ct.memmove(self.pixels, raw, min(len(raw), max_bytes))
                size, source = wt.SIZE(self.width, self.height), wt.POINT(0, 0)
                if not self.user.UpdateLayeredWindow(self.hwnd, None, None, ct.byref(size), self.dc,
                                                      ct.byref(source), 0, ct.byref(self.blend), 2):
                    raise ct.WinError()
                self._last_frame_key = frame_key
            pos_ms = max(0.0, elapsed) * 1000 % timeline[-1]
            remaining_ms = timeline[self.frame] - pos_ms
            self.next_frame = now + max(0.016, min(0.25, remaining_ms / 1000))
        except Exception:
            if now - self._last_error_log > 5.0:
                self._last_error_log = now
                log.warning("desktop pet frame tick failed", exc_info=True)
            self.next_frame = now + 0.5
            self.next_status = now + 1.0
            try:
                from .desktop_pet import ASSET_DIR
                new_image, new_clip_key = self._open_asset(ASSET_DIR, 'idle')
                old_image, self.image = self.image, new_image
                if old_image is not None:
                    old_image.close()
                self.state, self.clip_key, self.frame = 'idle', new_clip_key, 0
                self.clip_started = now
                self._last_frame_key = None
            except Exception:
                pass

    def close(self):
        if self.closed:
            return
        self.closed = True
        for attr, event_name in (
            ('_on_mouse_down', 'MouseDown'),
            ('_on_mouse_move', 'MouseMove'),
            ('_on_mouse_up', 'MouseUp'),
            ('_on_capture_changed', 'MouseCaptureChanged'),
            ('_on_visibility_changed', 'VisibleChanged'),
            ('_on_form_closing', 'FormClosing'),
        ):
            handler = getattr(self, attr, None)
            if handler is not None:
                try:
                    event = getattr(self.form, event_name)
                    event -= handler
                except Exception:
                    pass
        try:
            self.form.update_title_bar_theme = self._original_theme
        except Exception:
            pass
        if getattr(self, 'timer', None) is not None:
            try:
                self.timer.Stop()
                self.timer.Dispose()
            except Exception:
                pass
        if getattr(self, 'snap_timer', None) is not None:
            try:
                self.snap_timer.Stop()
                self.snap_timer.Dispose()
            except Exception:
                pass
            self.snap_timer = None
        if getattr(self, '_tooltip', None) is not None:
            try:
                self._tooltip.Dispose()
            except Exception:
                pass
            self._tooltip = None
        if getattr(self, 'image', None) is not None:
            try:
                self.image.close()
            except Exception:
                pass
            self.image = None
        if hasattr(self, '_frame_cache'):
            self._frame_cache.clear()
            self._frame_cache_bytes = 0
        self._last_frame_key = None
        if getattr(self, 'dc', None):
            try:
                self.gdi.SelectObject(self.dc, self.original)
                self.gdi.DeleteObject(self.bitmap)
                self.gdi.DeleteDC(self.dc)
            except Exception:
                pass
            self.dc = None
