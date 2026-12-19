"""Optional desktop companion. Reads run projections; never controls approvals."""
from __future__ import annotations

import json
import sys
import threading
import time
import math
import os
from functools import lru_cache
from bisect import bisect_right
from itertools import accumulate
from pathlib import Path
from typing import Any

ASSET_DIR = Path(__file__).with_name('pet_assets')
WINDOW_SIZE = (240, 260)
PET_SCALE = 0.7
STATES = frozenset({'idle', 'thinking', 'working', 'wave', 'complete', 'sleep', 'alert'})


def pet_dimensions(area, scale=1.0, *, user_scale: float | None = None):
    """Logical points, not backing pixels: keep smaller laptop screens compact.

    Legacy positional ``scale`` stays ignored for existing callers/tests; pass
    ``user_scale`` to apply the user's 50%–150% preference on top of PET_SCALE.
    """
    factor = min(1.0, max(2/3, min(area[2]/1920, area[3]/1080)))
    factor *= PET_SCALE
    if user_scale is not None:
        from argusai.core.settings import normalise_pet_scale
        factor *= normalise_pet_scale(user_scale)
    factor = min(factor, area[2]*.4/WINDOW_SIZE[0], area[3]*.4/WINDOW_SIZE[1])
    return round(WINDOW_SIZE[0]*factor), round(WINDOW_SIZE[1]*factor)


def prepare_pet_display_backend():
    # Wayland forbids global toplevel placement. Prefer XWayland when present;
    # respect an explicitly selected backend instead of silently overriding it.
    if sys.platform.startswith('linux') and os.environ.get('WAYLAND_DISPLAY') and os.environ.get('DISPLAY'):
        os.environ.setdefault('GDK_BACKEND', 'x11')
        os.environ.setdefault('QT_QPA_PLATFORM', 'xcb')


def configure_pet_window(window, position=None, *, rounded=False):
    window.evaluate_js = window.run_js
    if sys.platform == 'darwin':
        def prepare_floating_window():
            import AppKit

            native = window.native
            native.setLevel_(AppKit.NSFloatingWindowLevel)
            native.setExcludedFromWindowsMenu_(True)
            native.setCollectionBehavior_(native.collectionBehavior() | AppKit.NSWindowCollectionBehaviorIgnoresCycle)
            screens = AppKit.NSScreen.screens() if position is not None else ()
            if len(screens):
                # Cocoa interprets create_window(x, y) relative to its active screen.
                # Persisted pet coordinates are relative to the primary screen's top edge.
                frame = screens[0].frame()
                x, y = position
                native.setFrameTopLeftPoint_(AppKit.NSPoint(x, frame.origin.y + frame.size.height - y))
        window.events.before_show += prepare_floating_window
    if sys.platform == 'win32':
        # Apply before first Show(), so auxiliary windows never get a taskbar tab.
        def prepare_tool_window():
            native = window.native
            native.ShowInTaskbar = False
            if rounded:
                _apply_win11_rounded_corners(native)
        window.events.before_show += prepare_tool_window
    if sys.platform.startswith('linux') and getattr(window.gui, '__name__', '').endswith('gtk'):
        # The pinned GTK backend adds monitor-0's origin to move(). Our shared
        # monitor geometry is already global, including negative coordinates.
        original_move = window.move
        def move_global(x, y):
            instance = window.gui.BrowserView.instances.get(window.uid)
            origin = instance.screen if instance is not None else None
            original_move(x-(origin.x if origin else 0), y-(origin.y if origin else 0))
        window.move = move_global
        if hasattr(window, 'resize'):
            original_resize = window.resize
            def resize_fixed(width, height, *args, **kwargs):
                from gi.repository import GLib
                # GTK gives non-resizable windows a fixed initial size request.
                # Update that request before programmatic companion/menu resize.
                GLib.idle_add(lambda: window.native.set_size_request(width, height))
                original_resize(width, height, *args, **kwargs)
            window.resize = resize_fixed


def _apply_win11_rounded_corners(native) -> None:
    """Use native Windows 11 corner rounding so frameless bubbles don't show square wedges."""
    try:
        import ctypes as ct
        from ctypes import wintypes as wt

        handle = getattr(native, 'Handle', None)
        if handle is None:
            return
        setter = ct.windll.dwmapi.DwmSetWindowAttribute
        setter.argtypes = [wt.HWND, wt.DWORD, ct.c_void_p, wt.DWORD]
        setter.restype = ct.c_long
        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        value = ct.c_int(2)
        setter(wt.HWND(int(handle.ToInt64())), 33, ct.byref(value), ct.sizeof(value))
    except Exception:
        pass


def _win32_system_theme() -> str:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r'Software\Microsoft\Windows\CurrentVersion\Themes\Personalize',
        ) as key:
            value, _ = winreg.QueryValueEx(key, 'AppsUseLightTheme')
            return 'light' if int(value) else 'dark'
    except Exception:
        return 'dark'


def _effective_theme(controller: DesktopPet) -> str:
    cached = getattr(controller, '_last_theme', None)
    main_win = getattr(controller.api, '_window', None)
    if main_win is not None and not controller._closing and callable(getattr(main_win, 'evaluate_js', None)):
        # Avoid deadlocking if ever called from the WinForms UI thread.
        can_eval = True
        if sys.platform == 'win32':
            native = getattr(main_win, 'native', None)
            if native is not None and not getattr(native, 'InvokeRequired', True):
                can_eval = False
        if can_eval:
            try:
                value = main_win.evaluate_js("document.documentElement.getAttribute('data-theme')")
                if value in {'light', 'dark'}:
                    controller._last_theme = value
                    return value
            except Exception:
                pass
    if cached in {'light', 'dark'}:
        return cached
    if sys.platform == 'win32':
        theme = _win32_system_theme()
        controller._last_theme = theme
        return theme
    return 'dark'


def _close_native_animation_sync(animation) -> None:
    """Close WindowsPetAnimation synchronously on the WinForms UI thread before window.destroy()."""
    form = getattr(animation, 'form', None)
    if form is None or getattr(form, 'IsDisposed', False):
        try:
            animation.close()
        except Exception:
            pass
        return
    try:
        from System.Windows.Forms import MethodInvoker  # type: ignore[import-untyped]

        if getattr(form, 'InvokeRequired', False):
            form.Invoke(MethodInvoker(animation.close))
        else:
            animation.close()
    except Exception:
        try:
            animation.close()
        except Exception:
            pass


def _show_companion_window(window, *, visible, focus=False):
    if sys.platform == 'win32':
        native = getattr(window, 'native', None)
        handle = getattr(native, 'Handle', None)
        if native is None or handle is None:
            if visible():
                window.show()
            return
        from .tray import run_on_winforms_ui

        def show_win32():
            if not visible() or getattr(native, 'IsDisposed', False):
                return
            import ctypes as ct
            from ctypes import wintypes as wt

            user32 = ct.windll.user32
            user32.GetWindowLongW.argtypes = [wt.HWND, ct.c_int]
            user32.GetWindowLongW.restype = wt.LONG
            user32.SetWindowLongW.argtypes = [wt.HWND, ct.c_int, wt.LONG]
            user32.SetWindowLongW.restype = wt.LONG
            user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.UINT]
            user32.SetWindowPos.restype = wt.BOOL
            user32.ShowWindow.argtypes = [wt.HWND, ct.c_int]
            user32.ShowWindow.restype = wt.BOOL
            user32.SetForegroundWindow.argtypes = [wt.HWND]
            user32.SetForegroundWindow.restype = wt.BOOL

            hwnd = wt.HWND(int(native.Handle.ToInt64()))
            no_activate = 0x08000000  # WS_EX_NOACTIVATE
            style = user32.GetWindowLongW(hwnd, -20)
            window.focus = bool(focus)
            if focus:
                if style & no_activate:
                    user32.SetWindowLongW(hwnd, -20, style & ~no_activate)
                    user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0037)
                native.Show()
                native.Activate()
                user32.SetForegroundWindow(hwnd)
                webview = getattr(getattr(native, 'browser', None), 'webview', None)
                if webview is not None:
                    try:
                        webview.Focus()
                    except Exception:
                        pass
            else:
                if not (style & no_activate):
                    user32.SetWindowLongW(hwnd, -20, style | no_activate)
                    user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0037)
                # SW_SHOWNOACTIVATE displays toolbar/menu/pet without stealing focus.
                user32.ShowWindow(hwnd, 4)
                user32.SetWindowPos(hwnd, wt.HWND(-1), 0, 0, 0, 0, 0x0013)

        run_on_winforms_ui(show_win32)
        return
    if sys.platform != 'darwin':
        if visible():
            window.show()
        return

    from PyObjCTools import AppHelper

    def show():
        if not visible():
            return
        native = window.native
        native.focus = focus
        if focus:
            from AppKit import NSApplication

            native.makeKeyAndOrderFront_(None)
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        else:
            if native.isKeyWindow():
                native.orderOut_(None)
            native.orderFrontRegardless()

    AppHelper.callAfter(show)


def _hide_companion_window(window) -> None:
    if sys.platform == 'win32':
        native = getattr(window, 'native', None)
        handle = getattr(native, 'Handle', None)
        if native is not None and handle is not None:
            from .tray import run_on_winforms_ui

            def hide_win32():
                if getattr(native, 'IsDisposed', False):
                    return
                import ctypes as ct
                from ctypes import wintypes as wt

                hwnd = wt.HWND(int(native.Handle.ToInt64()))
                show_window = ct.windll.user32.ShowWindow
                show_window.argtypes = [wt.HWND, ct.c_int]
                show_window.restype = wt.BOOL
                show_window(hwnd, 0)  # SW_HIDE even if WinForms cached Visible=False
                try:
                    native.Hide()
                except Exception:
                    pass

            run_on_winforms_ui(hide_win32)
            return
    window.hide()


def _notify_companion_visibility(window, script):
    if sys.platform == 'win32':
        browser = getattr(getattr(window, 'native', None), 'browser', None)
        execute = getattr(getattr(browser, 'webview', None), 'ExecuteScriptAsync', None)
        if callable(execute):
            from .tray import run_on_winforms_ui

            run_on_winforms_ui(lambda: execute(script))
            return
    if sys.platform != 'darwin':
        window.run_js(script)
        return

    from PyObjCTools import AppHelper

    def notify():
        host = window.gui.BrowserView.instances.get(window.uid)
        if host is not None and host.webview is not None:
            host.webview.evaluateJavaScript_completionHandler_(script, None)

    AppHelper.callAfter(notify)


@lru_cache(maxsize=1)
def _bounds_manifest():
    return json.loads((ASSET_DIR / 'bounds.json').read_text(encoding='utf-8'))


def body_bounds(state='idle', size=240, mirrored=False):
    values = _bounds_manifest().get(state, _bounds_manifest()['idle'])
    left, top, right, bottom = (math.floor(values[0]*size), math.floor(values[1]*size),
                               math.ceil(values[2]*size), math.ceil(values[3]*size))
    return (size-right, top, size-left, bottom) if mirrored else (left, top, right, bottom)


@lru_cache(maxsize=32)
def frame_timeline(durations):
    return tuple(accumulate(durations))


def animation_frame(elapsed, durations):
    timeline = frame_timeline(tuple(durations))
    return min(len(timeline)-1, bisect_right(timeline, max(0, elapsed)*1000 % timeline[-1]))


def contain_body(x, y, bounds, area, margin=6):
    left, top, right, bottom = bounds
    ax, ay, aw, ah = area
    return (round(max(ax+margin-left, min(ax+aw-margin-right, x))),
            round(max(ay+margin-top, min(ay+ah-margin-bottom, y))))


def body_dock(x, y, bounds, area, threshold=84, side=None):
    left, top, right, bottom = bounds
    ax, ay, aw, ah = area
    cx, cy = contain_body(x, y, bounds, area)
    edges = [('left', ax+6-left, cy), ('right', ax+aw-6-right, cy),
             ('top', cx, ay+6-top), ('bottom', cx, ay+ah-6-bottom)]
    candidate = next((e for e in edges if e[0] == side), None)
    if candidate is None:
        candidate = min(edges, key=lambda e: abs(e[1]-x)+abs(e[2]-y))
    return candidate if side or abs(candidate[1]-x)+abs(candidate[2]-y) <= threshold else None


def nearest_area(x, y, areas):
    return min(areas, key=lambda r: max(r[0]-x, 0, x-(r[0]+r[2]))**2 +
               max(r[1]-y, 0, y-(r[1]+r[3]))**2)


def pet_work_areas():
    """Use every monitor's work area in the backend's top-left coordinates."""
    try:
        if sys.platform == 'win32':
            import ctypes as ct
            from ctypes import wintypes as wt

            class RECT(ct.Structure):
                _fields_ = [('left', wt.LONG), ('top', wt.LONG), ('right', wt.LONG), ('bottom', wt.LONG)]

            class MONITORINFO(ct.Structure):
                _fields_ = [('cbSize', wt.DWORD), ('rcMonitor', RECT), ('rcWork', RECT), ('dwFlags', wt.DWORD)]

            user32 = ct.windll.user32
            shcore = getattr(ct.windll, 'shcore', None)
            try:
                user32.GetDpiForSystem.restype = wt.UINT
                sys_scale = user32.GetDpiForSystem() / 96 or 1.0
            except Exception:
                sys_scale = 1.0
            user32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ct.POINTER(MONITORINFO)]
            user32.GetMonitorInfoW.restype = wt.BOOL
            if shcore is not None:
                try:
                    shcore.GetDpiForMonitor.argtypes = [wt.HMONITOR, ct.c_int, ct.POINTER(wt.UINT), ct.POINTER(wt.UINT)]
                    shcore.GetDpiForMonitor.restype = ct.c_long
                except Exception:
                    shcore = None
            areas = []

            def _cb(hmon, _hdc, _lprect, _lparam):
                info = MONITORINFO()
                info.cbSize = ct.sizeof(MONITORINFO)
                if user32.GetMonitorInfoW(hmon, ct.byref(info)):
                    scale = sys_scale
                    if shcore is not None:
                        dpi_x = wt.UINT()
                        dpi_y = wt.UINT()
                        try:
                            if shcore.GetDpiForMonitor(hmon, 0, ct.byref(dpi_x), ct.byref(dpi_y)) == 0 and dpi_x.value:
                                scale = dpi_x.value / 96 or 1.0
                        except Exception:
                            pass
                    r = info.rcWork
                    areas.append((round(r.left / scale), round(r.top / scale),
                                  round((r.right - r.left) / scale), round((r.bottom - r.top) / scale)))
                return 1

            proc_type = ct.WINFUNCTYPE(ct.c_int, wt.HMONITOR, wt.HDC, ct.POINTER(RECT), wt.LPARAM)
            user32.EnumDisplayMonitors.argtypes = [wt.HDC, ct.POINTER(RECT), proc_type, wt.LPARAM]
            user32.EnumDisplayMonitors.restype = wt.BOOL
            user32.EnumDisplayMonitors(None, None, proc_type(_cb), 0)
            if areas:
                return areas
        if sys.platform == 'darwin':
            import AppKit
            screens = list(AppKit.NSScreen.screens())
            top = screens[0].frame().origin.y + screens[0].frame().size.height
            return [(round(s.visibleFrame().origin.x),
                     round(top-s.visibleFrame().origin.y-s.visibleFrame().size.height),
                     round(s.visibleFrame().size.width), round(s.visibleFrame().size.height)) for s in screens]
        if sys.platform.startswith('linux'):
            import webview
            if getattr(webview.guilib, '__name__', '').endswith('gtk'):
                from gi.repository import Gdk
                display = Gdk.Display.get_default()
                rectangles = [display.get_monitor(i).get_workarea() for i in range(display.get_n_monitors())]
                return [(r.x, r.y, r.width, r.height) for r in rectangles]
            from qtpy.QtWidgets import QApplication
            rectangles = [s.availableGeometry() for s in QApplication.screens()]
            return [(r.x(), r.y(), r.width(), r.height()) for r in rectangles]
    except Exception:
        pass
    return [pet_work_area()]


def drag_direction(dx, dy, previous='up'):
    """Keep the last meaningful movement direction while the pointer pauses."""
    if abs(dx) + abs(dy) < 3:
        return previous
    if abs(dx) >= abs(dy):
        return 'right' if dx > 0 else 'left'
    return 'down' if dy > 0 else 'up'


def contain_position(x, y, width, height, area):
    ax, ay, aw, ah = area
    return (max(ax, min(ax + max(0, aw - width), round(x))),
            max(ay, min(ay + max(0, ah - height), round(y))))


def pet_work_area(window=None):
    """Return logical coordinates; WinForms screen rectangles are physical."""
    from .window_geometry import get_work_area
    area = get_work_area()
    if sys.platform == 'win32':
        import ctypes
        scale = ctypes.windll.user32.GetDpiForSystem() / 96 or 1
        native = getattr(window, 'native', None)
        if native is not None:
            from System.Windows.Forms import Screen
            rect = Screen.FromHandle(native.Handle).WorkingArea
            area = (rect.X, rect.Y, rect.Width, rect.Height)
            scale = native._scale or 1
        return tuple(round(v / scale) for v in area)
    return area


def snap_position(x, y, width, height, area, threshold=56):
    """Return the closest nearby work-area edge; never hide the character."""
    ax, ay, aw, ah = area
    right, bottom = ax + max(0, aw - width), ay + max(0, ah - height)
    edges = [(abs(x - ax), ax, min(bottom, max(ay, y))),
             (abs(x - right), right, min(bottom, max(ay, y))),
             (abs(y - ay), min(right, max(ax, x)), ay),
             (abs(y - bottom), min(right, max(ax, x)), bottom)]
    distance, tx, ty = min(edges, key=lambda item: item[0])
    return (tx, ty) if distance <= threshold else None


def read_activity(api: Any) -> tuple[list[dict], str]:
    """Copy the existing in-memory projections without consuming stream events."""
    pending = ''
    for sid, session in list(getattr(api, '_assistant_sessions', {}).items()):
        if getattr(session, '_pending', None) or getattr(session, '_user_decision_requested', False):
            pending = str(sid)
            break
    hub = getattr(api, '_assistant_stream_hub', None)
    if hub is None:
        return [], pending
    with hub._records_lock:
        records = list(hub.records.items())
    snapshots = []
    for rid, record in records:
        with record['lock']:
            events = record.get('events', [])[-80:]
            tool = next((e for e in reversed(events) if e.get('kind') == 'tool_activity'), {})
            terminal = next((e for e in reversed(events) if e.get('kind') in {'run_done', 'run_error'}), {})
            result = terminal.get('result') or {}
            stage = next((e for e in reversed(events) if e.get('kind') == 'stage'), {})
            snapshots.append({
                'run_id': rid, 'session_id': record.get('session_id', ''),
                'created_at': record.get('created_at', 0), 'done': bool(record.get('done')),
                'working': tool.get('data', {}).get('status') == 'start',
                'failed': terminal.get('kind') == 'run_error' or result.get('ok') is False,
                'cancelled': result.get('status') in {'cancelled', 'interrupted'},
                'activity': str(tool.get('data', {}).get('tool') or stage.get('data', {}).get('label') or '')[:160],
            })
    return snapshots, pending


class PetActivity:
    """Small read-only view model; transitions use monotonic time."""

    def __init__(self) -> None:
        self.seen: set[str] = set()
        self.started = False
        self.last_active = time.monotonic()
        self.notice_until = 0.0
        self.notice = 'idle'
        self.session_id = ''

    def update(self, runs: list[dict], pending: str = '', *, now: float | None = None) -> dict:
        now = time.monotonic() if now is None else now
        if not self.started:
            self.seen.update(r['run_id'] for r in runs if r.get('done'))
            self.last_active = now
            self.started = True
        for run in sorted(runs, key=lambda r: r.get('created_at', 0)):
            if run.get('done') and run['run_id'] not in self.seen:
                self.notice = 'idle' if run.get('cancelled') else ('alert' if run.get('failed') else 'complete')
                self.notice_until = now + 6
                self.last_active = now
                self.session_id = run.get('session_id', '')
                self.seen.add(run['run_id'])
        # Bound memory even when the companion runs for days.
        if len(self.seen) > 512:
            self.seen.intersection_update(r['run_id'] for r in runs)
        active = [r for r in runs if not r.get('done')]
        if pending:
            self.session_id = pending
            self.last_active = now
            state = 'wave'
        elif active:
            run = max(active, key=lambda r: r.get('created_at', 0))
            self.session_id = run.get('session_id', '')
            self.last_active = now
            state = 'working' if run.get('working') else 'thinking'
        elif now < self.notice_until:
            state = self.notice
        else:
            state = 'sleep' if now - self.last_active >= 180 else 'idle'
        return {'state': state, 'session_id': self.session_id}


class _PetBridge:
    """Only companion-specific methods are exposed in the secondary WebView."""

    def __init__(self, controller: DesktopPet) -> None:
        self._controller = controller

    def status(self) -> dict:
        c = self._controller
        runs, pending = read_activity(c.api)
        with c.activity_lock:
            state = c.activity.update(runs, pending)
            if time.monotonic() < c.interaction_until and not pending:
                state = {**state, 'state': 'wave'}
        active = next((r for r in runs if r['session_id'] == state['session_id'] and not r['done']), {})
        animation = ('drag-' + getattr(c, 'drag_direction', 'up')) if c.dragging else 'release' if time.monotonic() < c.release_until else state['state']
        c.animation_state = animation
        if sys.platform != 'win32' and c.window is not None:
            x, y = int(c.window.x), int(c.window.y)
            bounds = body_bounds(animation, c.pet_width, c.dock_side == 'right' and not c.dragging)
            area = nearest_area(x+(bounds[0]+bounds[2])/2, y+(bounds[1]+bounds[3])/2, pet_work_areas())
            size = pet_dimensions(area, user_scale=getattr(c.api.settings_mgr.get(), 'gui_pet_scale', 1))
            if size != (c.pet_width, c.pet_height):
                c.pet_width, c.pet_height = size
                c.window.resize(*size)
                bounds = body_bounds(animation, c.pet_width, c.dock_side == 'right' and not c.dragging)
            target = contain_body(x, y, bounds, area)
            if c.dock_side and not c.dragging:
                _, tx, ty = body_dock(x, y, bounds, area, side=c.dock_side)
                target = (tx, ty)
            if target != (x, y):
                c.window.move(*target)
        return {**state, 'animation': animation, 'dragging': c.dragging,
                'mirrored': c.dock_side == 'right' and not c.dragging,
                'native': sys.platform == 'win32' and c._native_animation is not None,
                'task': c.task_names.get(state['session_id'], ''),
                'activity': active.get('activity', ''), 'locale': getattr(c.api, '_locale', 'en')}

    def interact(self) -> dict:
        c = self._controller
        with c.lock:
            c.interaction_until = time.monotonic() + 4
            if c.chat_visible:
                c.hide_chat()
            else:
                c.show_chat(toolbar=True)
        return {'ok': True}

    def chat_open(self) -> dict:
        self._controller.show_chat()
        return {'ok': True}

    def chat_snapshot(self, session_id: str = '', include_history: bool = True) -> dict:
        c = self._controller
        mode = c.chat_mode
        locale = getattr(c.api, '_locale', 'zh')
        theme = _effective_theme(c)
        if mode != 'chat':
            return {'ok': True, 'mode': mode, 'locale': locale, 'theme': theme,
                    'snap': bool(c.api.settings_mgr.get().gui_pet_snap)}
        from .desktop_pet_chat import snapshot
        return {**snapshot(c, session_id, include_history=include_history),
                'mode': mode, 'locale': locale, 'theme': theme}

    def menu(self) -> dict:
        self._controller.show_chat(menu=True)
        return {'ok': True}

    def dismiss_actions(self, mode: str = '') -> dict:
        # A delayed blur from the icon strip must not close a newly opened chat.
        c = self._controller
        with c.lock:
            if c.chat_mode != 'chat' and (not mode or c.chat_mode == mode):
                c.hide_chat()
        return {'ok': True}

    def chat_hide(self) -> dict:
        self._controller.hide_chat()
        return {'ok': True}

    def chat_layout(self, height: int = 52, width: int = 280, mode: str = '') -> dict:
        c = self._controller
        with c.lock:
            if not c.chat_visible or (mode and mode != c.chat_mode):
                return {'ok': True}
            size = (min(420, max(132, int(width))), min(420, max(44, int(height))))
            if size != (c.chat_width, c.chat_height):
                c.chat_width, c.chat_height = size
                if c.chat_window is not None:
                    c.chat_window.resize(*size)
                    c.position_chat()
        return {'ok': True}

    def chat_new(self) -> dict:
        import uuid
        sid = 'pet-' + uuid.uuid4().hex
        self._controller.chat_session_id = sid
        self._controller.chat_session_ids.add(sid)
        self._controller.chat_created_ids.add(sid)
        return {'ok': True, 'session_id': sid}

    def chat_send(self, session_id: str, message: str) -> dict:
        from .desktop_pet_chat import send
        return send(self._controller, session_id, message)

    def chat_events(self, session_id: str, run_id: str, offset: int = 0) -> dict:
        from .desktop_pet_chat import events
        return events(self._controller, session_id, run_id, offset)

    def open_assistant(self) -> dict:
        c = self._controller
        c.hide_chat()
        result = c.api.show_window_from_tray()
        sid = c.chat_session_id or c.activity.session_id
        if sid not in c.chat_session_ids and sid not in (getattr(c.api, "_app_attention_state", {}).get("open_session_ids") or []):
            sid = ""
        detail = json.dumps({'sessionId': sid}, ensure_ascii=False)
        event = 'argusai:open-assistant-session' if sid else 'argusai:open-assistant'
        if result.get('ok') and getattr(c.api, '_window', None) is not None:
            c.api._window.evaluate_js(f'window.dispatchEvent(new CustomEvent({json.dumps(event)}, {{detail:{detail}}}))')
        return result

    def move(self, dx: int, dy: int) -> None:
        c = self._controller
        if not c._enabled or c._closing:
            return
        c.drag_direction = drag_direction(dx, dy, getattr(c, 'drag_direction', 'up'))
        if not c.dragging and c.chat_visible:
            self.chat_hide()
        c.dragging = True
        c.dock_side = None
        c.snap_generation += 1
        if c.window is not None:
            x, y = int(c.window.x) + max(-2000, min(2000, int(dx))), int(c.window.y) + max(-2000, min(2000, int(dy)))
            bounds = body_bounds('drag-'+c.drag_direction, c.pet_width)
            c.work_area = nearest_area(x+(bounds[0]+bounds[2])/2, y+(bounds[1]+bounds[3])/2, pet_work_areas())
            position = contain_body(x, y, bounds, c.work_area)
            c.window.move(*position)

    def save_position(self) -> None:
        c = self._controller
        if c.window is None:
            return
        x, y = int(c.window.x), int(c.window.y)
        def save(settings):
            settings.gui_pet_x, settings.gui_pet_y = x, y
        c.api.settings_mgr.update(save)
        c.position_chat()

    def hide(self) -> dict:
        return self._controller.api.set_desktop_pet_enabled(False)

    def finish_drag(self) -> None:
        if not self._controller.dragging:
            return
        self._controller.dragging = False
        self._controller.release_until = time.monotonic() + .45
        self.save_position()
        self._controller.snap_to_edge()

    def snap_enabled(self, enabled: bool) -> dict:
        return self._controller.api.set_desktop_pet_snap(bool(enabled))

    def reset_position(self) -> dict:
        self._controller.reset_position()
        return {'ok': True}


class DesktopPet:
    def __init__(self, api: Any) -> None:
        self.api = api
        self.window = None
        self.lock = threading.RLock()
        self.activity_lock = threading.RLock()
        self.activity = PetActivity()
        self._closing = False
        self._enabled = False
        self._native_animation = None
        self.interaction_until = 0.0
        self.chat_window = None
        self.chat_visible = False
        self.chat_height = 64
        self.chat_width = 280
        self.chat_mode = 'chat'
        self.dock_side = None
        self.work_area = None
        self.animation_state = 'idle'
        self.pet_width, self.pet_height = WINDOW_SIZE
        self.chat_session_id = ''
        self.chat_session_ids: set[str] = set()
        self.chat_created_ids: set[str] = set()
        self.snap_generation = 0
        self.dragging = False
        self.drag_direction = 'up'
        self.release_until = 0.0
        self.task_names = {}

    def set_enabled(self, enabled: bool) -> None:
        with self.lock:
            if self._closing:
                return
            self._enabled = enabled
            if not enabled:
                self.hide_chat()
                self.dragging = False
                self.snap_generation += 1
                if self.window is not None:
                    _notify_companion_visibility(self.window, "window.petVisibility && window.petVisibility(false)")
                    _hide_companion_window(self.window)
                return
            if sys.platform.startswith('linux'):
                import webview
                if getattr(webview.guilib, '__name__', '').endswith('gtk'):
                    from gi.repository import Gdk
                    if 'Wayland' in type(Gdk.Display.get_default()).__name__:
                        raise RuntimeError('Wayland 不支持桌宠绝对定位；请使用 GDK_BACKEND=x11 argusai --gui 启动后启用桌宠。')
            if self.window is not None:
                self._reveal_pet()
                return
            import webview
            settings = self.api.settings_mgr.get()
            area = pet_work_area()
            if settings.gui_pet_x is not None and settings.gui_pet_y is not None:
                area = nearest_area(settings.gui_pet_x, settings.gui_pet_y, pet_work_areas())
            ax, ay, aw, ah = area
            width, height = pet_dimensions(area, user_scale=getattr(settings, 'gui_pet_scale', 1))
            self.pet_width, self.pet_height = width, height
            x = settings.gui_pet_x if settings.gui_pet_x is not None else ax + aw - width
            y = settings.gui_pet_y if settings.gui_pet_y is not None else ay + ah - height
            x = max(ax, min(ax + max(0, aw - width), int(x)))
            y = max(ay, min(ay + max(0, ah - height), int(y)))
            if not (ASSET_DIR / 'idle.webp').is_file():
                raise FileNotFoundError('Desktop companion assets are missing')
            self.window = webview.create_window(
                'ArgusAI companion', url=(ASSET_DIR / 'index.html').resolve().as_uri(),
                js_api=_PetBridge(self), width=width, height=height, x=x, y=y,
                min_size=(64, 64), frameless=True, transparent=True, on_top=True,
                resizable=False, easy_drag=False, shadow=False, focus=False,
                background_color='#000000', hidden=sys.platform == 'darwin',
            )
            # The companion needs only fire-and-forget bridge callbacks.
            # pywebview's default evaluate_js wraps callbacks in eval, which
            # WebKit correctly rejects under these pages' strict CSP.
            configure_pet_window(self.window, position=(x, y))

            self.window.events.closing += self._on_closing
            self.window.events.loaded += self._prepare_native_window
            if sys.platform == 'darwin':
                self.window.events.loaded += self._reveal_pet
                if self.window.events.loaded.is_set():
                    self._reveal_pet()

    def _reveal_pet(self) -> None:
        window = self.window
        if window is None or not self._enabled or self._closing:
            return
        _show_companion_window(window, visible=lambda: self._enabled and self.window is window)
        if sys.platform == 'win32':
            # Native WindowsPetAnimation drives rendering; keep hidden WebView2 poller off.
            animation = self._native_animation
            if animation is not None:
                animation.next_status = 0
            return
        _notify_companion_visibility(window, "window.petVisibility && window.petVisibility(true)")

    def _prepare_native_window(self) -> None:
        if sys.platform != 'win32' or self.window is None:
            return
        from .tray import run_on_winforms_ui
        from .desktop_pet_windows import WindowsPetAnimation
        _notify_companion_visibility(self.window, "window.petVisibility && window.petVisibility(false)")
        def prepare():
            if not self._closing and self.window is not None and self._native_animation is None:
                self._native_animation = WindowsPetAnimation(self)
        run_on_winforms_ui(prepare)

    def show_chat(self, menu=False, toolbar=False) -> None:
        import webview
        with self.lock:
            if self._closing or not self._enabled:
                return
            self.chat_mode = 'toolbar' if toolbar else 'menu' if menu else 'chat'
            self.chat_width, self.chat_height = (132, 44) if toolbar else (196, 210) if menu else (280, 52)
            if self.chat_window is not None:
                self.chat_visible = True
                if self.chat_window.events.loaded.is_set():
                    self._reveal_chat()
                return
            # Avoid evaluate_js while holding self.lock (may be called via interact()).
            # chat_snapshot() immediately refreshes the live app theme on load.
            initial_theme = getattr(self, '_last_theme', None) or (
                _win32_system_theme() if sys.platform == 'win32' else 'dark'
            )
            ax, ay, aw, ah = pet_work_area(self.window)
            width, height = self.chat_width, self.chat_height
            pet_x = int(self.window.x) if self.window is not None else ax + aw
            pet_y = int(self.window.y) if self.window is not None else ay + ah
            x = pet_x - width - 12 if pet_x - width >= ax else pet_x + self.pet_width + 12
            x = max(ax, min(ax + max(0, aw - width), x))
            y = max(ay, min(ay + max(0, ah - height), pet_y + self.pet_height - height))
            self.chat_window = webview.create_window(
                'ArgusAI · 桌宠气泡', url=(ASSET_DIR / 'chat.html').resolve().as_uri(),
                js_api=_PetBridge(self), width=width, height=height, x=x, y=y,
                min_size=(132, 44), on_top=True, frameless=True, resizable=False, shadow=False,
                easy_drag=False, background_color='#ffffff' if initial_theme == 'light' else '#141416',
                hidden=True, focus=sys.platform not in {'darwin', 'win32'},
            )
            self.chat_visible = True
            configure_pet_window(self.chat_window, rounded=True)
            def reveal_chat():
                if sys.platform == 'win32':
                    from .tray import run_on_winforms_ui
                    run_on_winforms_ui(self._reveal_chat)
                else:
                    self._reveal_chat()
            self.chat_window.events.loaded += reveal_chat
            self.chat_window.events.closing += self._on_chat_closing
            if self.chat_window.events.loaded.is_set():
                reveal_chat()

    def _reveal_chat(self) -> None:
        window = self.chat_window
        if window is None or not self.chat_visible or self._closing:
            return
        mode = self.chat_mode
        if sys.platform == 'win32':
            native = getattr(window, 'native', None)
            if native is not None and not getattr(native, 'IsDisposed', False):
                try:
                    from System.Drawing import ColorTranslator  # type: ignore[import-untyped]
                    hex_bg = '#ffffff' if getattr(self, '_last_theme', 'dark') == 'light' else '#141416'
                    native.BackColor = ColorTranslator.FromHtml(hex_bg)
                except Exception:
                    pass
        window.resize(self.chat_width, self.chat_height)
        self.position_chat()
        _show_companion_window(
            window,
            visible=lambda: self.chat_visible and self.chat_window is window and self.chat_mode == mode,
            focus=mode == 'chat',
        )
        _notify_companion_visibility(
            window, f'window.petChatVisibility && window.petChatVisibility(true, {json.dumps(mode)})',
        )

    def hide_chat(self) -> None:
        with self.lock:
            if not self.chat_visible:
                return
            self.chat_visible = False
            window = self.chat_window
            if window is not None:
                _notify_companion_visibility(window, 'window.petChatVisibility && window.petChatVisibility(false)')
                _hide_companion_window(window)

    def _on_chat_closing(self) -> bool:
        # ``destroy`` is dispatched asynchronously by Cocoa. The controller
        # clears ``chat_window`` before scheduling it, so a later native close
        # callback must be allowed through. Otherwise this auxiliary window
        # vetoes the whole application Quit.
        if (
            self._closing
            or self.chat_window is None
            or getattr(self.api, '_quit_requested', False)
        ):
            return True

        threading.Thread(target=self.hide_chat, daemon=True).start()
        return False

    def position_chat(self) -> None:
        if self.chat_window is None or self.window is None:
            return
        if self._native_animation is not None:
            self._native_animation.position_chat()
            return
        bounds = body_bounds('idle', self.pet_width, self.dock_side == 'right' and not self.dragging)
        ax, ay, aw, ah = nearest_area(int(self.window.x)+(bounds[0]+bounds[2])/2,
                                     int(self.window.y)+(bounds[1]+bounds[3])/2, pet_work_areas())
        px, py = int(self.window.x), int(self.window.y)
        width, height = self.chat_width, self.chat_height
        x = px+bounds[0]-width-8 if px+bounds[0]-width >= ax else px+bounds[2]+8
        y = py + bounds[3] - height
        if self.chat_mode == 'toolbar':
            x = px + (bounds[0] + bounds[2] - width) / 2
            y = py + bounds[3] + 6
            if y + height > ay + ah:
                y = py + bounds[1] - height - 6
        self.chat_window.move(round(max(ax, min(ax + max(0, aw - width), x))),
                              round(max(ay, min(ay + max(0, ah - height), y))))

    def _on_closing(self) -> bool:
        # On Cocoa, ``Window.destroy`` schedules ``NSWindow.close`` for the
        # next main-loop turn. ``close`` has already cleared ``self.window``
        # by then, which identifies this as programmatic teardown. Let it
        # close instead of vetoing application termination and merely hiding
        # the companion.
        if (
            self._closing
            or self.window is None
            or getattr(self.api, '_quit_requested', False)
        ):
            return True
        threading.Thread(target=lambda: self.api.set_desktop_pet_enabled(False), daemon=True).start()
        return False

    def snap_to_edge(self, area=None) -> None:
        if self.window is None or not self.api.settings_mgr.get().gui_pet_snap:
            return
        if self._native_animation is not None:
            self._native_animation.snap_to_edge()
            return
        work_area = area or self.work_area or pet_work_area(self.window)
        x, y = int(self.window.x), int(self.window.y)
        dock = body_dock(x, y, body_bounds(self.animation_state, self.pet_width, self.dock_side == 'right' and not self.dragging), work_area)
        if dock is None:
            return
        side = dock[0]
        # Compute destination using the post-snap mirrored bounds so right-edge snap never jumps.
        _, tx, ty = body_dock(x, y, body_bounds(self.animation_state, self.pet_width, side == 'right'), work_area, side=side)
        self.dock_side = side
        target = (tx, ty)
        self.snap_generation += 1
        generation = self.snap_generation
        def animate():
            started = time.monotonic()
            while self.window is not None and generation == self.snap_generation:
                progress = min(1, (time.monotonic() - started) / .28)
                eased = 1 - (1 - progress) ** 3
                self.window.move(round(x + (target[0] - x) * eased), round(y + (target[1] - y) * eased))
                if progress >= 1:
                    _PetBridge(self).save_position()
                    return
                time.sleep(1 / 60)
        threading.Thread(target=animate, daemon=True).start()

    def reset_position(self) -> None:
        self.snap_generation += 1
        self.dragging = False
        if self._native_animation is not None:
            self._native_animation.reset_position()
        elif self.window is not None:
            area = nearest_area(self.window.x + self.pet_width / 2,
                                self.window.y + self.pet_height / 2, pet_work_areas())
            ax, ay, aw, ah = area
            self.dock_side = None
            self.window.move(*contain_position(ax + aw - self.pet_width - 24,
                                               ay + ah - self.pet_height - 24,
                                               self.pet_width, self.pet_height, area))
            _PetBridge(self).save_position()

    def close(self) -> None:
        with self.lock:
            self.snap_generation += 1
            self._enabled = False
            self.chat_visible = False
            # Terminal lifecycle latch. Cocoa dispatches ``destroy`` to the
            # main loop and may ask every auxiliary window for permission
            # only after this method returns. Resetting the flag here lets a
            # pet/chat window veto the parent application's Quit.
            self._closing = True
            chat, self.chat_window = self.chat_window, None
            animation, self._native_animation = self._native_animation, None
            window, self.window = self.window, None
        # Close WindowsPetAnimation synchronously on the UI thread before destroying windows
        # so no timer ticks or GDI calls race against form disposal.
        if animation is not None:
            _close_native_animation_sync(animation)
        if chat is not None:
            chat.destroy()
        if window is not None:
            window.destroy()
