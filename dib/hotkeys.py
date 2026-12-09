"""Global hotkeys (exit + customizable one-key boss hide, default F12) via message-only window + fallback."""
from __future__ import annotations

import ctypes
import queue

import win32api
import win32con
import win32gui

from . import config

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000

# Common readable key names for Windows virtual key codes
_VK_NAMES: dict[int, str] = {
    **{0x70 + i: f'F{i + 1}' for i in range(12)},  # F1..F12
    **{ord(ch): ch for ch in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'},
    0x13: 'Pause',
    0x20: 'Space',
    0x2D: 'Insert',
    0x2E: 'Delete',
    0x24: 'Home',
    0x23: 'End',
    0x21: 'PageUp',
    0x22: 'PageDown',
    0xC0: '`',
    0xBD: '-',
    0xBB: '=',
    0xDB: '[',
    0xDD: ']',
    0xDC: '\\',
}

# Tk keysym -> Windows VK mapping for interactive hotkey recording
_KEYSYM_TO_VK: dict[str, int] = {
    **{f'F{i}': 0x6F + i for i in range(1, 13)},
    **{ch.lower(): ord(ch) for ch in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'},
    **{ch: ord(ch) for ch in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'},
    'Pause': 0x13,
    'space': 0x20,
    'Insert': 0x2D,
    'Delete': 0x2E,
    'Home': 0x24,
    'End': 0x23,
    'Prior': 0x21,
    'Next': 0x22,
    'grave': 0xC0,
    'minus': 0xBD,
    'equal': 0xBB,
    'bracketleft': 0xDB,
    'bracketright': 0xDD,
    'backslash': 0xDC,
}

_MODIFIER_KEYSYMS = {
    'Control_L', 'Control_R', 'Alt_L', 'Alt_R', 'Shift_L', 'Shift_R',
    'Super_L', 'Super_R', 'Win_L', 'Win_R', 'Caps_Lock', 'Num_Lock', 'Escape',
}


def format_hotkey(vk: int, mods: int = 0) -> str:
    """Format a (vk, mods) pair into a clean human-readable label like ``F12`` or ``Ctrl+Alt+H``."""
    parts = []
    if mods & MOD_CONTROL:
        parts.append('Ctrl')
    if mods & MOD_ALT:
        parts.append('Alt')
    if mods & MOD_SHIFT:
        parts.append('Shift')
    key_name = _VK_NAMES.get(int(vk), f'VK_{int(vk):02X}')
    parts.append(key_name)
    return '+'.join(parts)


def tk_event_to_hotkey(event) -> tuple[int, int, str] | None:
    """Convert a Tk ``<KeyPress>`` event into ``(vk, mods, label)``, or ``None`` for bare modifiers."""
    sym = getattr(event, 'keysym', '') or ''
    if sym in _MODIFIER_KEYSYMS:
        return None
    vk = _KEYSYM_TO_VK.get(sym)
    if vk is None:
        keycode = int(getattr(event, 'keycode', 0) or 0)
        if keycode in _VK_NAMES:
            vk = keycode
    if vk is None:
        return None
    state = int(getattr(event, 'state', 0) or 0)
    mods = 0
    if state & 0x0004:
        mods |= MOD_CONTROL
    if state & 0x20000 or state & 0x0008:
        mods |= MOD_ALT
    if state & 0x0001:
        mods |= MOD_SHIFT
    return vk, mods, format_hotkey(vk, mods)


def normalize_boss_key(raw) -> dict:
    """Normalize persisted boss-key config dict into ``{'vk', 'mods', 'label'}``."""
    if isinstance(raw, dict):
        try:
            vk = int(raw.get('vk', config.HIDE_HOTKEY_VK))
            mods = int(raw.get('mods', config.HIDE_HOTKEY_MODIFIERS)) & (MOD_CONTROL | MOD_ALT | MOD_SHIFT)
            if 0x08 <= vk <= 0xFE:
                return {'vk': vk, 'mods': mods, 'label': format_hotkey(vk, mods)}
        except (TypeError, ValueError):
            pass
    return {
        'vk': config.HIDE_HOTKEY_VK,
        'mods': config.HIDE_HOTKEY_MODIFIERS,
        'label': config.HIDE_HOTKEY_LABEL,
    }


class Hotkeys:
    def __init__(self, boss_vk: int = config.HIDE_HOTKEY_VK, boss_mods: int = config.HIDE_HOTKEY_MODIFIERS):
        self.pending = queue.SimpleQueue()
        self.registered = set()
        self.boss_vk = int(boss_vk)
        self.boss_mods = int(boss_mods) & (MOD_CONTROL | MOD_ALT | MOD_SHIFT)
        self._boss_was_down = False
        self.instance = win32api.GetModuleHandle(None)
        self.class_name = f'DesktopIconBilliardsHotkeys-{id(self)}'
        window_class = win32gui.WNDCLASS()
        window_class.hInstance = self.instance
        window_class.lpszClassName = self.class_name
        window_class.lpfnWndProc = self._message
        win32gui.RegisterClass(window_class)
        # HWND_MESSAGE: invisible, but dispatched by Tk's native message loop.
        self.hwnd = win32gui.CreateWindow(self.class_name, '', 0, 0, 0, 0, 0, -3, 0, self.instance, None)
        user32 = ctypes.windll.user32
        user32.RegisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
        user32.UnregisterHotKey.argtypes = [ctypes.c_void_p, ctypes.c_int]
        if user32.RegisterHotKey(self.hwnd, config.HOTKEY_ID, config.HOTKEY_MODIFIERS | MOD_NOREPEAT, config.HOTKEY_VK):
            self.registered.add(config.HOTKEY_ID)
        self.set_boss_key(self.boss_vk, self.boss_mods)

    def set_boss_key(self, vk: int, mods: int = 0) -> bool:
        """Register (or re-register) the customizable one-key boss hide hotkey.

        Even if Windows declines ``RegisterHotKey`` (for example bare ``F12`` when a debugger
        reserves it), :meth:`poll_fallback` still catches the key cleanly so it always works.
        """
        user32 = ctypes.windll.user32
        if config.HIDE_HOTKEY_ID in self.registered:
            user32.UnregisterHotKey(self.hwnd, config.HIDE_HOTKEY_ID)
            self.registered.discard(config.HIDE_HOTKEY_ID)
        self.boss_vk = int(vk)
        self.boss_mods = int(mods) & (MOD_CONTROL | MOD_ALT | MOD_SHIFT)
        self._boss_was_down = False
        # Flush any stale LSB "pressed since last query" bit from before binding the key.
        if self.boss_vk:
            try:
                win32api.GetAsyncKeyState(self.boss_vk)
            except Exception:
                pass
        ok = bool(user32.RegisterHotKey(self.hwnd, config.HIDE_HOTKEY_ID,
                                        self.boss_mods | MOD_NOREPEAT, self.boss_vk))
        if ok:
            self.registered.add(config.HIDE_HOTKEY_ID)
        return ok

    def poll_fallback(self):
        """Edge-detect the boss hotkey via GetAsyncKeyState when RegisterHotKey could not claim it.

        Checks BOTH the high bit (0x8000, currently down) AND the low bit (0x0001, tapped between polls)
        so even fast <20ms F12 taps in AI/LAN/Online/Classic modes are never missed!
        """
        if config.HIDE_HOTKEY_ID in self.registered or not self.boss_vk:
            return
        state = int(win32api.GetAsyncKeyState(self.boss_vk))
        down = bool(state & 0x8000)
        tapped = bool(state & 0x0001)
        if down or tapped:
            ctrl = bool(win32api.GetAsyncKeyState(win32con.VK_CONTROL) & 0x8000)
            alt = bool(win32api.GetAsyncKeyState(win32con.VK_MENU) & 0x8000)
            shift = bool(win32api.GetAsyncKeyState(win32con.VK_SHIFT) & 0x8000)
            mods_match = (
                ctrl == bool(self.boss_mods & MOD_CONTROL)
                and alt == bool(self.boss_mods & MOD_ALT)
                and shift == bool(self.boss_mods & MOD_SHIFT)
            )
            if mods_match and not self._boss_was_down:
                self.pending.put(config.HIDE_HOTKEY_ID)
                self._boss_was_down = down
                return
        self._boss_was_down = down

    def _message(self, hwnd, message, wparam, lparam):
        if message == win32con.WM_HOTKEY and wparam in self.registered:
            self.pending.put(wparam)
            return 0
        return win32gui.DefWindowProc(hwnd, message, wparam, lparam)

    def close(self):
        for identifier in list(self.registered):
            ctypes.windll.user32.UnregisterHotKey(self.hwnd, identifier)
        self.registered.clear()
        win32gui.DestroyWindow(self.hwnd)
        win32gui.UnregisterClass(self.class_name, self.instance)
