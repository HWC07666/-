"""Topmost, click-through per-pixel-alpha Win32 overlay windows for Sanguosha flower & egg effects."""
from __future__ import annotations

import ctypes
import struct
import time
from ctypes import wintypes as W

import win32api
import win32con
import win32gui

from .art import gift_effect_art

WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000


class _TopmostSurface:
    """One reusable topmost click-through layered popup window."""

    def __init__(self, classname: str):
        self.hwnd = win32gui.CreateWindowEx(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            classname,
            '',
            win32con.WS_POPUP,
            0, 0, 1, 1,
            0, 0, win32api.GetModuleHandle(None), None,
        )
        self.dc = win32gui.CreateCompatibleDC(0)
        self.bitmap = None
        self.old = None
        self.bits = ctypes.c_void_p()
        self.size = None
        self.visible = False

    def _ensure_dib(self, size: tuple[int, int]):
        if self.size == size and self.bitmap is not None:
            return
        if self.old:
            win32gui.SelectObject(self.dc, self.old)
            self.old = None
        if self.bitmap:
            win32gui.DeleteObject(self.bitmap)
            self.bitmap = None
        w, h = size
        header = ctypes.create_string_buffer(struct.pack('<IiiHHIIiiII', 40, w, -h, 1, 32, 0,
                                                         w * h * 4, 0, 0, 0, 0))
        create = ctypes.windll.gdi32.CreateDIBSection
        create.argtypes = [W.HDC, ctypes.c_void_p, W.UINT, ctypes.POINTER(ctypes.c_void_p), W.HANDLE, W.DWORD]
        create.restype = W.HBITMAP
        self.bitmap = create(self.dc, header, 0, ctypes.byref(self.bits), None, 0)
        if not self.bitmap:
            raise ctypes.WinError()
        self.old = win32gui.SelectObject(self.dc, self.bitmap)
        self.size = size

    def present(self, frame, screen_x: int, screen_y: int):
        self._ensure_dib(frame.size)
        data = frame.convert('RGBa').tobytes('raw', 'BGRa')
        ctypes.memmove(self.bits, data, len(data))
        if not self.visible:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
            self.visible = True
        win32gui.SetWindowPos(
            self.hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
        )
        win32gui.UpdateLayeredWindow(
            self.hwnd, 0, (int(screen_x), int(screen_y)), frame.size,
            self.dc, (0, 0), 0, (0, 0, 255, 1), 2,
        )

    def hide(self):
        if self.visible:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
            self.visible = False

    def close(self):
        if self.old:
            win32gui.SelectObject(self.dc, self.old)
            self.old = None
        if self.bitmap:
            win32gui.DeleteObject(self.bitmap)
            self.bitmap = None
        if self.dc:
            win32gui.DeleteDC(self.dc)
            self.dc = None
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.DestroyWindow(self.hwnd)
        self.hwnd = 0


class TopmostGiftEffects:
    """Plays Sanguosha flower-bloom and egg-smash animations directly over avatar cards at ~50 FPS."""

    DURATION = 2.25

    def __init__(self, root):
        self.root = root
        self.hidden = False
        self._closed = False
        self._job = None
        self._active: dict[str, dict] = {}
        self._surfaces: dict[str, _TopmostSurface] = {}
        self._classname = f'MoyuGiftFx-{id(self)}'
        wc = win32gui.WNDCLASS()
        wc.hInstance = win32api.GetModuleHandle(None)
        wc.lpszClassName = self._classname
        wc.lpfnWndProc = win32gui.DefWindowProc
        try:
            win32gui.RegisterClass(wc)
        except win32gui.error as exc:
            if exc.winerror != 1410:
                raise

    def play(self, slot: str, kind: str, center_screen: tuple[int, int], sender_name: str = ''):
        if self._closed or kind not in ('flower', 'egg'):
            return
        self._active[slot] = {
            'kind': kind,
            'center': (int(center_screen[0]), int(center_screen[1])),
            'sender': (sender_name or '').strip()[:12],
            'started': time.perf_counter(),
        }
        if self._job is None:
            self._tick()

    def set_hidden(self, hidden: bool):
        self.hidden = bool(hidden)
        if self.hidden:
            for surf in self._surfaces.values():
                surf.hide()

    def _tick(self):
        self._job = None
        if self._closed:
            return
        now = time.perf_counter()
        expired = []
        for slot, item in list(self._active.items()):
            age = now - item['started']
            if age >= self.DURATION:
                expired.append(slot)
                continue
            if self.hidden:
                continue
            progress = age / self.DURATION
            frame = gift_effect_art(item['kind'], progress, sender_name=item['sender'])
            surf = self._surfaces.get(slot)
            if surf is None:
                surf = _TopmostSurface(self._classname)
                self._surfaces[slot] = surf
            cx, cy = item['center']
            surf.present(frame, cx - frame.width // 2, cy - frame.height // 2)

        for slot in expired:
            self._active.pop(slot, None)
            surf = self._surfaces.get(slot)
            if surf is not None:
                surf.hide()

        if self._active and not self._closed:
            self._job = self.root.after(20, self._tick)

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._job is not None:
            try:
                self.root.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None
        for surf in self._surfaces.values():
            surf.close()
        self._surfaces.clear()
        try:
            win32gui.UnregisterClass(self._classname, win32api.GetModuleHandle(None))
        except win32gui.error:
            pass
