"""Per-pixel-alpha desktop child windows that render the interactive table.

The Explorer icon layer is replaced by one layered child window per desktop icon
plus table layers for the rail, white ball, cue, and charge indicator. Icon artwork is extracted
through the Shell, so the game uses the user's real thumbnails and labels.
"""
from __future__ import annotations

import ctypes
import math
import os
import platform
import queue
import struct
import threading
import time
from collections import OrderedDict
from ctypes import wintypes as W

import comtypes
import win32api
import win32con
import win32gui
import win32process
from PIL import Image, ImageDraw, ImageFont

from . import diag
from .config import CREDIT, REPOSITORY_URL
from .art import (
    DANMAKU_PALETTE,
    OPPONENT_YELLOW,
    SELF_GREEN,
    ball_in_hand_art,
    charge_art,
    credit_layout,
    cue_art,
    danmaku_sprite,
    danmaku_strip_art,
    eight_ball_art,
    guide_art,
    pocket_art,
    pocket_particles,
    round_actions_art,
    round_actions_layout,
    speech_bubble_art,
    spin_toast_art,
    compose_sticker_bubble,
    sticker_bubble_art,
    sticker_bubble_shell,
    sticker_danmaku_sprite,
    table_art,
    turn_banner_art,
    white_art,
)
from .balls import MAX_BALLS, ball_summary, fill_sources, priority_order
from .display import dpi_context, monitors, window_dpi
from .eight_ball import MODE_8BALL_AI, MODE_8BALL_LAN, MODE_8BALL_PVP, MODE_CLASSIC, group_label
from .shell import ShellDesktop
from .stickers import decode_sticker_frames
from .table import MIN_SHOT_CHARGE, BilliardsMotion, spin_label, step_spin
from .wallpaper import primary_wallpaper

BALL_CANVAS = 148
INTRO_DURATION = 1.25
INTRO_STAGGER = 0.025
RING_LEVELS = 6
MAX_IMPACT = .23  # the largest ``impact`` value the table produces
GUIDE_INTERVAL = 1 / 30  # the aim guide is redrawn at most this often
LUMA_CELL = 8  # wallpaper pixels per cell of the brightness map
WS_EX_LAYERED = 0x80000
WS_EX_NOACTIVATE = 0x08000000
SM_SWAPBUTTON = 23


class ImageFactory(comtypes.IUnknown):
    _iid_ = comtypes.GUID('{bcc18b79-ba16-442f-80c4-8a59c30c463b}')
    _methods_ = []


def _unpremultiply(image):
    """Shell bitmaps use premultiplied BGRA; Pillow needs straight alpha."""
    data = bytearray(image.tobytes())
    for index in range(3, len(data), 4):
        alpha = data[index]
        if 0 < alpha < 255:
            scale = 255 / alpha
            data[index - 3] = min(255, round(data[index - 3] * scale))
            data[index - 2] = min(255, round(data[index - 2] * scale))
            data[index - 1] = min(255, round(data[index - 1] * scale))
    return Image.frombytes('RGBA', image.size, bytes(data))


def artwork(identity, size):
    """Extract the Shell thumbnail for one desktop item as straight-alpha RGBA."""
    factory = ctypes.POINTER(ImageFactory)()
    create = ctypes.windll.shell32.SHCreateItemFromParsingName
    create.argtypes = [W.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(comtypes.GUID),
                       ctypes.POINTER(ctypes.POINTER(ImageFactory))]
    hr = create(identity, None, ctypes.byref(ImageFactory._iid_), ctypes.byref(factory))
    if hr < 0:
        raise OSError(f'Cannot load Shell artwork: {hr & 0xffffffff:08x}')
    bitmap = W.HBITMAP()
    ShellDesktop._invoke(factory, 3, [W.SIZE, W.UINT, ctypes.POINTER(W.HBITMAP)],
                         W.SIZE(size, size), 0, ctypes.byref(bitmap))
    try:
        return _unpremultiply(_bitmap_image(bitmap.value))
    finally:
        win32gui.DeleteObject(bitmap.value)


def _bitmap_image(bitmap):
    """Copy an unselected Shell bitmap into a top-down, 32-bit BGRA buffer."""
    get_bits = ctypes.WinDLL('gdi32', use_last_error=True).GetDIBits
    get_bits.argtypes = [W.HDC, W.HBITMAP, W.UINT, W.UINT, ctypes.c_void_p, ctypes.c_void_p, W.UINT]
    get_bits.restype = ctypes.c_int
    header_format = '<IiiHHIIiiII'
    header = ctypes.create_string_buffer(struct.calcsize(header_format))
    struct.pack_into('<I', header, 0, ctypes.sizeof(header))
    dc = win32gui.CreateCompatibleDC(0)
    try:
        if not get_bits(dc, bitmap, 0, 0, None, header, 0):
            raise ctypes.WinError(ctypes.get_last_error())
        _, width, height, *_ = struct.unpack(header_format, header)
        height = abs(height)
        if width <= 0 or height <= 0:
            raise ValueError('Invalid Shell bitmap dimensions')
        pixels = ctypes.create_string_buffer(width * height * 4)
        struct.pack_into(header_format, header, 0, ctypes.sizeof(header),
                         width, -height, 1, 32, 0, ctypes.sizeof(pixels), 0, 0, 0, 0)
        if get_bits(dc, bitmap, 0, height, pixels, header, 0) != height:
            raise ctypes.WinError(ctypes.get_last_error())
        return Image.frombytes('RGBA', (width, height), pixels.raw, 'raw', 'BGRA')
    finally:
        win32gui.DeleteDC(dc)


def desktop_listview():
    """Choose a full-size icon list owned by the desktop's Explorer process."""
    user32 = ctypes.windll.user32
    user32.GetShellWindow.argtypes = []
    user32.GetShellWindow.restype = W.HWND
    desktop = user32.GetShellWindow()
    if not desktop:
        raise RuntimeError('找不到 Windows 桌面窗口，请等待桌面加载完成后重试。')
    shell_pid = win32process.GetWindowThreadProcessId(desktop)[1]
    primary = next(m[2] for m in monitors() if m[4])
    found = []

    def covers_primary(hwnd):
        left, top, right, bottom = win32gui.GetClientRect(hwnd)
        x0, y0 = win32gui.ClientToScreen(hwnd, (left, top))
        x1, y1 = win32gui.ClientToScreen(hwnd, (right, bottom))
        return x0 <= primary[0] < primary[2] <= x1 and y0 <= primary[1] < primary[3] <= y1

    def visit(hwnd, _):
        if win32gui.GetClassName(hwnd) == 'SHELLDLL_DefView' and covers_primary(hwnd):
            child = 0
            while True:
                child = win32gui.FindWindowEx(hwnd, child, 'SysListView32', None)
                if not child:
                    break
                if covers_primary(child):
                    found.append((hwnd, child))
        return True

    def top(hwnd, _):
        # Explorer's FolderBrowser also contains DefView/ListView controls, but is
        # not a desktop. Do not select it just because it contains more items.
        if (win32gui.GetClassName(hwnd) in ('Progman', 'WorkerW')
                and win32process.GetWindowThreadProcessId(hwnd)[1] == shell_pid):
            win32gui.EnumChildWindows(hwnd, visit, None)
        return True

    with dpi_context(-4):
        win32gui.EnumWindows(top, None)
    if not found:
        raise RuntimeError('找不到覆盖主屏幕的 Explorer 桌面图标窗口，请确认 Windows 桌面已加载。')

    def score(pair):
        try:
            return bool(win32gui.IsWindowVisible(pair[1])), listview_count(pair[1])
        except win32gui.error:
            return False, 0

    chosen = max(found, key=score)
    diag.log(f'desktop selection: shell_pid={shell_pid} candidates={found} chosen={chosen}')
    return chosen


def listview_count(hwnd):
    """LVM_GETITEMCOUNT of the desktop list view."""
    return int(win32gui.SendMessage(hwnd, 0x1004, 0, 0))


def item_rects(hwnd, indexes):
    """Read the icon and label rectangles for list-view ``indexes``.

    An entry is ``None`` when the list view cannot report that item (index beyond its
    count, a changed desktop, or a third-party desktop manager); the caller skips it
    instead of abandoning the whole game.
    """
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    kernel.OpenProcess.restype = W.HANDLE
    kernel.VirtualAllocEx.argtypes = [W.HANDLE, ctypes.c_void_p, ctypes.c_size_t, W.DWORD, W.DWORD]
    kernel.VirtualAllocEx.restype = ctypes.c_void_p
    kernel.WriteProcessMemory.argtypes = [W.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p]
    kernel.ReadProcessMemory.argtypes = kernel.WriteProcessMemory.argtypes
    kernel.VirtualFreeEx.argtypes = [W.HANDLE, ctypes.c_void_p, ctypes.c_size_t, W.DWORD]
    kernel.CloseHandle.argtypes = [W.HANDLE]
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]

    def failure(operation):
        code = ctypes.get_last_error()
        diag.log(f'icon bounds: {operation} failed winerror={code} target_pid={pid} hwnd={hwnd} access=0x38')
        message = f'读取桌面图标位置失败（{operation}，Windows 错误 {code}）。'
        if code == 5:
            message += 'Windows 拒绝访问桌面进程，请确认游戏与桌面在同一登录会话运行，并检查安全软件的拦截记录。'
        return ctypes.WinError(code, message)

    process = kernel.OpenProcess(0x38, False, pid)
    if not process:
        raise failure('OpenProcess')
    pointer = kernel.VirtualAllocEx(process, None, ctypes.sizeof(W.RECT), 0x3000, 4)
    try:
        if not pointer:
            raise failure('VirtualAllocEx')
        count = listview_count(hwnd)
        result = []
        for index in indexes:
            row = [] if 0 <= index < count else None
            for kind in (1, 2):
                if row is None:
                    break
                rect = W.RECT(kind, 0, 0, 0)
                if not kernel.WriteProcessMemory(process, pointer, ctypes.byref(rect), ctypes.sizeof(rect), None):
                    raise failure('WriteProcessMemory')
                if not win32gui.SendMessage(hwnd, 0x100E, index, pointer):
                    row = None
                    break
                if not kernel.ReadProcessMemory(process, pointer, ctypes.byref(rect), ctypes.sizeof(rect), None):
                    raise failure('ReadProcessMemory')
                row.append((rect.left, rect.top, rect.right, rect.bottom))
            if row is not None and not (row[0][2] > row[0][0] and row[0][3] > row[0][1]):
                row = None  # an empty icon rectangle cannot be drawn
            result.append(row)
        return result
    finally:
        if pointer:
            kernel.VirtualFreeEx(process, pointer, 0, 0x8000)
        kernel.CloseHandle(process)


def map_rect(rect, source_origin, target_origin):
    dx = source_origin[0] - target_origin[0]
    dy = source_origin[1] - target_origin[1]
    return (rect[0] + dx, rect[1] + dy, rect[2] + dx, rect[3] + dy)


def _load_font(size):
    try:
        return ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', size)
    except OSError:
        return ImageFont.load_default(size)


class LayerSurface:
    """Reuse one top-down BGRA DIB and DC for each desktop child."""

    def __init__(self, hwnd, size, x, y):
        self.hwnd = hwnd
        self.size = size
        self.bitmap = None
        self.old = None
        self.last_frame = None
        self.dc = win32gui.CreateCompatibleDC(0)
        self.bits = ctypes.c_void_p()
        try:
            width, height = size
            header = ctypes.create_string_buffer(struct.pack('<IiiHHIIiiII', 40, width, -height, 1, 32, 0,
                                                             width * height * 4, 0, 0, 0, 0))
            create = ctypes.windll.gdi32.CreateDIBSection
            create.argtypes = [W.HDC, ctypes.c_void_p, W.UINT, ctypes.POINTER(ctypes.c_void_p), W.HANDLE, W.DWORD]
            create.restype = W.HBITMAP
            self.bitmap = create(self.dc, header, 0, ctypes.byref(self.bits), None, 0)
            if not self.bitmap:
                raise ctypes.WinError()
            self.old = win32gui.SelectObject(self.dc, self.bitmap)
            self.point = (x, y)
        except Exception:
            self.close()
            raise

    def present(self, frame, x=None, y=None):
        if x is not None:
            # Layered child windows take coordinates relative to their parent.
            self.point = (x, y)
        if frame is not self.last_frame:
            data = getattr(frame, '_bgra_bytes', None)
            if data is None:
                data = frame.convert('RGBa').tobytes('raw', 'BGRa')
                try:
                    frame._bgra_bytes = data
                except AttributeError:
                    pass
            ctypes.memmove(self.bits, data, len(data))
            self.last_frame = frame
        win32gui.UpdateLayeredWindow(self.hwnd, 0, self.point, self.size, self.dc, (0, 0), 0, (0, 0, 255, 1), 2)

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


class TablePointer:
    """Turn the held left mouse button into aim, charge and a shot."""

    def __init__(self):
        self.was_down = True
        self.held_since = None
        self.charge_origin = None
        self.charge_falling = False
        self.cursor = None
        self.over_table = False

    def update(self, game, now, x, y, down, over_table, lan_sender=None, *, online_sim: bool = False):
        self.cursor = (x, y)
        self.over_table = over_table
        if not game.is_local_turn():
            self.held_since = None
            self.charge_origin = None
            self.was_down = down
            return
        if over_table:
            game.aim_at(x, y)
        if down and not self.was_down and over_table:
            if game.state == 'ball_in_hand':
                if game.lan_role == 'guest' and lan_sender is not None:
                    if game.can_place_white(x, y):
                        left, top, _, _ = game.bounds
                        lan_sender({
                            'type': 'place_white',
                            'nx': (x - left) / max(1.0, float(game.width)),
                            'ny': (y - top) / max(1.0, float(game.height)),
                        })
                        if online_sim:
                            game.place_white(x, y)
                else:
                    game.place_white(x, y)
            elif game.state == 'ready':
                self.held_since = now
                self.charge_origin = (x, y)
        if self.held_since is not None:
            phase = (max(0., now - self.held_since) / 1.5) % 2
            self.charge_falling = phase >= 1
            power = 1 - abs(phase - 1)
            game.charge = power
            if not down:
                self.held_since = None
                self.charge_origin = None
                if over_table:
                    shot_power = max(MIN_SHOT_CHARGE, power)
                    if game.lan_role == 'guest' and lan_sender is not None:
                        dx, dy = game.aim[0], game.aim[1]
                        hdx, hdy = game.screen_aim_to_host_aim(dx, dy)
                        sx, sy = game.spin[0], game.spin[1]
                        lan_sender({
                            'type': 'shoot',
                            'dx': hdx,
                            'dy': hdy,
                            'power': shot_power,
                            'spin': [sx, sy],
                        })
                        if online_sim:
                            # 0ms client-side prediction in Host's congruent aspect space!
                            game.start_guest_shot(hdx, hdy, shot_power, (sx, sy), shots=game.shots + 1, is_host_space=True)
                        else:
                            game.state = 'stroke'
                            game.charge = 0.0
                            game.spin = (0.0, 0.0)
                    else:
                        game.shoot(shot_power, now)
                else:
                    game.charge = 0.0
        self.was_down = down


class BilliardsOverlay:
    """Own the layered windows and the printable-level state of the table."""

    def __init__(self, desktop, items, mode=MODE_CLASSIC, nickname=''):
        self.desktop = desktop
        self.mode = mode
        self.nickname = (nickname or '').strip()[:16] or '玩家1'
        # Own list: the chosen icons and the padding clones are collected here and must never
        # reach the layout snapshot that the desktop restore reads (``items`` is that list).
        self.items = []
        self.desktop_total = len(items)
        self.real_count = 0
        self.padded = 0
        self.skipped = 0
        self.ball_info = ''
        self.blocked_by = None
        self.last_blocked = None
        self.credit_links = []
        self.credit_pressed = None
        self.credit_was_down = True
        self.link_requests = queue.SimpleQueue()
        self.round_actions = queue.SimpleQueue()
        self.round_actions_key = None
        self.round_action_hover = None
        self.round_action_pressed = None
        self.round_action_was_down = True
        self.luma_map = None
        # Set from the UI thread, applied by the animation thread inside draw().
        self.want_hidden = False
        self.hidden = False
        self.want_felt = True
        self.felt_visible = True
        self.aim_visible = True
        self.table = None
        self.windows = []
        self.surfaces = {}
        self.sources = []
        self.templates = []
        self.anchors = []
        self.drawn = []
        self.poses = []
        self.transition = None
        self.restart_requested = threading.Event()
        self.mode_requests = queue.SimpleQueue()
        self.spin_requests = queue.SimpleQueue()
        self.nickname_requests = queue.SimpleQueue()
        self.profile_requests = queue.SimpleQueue()
        self.bubble_requests = queue.SimpleQueue()
        self.sticker_bubble_requests = queue.SimpleQueue()
        self.lan_requests = queue.SimpleQueue()
        self.lan_events = queue.SimpleQueue()
        self.chat_events = queue.SimpleQueue()
        self.lan_session = None
        self.last_lan_sync = 0.0
        self.last_lan_state_sig = None
        self.last_lan_shot_sent = -1
        self.last_lan_aim_sig = None
        self.last_guest_aim_sync = 0.0
        self.last_guest_aim_key = None
        self.pointer = TablePointer()
        self.input_suspended = False
        self.input_pause_owned = False
        self.table_windows = {}
        self.guide_enabled = True
        self.guide_key = None
        self.guide_drawn = 0.0
        self.cue_key = None
        self.charge_key = None
        self.placement_key = None
        self.turn_banner_key = None
        self.use_external_hud = True
        self.danmaku_items = []
        self.danmaku_visible = False
        self.danmaku_drawn = 0.0
        self.bubbles = {'left': None, 'bottom': None}
        self.bubble_visible = {'left': False, 'bottom': False}
        self.bubble_drawn = {'left': 0.0, 'bottom': 0.0}
        self.bubble_anchors_screen = {}
        self.text_input_focused = False
        self._spin_key_prev = {}
        self.spin_toast_until = 0.0
        self.spin_toast_key = None
        self.spin_toast_visible = False
        self.placement_frames = {}
        self.white_frame = None
        self.white_texture = None
        self.white_requests = queue.SimpleQueue()
        self.white_position = None
        self.parent, self.listview = desktop_listview()
        self.geometry = desktop.get_geometry()
        self.monitor_state = monitors()
        self.monitor_checked = 0.0
        self.fonts = []
        list_origin = win32gui.ClientToScreen(self.listview, (0, 0))
        parent_origin = win32gui.ClientToScreen(self.parent, (0, 0))
        self.log_environment(list_origin, parent_origin)
        chosen = self.choose_icons(items)
        self.real_count = len(chosen)
        self.items = [items[index] for index, _ in chosen]
        self.rects = [[map_rect(rect, list_origin, parent_origin) for rect in pair] for _, pair in chosen]
        primary = next(m for m in self.monitor_state if m[4])
        self.primary_screen = primary[1]
        self.primary_work = primary[2]
        self.primary_bounds = map_rect(primary[2], (0, 0), parent_origin)
        self.charge_font = _load_font(max(12, round(14 * primary[3] / 96)))
        left, top, right, bottom = win32gui.GetClientRect(self.parent)
        x0, y0, x1, y1 = self.primary_bounds
        if not (left <= x0 < x1 <= right and top <= y0 < y1 <= bottom):
            raise RuntimeError('桌面绘制窗口未覆盖主屏幕，已保留原桌面图标。')
        self.empty_frame = Image.new('RGBA', (1, 1))
        for icon, _ in self.rects:
            center = (round((icon[0] + icon[2]) / 2), round((icon[1] + icon[3]) / 2))
            screen = win32gui.ClientToScreen(self.parent, center)
            monitor = win32api.MonitorFromPoint(screen, win32con.MONITOR_DEFAULTTONEAREST)
            info = win32api.GetMonitorInfo(monitor)
            dpi = next(m[3] for m in self.monitor_state if m[0] == info['Device'])
            self.fonts.append(_load_font(max(9, round(12 * dpi / 96))))
        self.was_visible = win32gui.IsWindowVisible(self.listview)
        if not self.was_visible:
            raise RuntimeError('桌面图标当前已隐藏，请先在桌面菜单中显示图标。')
        self.font = _load_font(max(12, round(12 * window_dpi(self.listview) / 96)))
        self.classname = 'DesktopIconBilliardsOverlay'
        window_class = win32gui.WNDCLASS()
        window_class.hInstance = win32api.GetModuleHandle(None)
        window_class.lpszClassName = self.classname
        window_class.lpfnWndProc = win32gui.DefWindowProc
        try:
            win32gui.RegisterClass(window_class)
        except win32gui.error as exc:
            if exc.winerror != 1410:
                raise

    def choose_icons(self, items):
        """Find desktop icons with readable positions; artwork is checked before choosing balls.

        Returns ``[(shell_index, (icon_rect, label_rect)), ...]`` in desktop order.
        """
        order = priority_order(items)
        chosen, skipped, position = [], [], 0
        while position < len(order):
            batch = order[position:position + MAX_BALLS]
            position += len(batch)
            for index, pair in zip(batch, item_rects(self.listview, batch)):
                if pair is None:
                    skipped.append(index)
                else:
                    chosen.append((index, pair))
        self.skipped = len(skipped)
        diag.log(f'icons: shell={len(items)} listview={listview_count(self.listview)} '
                 f'chosen={len(chosen)} unreadable={skipped[:20]}')
        if not chosen:
            raise RuntimeError('没有获取到图标。请确认桌面上有可用图标，且桌面图标已显示。')
        chosen.sort(key=lambda row: row[0])
        return chosen

    def log_environment(self, list_origin, parent_origin):
        """Record the display and Explorer facts that multi-monitor bugs depend on."""
        try:
            user32 = ctypes.windll.user32
            user32.GetWindowDpiAwarenessContext.argtypes = [W.HWND]
            user32.GetWindowDpiAwarenessContext.restype = ctypes.c_void_p
            user32.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
            user32.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int

            def describe(name, hwnd, origin):
                awareness = user32.GetAwarenessFromDpiAwarenessContext(user32.GetWindowDpiAwarenessContext(hwnd))
                return (f'{name}: hwnd={hwnd} class={win32gui.GetClassName(hwnd)} visible={win32gui.IsWindowVisible(hwnd)} '
                        f'client={win32gui.GetClientRect(hwnd)} window={win32gui.GetWindowRect(hwnd)} '
                        f'screen-origin={origin} dpi-awareness(0=unaware,1=system,2=per-monitor)={awareness}')

            lines = [f'windows: {platform.platform()}',
                     f'virtual screen / monitors: {self.geometry}']
            lines += [f'monitor device={m[0]} rect={m[1]} work={m[2]} dpi={m[3]} primary={m[4]}'
                      for m in self.monitor_state]
            lines += [describe('desktop parent', self.parent, parent_origin),
                      describe('desktop listview', self.listview, list_origin),
                      f'swapped mouse buttons: {bool(win32api.GetSystemMetrics(SM_SWAPBUTTON))}']
            diag.log(*lines)
        except Exception as exc:  # diagnostics only
            diag.log(f'environment logging failed: {exc!r}')

    # -- preparation -------------------------------------------------------
    def prepare(self):
        # Run in a worker: thumbnail extraction can access disk / Shell extensions.
        comtypes.CoInitialize()
        try:
            self.load_icon_sources()
            self.build_templates()
            screens = [monitor[1] for monitor in self.monitor_state]
            desktop_bounds = (min(rect[0] for rect in screens), min(rect[1] for rect in screens),
                              max(rect[2] for rect in screens), max(rect[3] for rect in screens))
            wallpaper = primary_wallpaper(self.primary_screen, desktop_bounds)
            if wallpaper is not None:
                wallpaper = wallpaper.crop(map_rect(self.primary_work, (0, 0), self.primary_screen[:2]))
                # Coarse brightness map: the aim guide picks a palette that contrasts with it.
                self.luma_map = wallpaper.convert('L').resize(
                    (max(1, wallpaper.width // LUMA_CELL), max(1, wallpaper.height // LUMA_CELL)),
                    Image.Resampling.BOX)
            credit = CREDIT
            self.rail_frame = table_art(self.table, wallpaper, credit)
            self.credit_links = []
            icon_sizes = sorted(min(icon[2] - icon[0], icon[3] - icon[1]) for icon, _ in self.rects)
            icon_size = icon_sizes[len(icon_sizes) // 2]
            recycle_bin = artwork('::{645FF040-5081-101B-9F08-00AA002F954E}', icon_size)
            recycle_bin.thumbnail((icon_size, icon_size), Image.Resampling.LANCZOS)
            self.pocket_frame = pocket_art(self.table, recycle_bin)
        finally:
            comtypes.CoUninitialize()

    def load_icon_sources(self):
        """Skip unreadable artwork, then clone only usable icons to the minimum count."""
        import pywintypes

        loaded = []
        for index in priority_order(self.items):
            item = self.items[index]
            icon, _ = self.rects[index]
            size = min(icon[2] - icon[0], icon[3] - icon[1])
            source = None
            for requested in dict.fromkeys((max(128, size), size)):
                try:
                    candidate = artwork(item['id'], requested)
                    candidate.thumbnail((requested, requested), Image.Resampling.LANCZOS)
                    if not candidate.getchannel('A').getbbox():
                        raise ValueError('empty icon artwork')
                    source = candidate
                    break
                except (OSError, ValueError, pywintypes.com_error, comtypes.COMError) as error:
                    diag.log(f'icon artwork attempt failed: index={index} size={requested} '
                             f'error={type(error).__name__} '
                             f'code={getattr(error, "hresult", getattr(error, "winerror", None))}')
            if source is None:
                self.skipped += 1
                continue
            loaded.append((index, source))
            if len(loaded) == MAX_BALLS:
                break
        if not loaded:
            raise RuntimeError('没有获取到图标。请确认桌面上有可用图标，且桌面图标已显示。')
        loaded.sort(key=lambda row: row[0])
        self.items = [self.items[index] for index, _ in loaded]
        self.rects = [self.rects[index] for index, _ in loaded]
        self.fonts = [self.fonts[index] for index, _ in loaded]
        self.sources = [source for _, source in loaded]
        self.real_count = len(loaded)
        extra = fill_sources(self.real_count)
        for index in extra:
            self.items.append(dict(self.items[index]))
            self.rects.append(self.rects[index])
            self.fonts.append(self.fonts[index])
            self.sources.append(self.sources[index].copy())
        self.padded = len(extra)
        self.ball_info = ball_summary(self.desktop_total, self.real_count, self.padded)
        diag.log(f'balls: {self.ball_info}; unreadable={self.skipped}')

    def build_templates(self):
        """Build label canvases and the resting pose each icon starts from."""
        self.frame_cache = OrderedDict()
        self.frame_cache_bytes = 0
        desktop_sizes = []
        for index, (source, (icon, label)) in enumerate(zip(self.sources, self.rects)):
            desktop_source = source.copy()
            desktop_source.thumbnail((icon[2] - icon[0], icon[3] - icon[1]), Image.Resampling.LANCZOS)
            left = min(icon[0], label[0]) - 40
            top = icon[1] - 48
            frame = Image.new('RGBA', (max(icon[2], label[2]) - left + 40, max(icon[3], label[3]) - top + 12))
            font = self.fonts[index] if index < len(self.fonts) else self.font
            text = self.items[index]['name']
            draw = ImageDraw.Draw(frame)
            max_width = max(20, label[2] - label[0])
            lines = []
            line = ''
            for char in text:
                if draw.textlength(line + char, font=font) > max_width and line:
                    lines.append(line)
                    line = ''
                line += char
            if line:
                lines.append(line)
            line_count = max(1, min(2, (label[3] - label[1]) // max(1, font.size + 2)))
            for line_index, line in enumerate(lines[:line_count]):
                if line_index == line_count - 1 and len(lines) > line_count:
                    while line and draw.textlength(line + '…', font=font) > max_width:
                        line = line[:-1]
                    line += '…'
                tx = (label[0] + label[2]) / 2 - left
                ty = label[1] - top + line_index * (font.size + 2)
                draw.text((tx + 1, ty + 1), line, font=font, anchor='mt', fill=(0, 0, 0, 210), stroke_width=1)
                draw.text((tx, ty), line, font=font, anchor='mt', fill='white')
            bounds = source.getchannel('A').getbbox()
            if not bounds:
                raise RuntimeError('系统返回了空图标')
            desktop_bounds = desktop_source.getchannel('A').getbbox()
            if not desktop_bounds:
                raise RuntimeError('系统返回了空图标')
            center = ((icon[0] + icon[2]) / 2 - left - desktop_source.width / 2
                      + (desktop_bounds[0] + desktop_bounds[2]) / 2)
            bottom = icon[3] - top - desktop_source.height + desktop_bounds[3]
            desktop_sizes.append((desktop_bounds[2] - desktop_bounds[0], desktop_bounds[3] - desktop_bounds[1]))
            self.sources[index] = source.crop(bounds)
            self.templates.append(frame)
            self.anchors.append((left, top, center, bottom))
            self.drawn.append(None)
        self.poses = []
        for (width, height), (left, top, center, bottom) in zip(desktop_sizes, self.anchors):
            # Resting pose at the real desktop position, before the rack is built.
            self.poses.append((left + center, top + bottom - height / 2,
                               width, height, 0, 0, 1.0))
        self.table = BilliardsMotion(
            self.primary_bounds,
            [source.size for source in self.sources],
            mode=self.mode,
            player_names=self._default_names_for_mode(self.mode),
        )
        self.intro_sources = self.sources
        self.rebuild_ball_sprites()

    def _default_names_for_mode(self, mode):
        if mode == MODE_8BALL_AI:
            return [self.nickname, '电脑']
        if mode == MODE_8BALL_PVP:
            return [self.nickname, '玩家2']
        if mode == MODE_8BALL_LAN:
            return [self.nickname, '对手']
        return [self.nickname, '对手']

    def rebuild_ball_sprites(self):
        """Build per-ball sprites (classic icons or numbered solid/stripe/8-ball spheres)."""
        self.frame_cache.clear()
        self.frame_cache_bytes = 0
        self.sources = []
        if self.table.is_eight_ball:
            for index, source in enumerate(self.intro_sources):
                num = self.table.ball_numbers[index]
                if num:
                    self.sources.append(eight_ball_art(source, num, self.table.radius))
                else:
                    self.sources.append(self.empty_frame)
        else:
            for source in self.intro_sources:
                ratio = self.table.tile / max(source.size)
                size = (max(1, round(source.width * ratio)), max(1, round(source.height * ratio)))
                self.sources.append(source.resize(size, Image.Resampling.LANCZOS))
        # All icons share the collision radius. Prepare the six immutable layers
        # once so simultaneous impacts never resize the same artwork per ball.
        self.ring_frames = {level: self.ring_layer(level) for level in range(1, RING_LEVELS + 1)}
        self.placement_frames = {
            True: ball_in_hand_art(self.table.white_radius, valid=True),
            False: ball_in_hand_art(self.table.white_radius, valid=False),
        }
        self.white_frame = None
        self.white_position = None
        if 'placement' in self.table_windows:
            win32gui.ShowWindow(self.table_windows['placement'], win32con.SW_HIDE)
        self.placement_key = None
        self.drawn = [None] * len(self.items)

    # -- lifecycle ---------------------------------------------------------
    def show(self, snapshot, journal):
        from .shell import atomic_json

        now = time.perf_counter()
        screen = self.read_pointer(now)
        if screen is None:
            return False  # Keep real icons visible while the input desktop is unavailable.
        try:
            for _ in self.items:
                hwnd = win32gui.CreateWindowEx(
                    WS_EX_LAYERED | 0x20 | WS_EX_NOACTIVATE, self.classname, '', win32con.WS_CHILD,
                    0, 0, 1, 1, self.parent, 0, win32api.GetModuleHandle(None), None)
                self.windows.append(hwnd)
            self.transition = {'elapsed': 0.0, 'origins': [list(pose) for pose in self.poses]}
            self.draw(now, 0.016, screen)
            snapshot['hidden_listview'] = self.listview
            atomic_json(journal, snapshot)
            win32gui.ShowWindow(self.listview, win32con.SW_HIDE)
            for hwnd in self.windows:
                win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
            self.stack_table_windows()
        except Exception:
            self.close()
            raise

    def request_restart(self):
        self.restart_requested.set()

    def request_mode(self, mode):
        self.mode_requests.put(mode)

    def request_spin(self, sx, sy):
        self.spin_requests.put((float(sx), float(sy)))

    def request_nickname(self, name):
        self.nickname_requests.put(str(name).strip()[:16])

    def request_profile(self, name, avatar):
        self.profile_requests.put((str(name).strip()[:16], str(avatar or '')))

    def request_speech_bubble(self, slot: str, sender: str, text: str, *, is_self: bool = True):
        if slot in ('left', 'bottom'):
            self.bubble_requests.put((slot, str(sender), str(text), bool(is_self)))

    def request_sticker_bubble(self, slot: str, sender: str, b64: str, *, is_self: bool = True):
        if slot in ('left', 'bottom') and b64:
            self.sticker_bubble_requests.put((slot, str(sender), str(b64), bool(is_self)))

    def set_bubble_anchors(self, anchors: dict):
        if isinstance(anchors, dict):
            self.bubble_anchors_screen = dict(anchors)

    def request_lan_session(self, session):
        self.lan_requests.put(session)

    def request_white_texture(self, texture):
        self.white_requests.put(texture.copy() if texture is not None else None)

    def set_hidden(self, hidden, now):
        """Hide every game window and show the real icons again (or the reverse), pausing the round."""
        shown = win32con.SW_HIDE if hidden else win32con.SW_SHOWNOACTIVATE
        if hidden:
            for hwnd in [*self.windows, *self.table_windows.values()]:
                win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
            win32gui.ShowWindow(self.listview, win32con.SW_SHOWNA)
            self.table.pause(now)
        else:
            win32gui.ShowWindow(self.listview, win32con.SW_HIDE)
            for hwnd in self.windows:
                win32gui.ShowWindow(hwnd, shown)
            pockets = self.table_windows.get('pockets')
            if pockets and not self.want_felt:
                win32gui.ShowWindow(pockets, shown)
            rail = self.table_windows.get('rail')
            if rail and self.want_felt:
                win32gui.ShowWindow(rail, shown)
            # Forget what each layer last showed so the next frames re-show cue, guide and white ball.
            self.cue_key = self.guide_key = self.charge_key = self.white_position = None
            self.round_actions_key = None
            self.drawn = [None] * len(self.items)
            self.pointer = TablePointer()
            self.stack_table_windows()
            self.table.resume(now)
        self.hidden = hidden
        diag.log(f'game {"hidden" if hidden else "shown again"}')

    def set_felt(self, visible):
        """Show or hide the table frame and wallpaper panel, keeping the wastebaskets; the balls keep rolling on the desktop."""
        rail = self.table_windows.get('rail')
        if rail is None:
            return
        if visible:
            win32gui.ShowWindow(rail, win32con.SW_SHOWNOACTIVATE)
            self.position_layer(rail, win32con.HWND_BOTTOM)
        else:
            win32gui.ShowWindow(rail, win32con.SW_HIDE)
        pockets = self.table_windows.get('pockets')
        if pockets:
            win32gui.ShowWindow(pockets, win32con.SW_HIDE if visible else win32con.SW_SHOWNOACTIVATE)
        self.felt_visible = visible
        self.cue_key = self.guide_key = self.charge_key = None
        for part in ('cue', 'guide', 'charge'):
            if part in self.table_windows:
                win32gui.ShowWindow(self.table_windows[part], win32con.SW_HIDE)

    def hide_transient_layers(self):
        """Explicitly hide transient Win32 overlay layers before resetting their cache keys."""
        for part in ('round_actions', 'placement', 'cue', 'guide', 'charge', 'turn_banner',
                     'bubble_left', 'bubble_bottom', 'spin_toast'):
            hwnd = self.table_windows.get(part)
            if hwnd:
                win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
        self.round_actions_key = None
        self.placement_key = None
        self.cue_key = None
        self.guide_key = None
        self.charge_key = None
        self.turn_banner_key = None
        self.bubble_visible = {'left': False, 'bottom': False}
        self.spin_toast_visible = False
        self.spin_toast_key = None
        self.round_action_hover = None
        self.round_action_pressed = None

    def draw(self, now, dt, screen=None):
        # A lock/UAC/session transition can temporarily deny input-desktop access.
        # Do not query the changing display or advance physics until it returns.
        if screen is None:
            screen = self.read_pointer(now)
        if screen is None:
            return
        if self.desktop.get_geometry() != self.geometry:
            raise RuntimeError('显示器布局变化，已停止台球并恢复桌面')
        if now - self.monitor_checked >= 0.5:
            self.monitor_checked = now
            if monitors() != self.monitor_state:
                raise RuntimeError('屏幕布局或 DPI 缩放变化，已恢复桌面，请重新开始。')
        if self.want_hidden != self.hidden:
            if self.want_hidden and self.transition is not None:
                # Boss key must hide immediately even during the intro rack fly-in animation!
                self.transition = None
                self.drawn = [None] * len(self.items)
            self.set_hidden(self.want_hidden, now)
        if self.hidden:
            return  # the real desktop is showing: draw and simulate nothing
        if self.transition is None and self.want_felt != self.felt_visible:
            self.set_felt(self.want_felt)
        if self.transition is not None:
            self.draw_intro(now, dt)
        else:
            self._apply_pending_requests(now)
            self._pump_lan(now)
            self._poll_spin_keys(now)
            self.update_pointer(now, screen)
            if self.table.mode == MODE_8BALL_LAN and self.table.lan_role == 'guest':
                is_online = bool(getattr(self.lan_session, 'is_online', False))
                self.table.step_guest_effects(dt, online_sim=is_online)
                self._send_guest_aim(now)
            else:
                prev_turn = self.table.rules.current_player if self.table.rules is not None else None
                self.table.step(dt, now)
                new_turn = self.table.rules.current_player if self.table.rules is not None else None
                if prev_turn is not None and new_turn != prev_turn:
                    self.pointer = TablePointer()
                self._broadcast_host_state(now)
            self.draw_balls()
        self.aim_visible = self.felt_visible or bool(win32api.GetAsyncKeyState(win32con.VK_SHIFT) & 0x8000)
        self.draw_table()
        self.draw_turn_banner()
        self.draw_danmaku(dt)
        self.draw_bubbles(now)
        self.draw_spin_toast(now)
        self.draw_ball_in_hand()
        self.draw_guide()
        self.draw_charge()
        self.draw_round_actions()

    def _sync_room_roster(self, session):
        """Reflect room seats, member names, spectator counts, and local seat onto ``self.table``."""
        snap = session.room_snapshot()
        members_map = {m['id']: m['name'] for m in snap['members']}
        seats = snap['seats']
        my_id = snap['my_id']
        p0_name = members_map.get(seats[0], '空位') if seats[0] else '空位'
        p1_name = members_map.get(seats[1], '空位') if seats[1] else '空位'
        if my_id and my_id == seats[0]:
            local_seat = 0
        elif my_id and my_id == seats[1]:
            local_seat = 1
        else:
            local_seat = None
        seated_ids = {cid for cid in seats if cid}
        spectator_count = sum(1 for cid in members_map if cid not in seated_ids)
        self.table.lan_local_player = local_seat
        self.table.lan_match_started = bool(snap['match_started'])
        self.table.lan_member_count = max(1, len(members_map))
        self.table.lan_spectator_count = spectator_count
        self.table.guide_allowed = bool(snap['guide_allowed'])
        self.table.set_player_names(p0=p0_name, p1=p1_name)
        if not snap['match_started'] and self.table.rules is not None:
            role_desc = f'你是 {local_seat + 1} 号位' if local_seat is not None else '你正在观战席'
            if seats[0] and seats[1]:
                hint = '双方已就座，房主点「开始对局」即可开打！' if session.role == 'host' else '双方已就座，等待房主开始对局…'
            else:
                hint = '点顶部房间按钮打开选座大厅（空位可坐下参赛，其余人观战发弹幕）'
            self.table.rules.notice = f'{role_desc} · {hint}'
        if self.table.snapshot_sink is not None:
            self.table.snapshot_sink(self.table.snapshot())

    def show_speech_bubble(self, slot: str, sender: str, text: str, *, is_self: bool = True):
        if slot not in ('left', 'bottom'):
            return
        cleaned = ' '.join((text or '').splitlines()).strip()[:60]
        if not cleaned:
            return
        self.bubbles[slot] = {
            'kind': 'text',
            'sender': (sender or '').strip()[:16],
            'text': cleaned,
            'color': SELF_GREEN if is_self else OPPONENT_YELLOW,
            'started': time.perf_counter(),
        }
        self.bubble_drawn[slot] = 0.0

    def show_sticker_bubble(self, slot: str, sender: str, b64: str, *, is_self: bool = True):
        if slot not in ('left', 'bottom') or not b64:
            return
        try:
            frames, durations = decode_sticker_frames(b64, max_size=110)
        except Exception:
            return
        if not frames:
            return
        sender_clean = (sender or '').strip()[:16]
        color = SELF_GREEN if is_self else OPPONENT_YELLOW
        direction = 'right' if slot == 'left' else 'up'
        shell = sticker_bubble_shell(sender_clean, frames[0].width, frames[0].height, color, direction=direction)
        self.bubbles[slot] = {
            'kind': 'sticker',
            'sender': sender_clean,
            'frames': frames,
            'durations': durations,
            'total_ms': max(1, sum(durations)),
            'last_frame_idx': -1,
            'color': color,
            'shell': shell,
            'cached_hold': {},
            'started': time.perf_counter(),
        }
        self.bubble_drawn[slot] = 0.0

    def add_sticker_danmaku(self, sender: str, b64: str, *, is_self: bool = False):
        if self.table is None or not b64:
            return
        try:
            frames, _ = decode_sticker_frames(b64, max_size=48)
        except Exception:
            return
        if not frames:
            return
        font_size = max(15, min(24, round(self.table.height / 36)))
        color = SELF_GREEN if is_self else DANMAKU_PALETTE[sum(ord(ch) for ch in sender) % len(DANMAKU_PALETTE)]
        sprite = sticker_danmaku_sprite(sender, frames[0], color, font_size)
        lanes = 3
        best_lane = 0
        best_right = float('inf')
        for lane in range(lanes):
            rightmost = max((it['x'] + it['sprite'].width for it in self.danmaku_items if it['lane'] == lane),
                            default=-1e9)
            if rightmost < best_right:
                best_right = rightmost
                best_lane = lane
        start_x = max(float(self.table.width + 16), best_right + 28.0)
        speed = max(125.0, self.table.width * 0.145)
        self.danmaku_items.append({
            'sprite': sprite,
            'lane': best_lane,
            'x': start_x,
            'speed': speed,
        })
        if len(self.danmaku_items) > 36:
            self.danmaku_items = self.danmaku_items[-36:]

    def add_danmaku(self, sender, text, *, is_self=False, is_spectator=True):
        if self.table is None:
            return
        font_size = max(15, min(24, round(self.table.height / 36)))
        if is_self:
            color = SELF_GREEN
        elif not is_spectator:
            color = OPPONENT_YELLOW
        else:
            color = DANMAKU_PALETTE[sum(ord(ch) for ch in sender) % len(DANMAKU_PALETTE)]
        sprite = danmaku_sprite(sender, text, color, font_size, is_spectator=is_spectator)
        lanes = 3
        best_lane = 0
        best_right = float('inf')
        for lane in range(lanes):
            rightmost = max((it['x'] + it['sprite'].width for it in self.danmaku_items if it['lane'] == lane),
                            default=-1e9)
            if rightmost < best_right:
                best_right = rightmost
                best_lane = lane
        start_x = max(float(self.table.width + 16), best_right + 28.0)
        speed = max(125.0, self.table.width * 0.145)
        self.danmaku_items.append({
            'sprite': sprite,
            'lane': best_lane,
            'x': start_x,
            'speed': speed,
        })
        if len(self.danmaku_items) > 36:
            self.danmaku_items = self.danmaku_items[-36:]

    def _apply_pending_requests(self, now):
        while not self.nickname_requests.empty():
            new_name = self.nickname_requests.get_nowait()
            if new_name:
                self.nickname = new_name
                if self.table.mode == MODE_8BALL_LAN and self.lan_session is not None:
                    self.lan_session.set_nickname(self.nickname)
                else:
                    self.table.set_player_names(p0=self.nickname)

        while not self.profile_requests.empty():
            new_name, new_avatar = self.profile_requests.get_nowait()
            if new_name:
                self.nickname = new_name
            if self.table.mode == MODE_8BALL_LAN and self.lan_session is not None:
                self.lan_session.set_profile(name=self.nickname, avatar=new_avatar)
            elif new_name:
                self.table.set_player_names(p0=self.nickname)

        while not self.bubble_requests.empty():
            slot, sender, text, is_self = self.bubble_requests.get_nowait()
            self.show_speech_bubble(slot, sender, text, is_self=is_self)

        while not self.sticker_bubble_requests.empty():
            slot, sender, b64, is_self = self.sticker_bubble_requests.get_nowait()
            self.show_sticker_bubble(slot, sender, b64, is_self=is_self)

        while not self.spin_requests.empty():
            sx, sy = self.spin_requests.get_nowait()
            if self.table.is_local_turn() or self.table.mode != MODE_8BALL_LAN:
                self.table.set_spin(sx, sy)
                self.spin_toast_until = now + 1.8
                self.spin_toast_key = None

        lan_changed = False
        new_session = None
        while not self.lan_requests.empty():
            new_session = self.lan_requests.get_nowait()
            lan_changed = True
        if lan_changed:
            if self.lan_session is not None and self.lan_session is not new_session:
                self.lan_session.close()
            self.lan_session = new_session
            self.danmaku_items.clear()
            self.restart_requested.clear()
            if new_session is not None:
                self.mode = MODE_8BALL_LAN
                snap = new_session.room_snapshot()
                self.table.set_mode(
                    MODE_8BALL_LAN,
                    lan_role=new_session.role,
                    guide_allowed=new_session.guide_allowed,
                    match_started=bool(snap['match_started']),
                )
                self.table.lan_connected = (True if new_session.role == 'host' else new_session.connected)
                self._sync_room_roster(new_session)
                self.rebuild_ball_sprites()
                self.hide_transient_layers()
                self.pointer = TablePointer()
                self.last_lan_sync = 0.0
                self.last_lan_state_sig = None
            elif self.table.mode == MODE_8BALL_LAN:
                self.mode = MODE_8BALL_AI
                self.table.set_mode(MODE_8BALL_AI, player_names=self._default_names_for_mode(MODE_8BALL_AI))
                self.rebuild_ball_sprites()
                self.hide_transient_layers()
                self.pointer = TablePointer()

        mode_changed = False
        while not self.mode_requests.empty():
            self.mode = self.mode_requests.get_nowait()
            mode_changed = True
        if mode_changed:
            if self.lan_session is not None and self.mode != MODE_8BALL_LAN:
                self.lan_session.close()
                self.lan_session = None
            self.danmaku_items.clear()
            self.restart_requested.clear()
            self.table.set_mode(self.mode, player_names=self._default_names_for_mode(self.mode))
            self.rebuild_ball_sprites()
            self.hide_transient_layers()
            self.pointer = TablePointer()
        elif self.restart_requested.is_set():
            self.restart_requested.clear()
            if self.table.mode == MODE_8BALL_LAN and self.table.lan_role == 'guest':
                if self.lan_session is not None and self.lan_session.connected and self.table.lan_local_player is not None:
                    self.lan_session.send({'type': 'restart'})
            else:
                self.table.reset()
                if self.table.mode == MODE_8BALL_LAN and self.lan_session is not None:
                    self.table.lan_connected = True
                    self._sync_room_roster(self.lan_session)
                    if self.table.rules is not None and self.table.lan_match_started:
                        self.table.rules.notice = f'新的一局！{self.table.rules.player_name(0)} 先开球'
                if self.table.is_eight_ball:
                    self.rebuild_ball_sprites()
                else:
                    self.drawn = [None] * len(self.items)
                self.hide_transient_layers()
                self.pointer = TablePointer()
                if self.table.mode == MODE_8BALL_LAN and self.lan_session is not None and self.lan_session.connected:
                    self.lan_session.send(self.table.export_lan_state())
                    self.last_lan_sync = now

    def _pump_lan(self, now):
        session = self.lan_session
        if session is None or self.table.mode != MODE_8BALL_LAN:
            return
        for msg in session.drain():
            kind = msg.get('type')
            if kind == 'danmaku':
                sender = str(msg.get('sender') or '观战')
                text = str(msg.get('text') or '').strip()
                if text:
                    is_self = (msg.get('sender_id') == session.client_id)
                    is_spec = bool(msg.get('spectator', True))
                    seat = msg.get('seat')
                    self.chat_events.put({
                        'kind': 'text',
                        'sender': sender,
                        'avatar': msg.get('avatar') or '',
                        'text': text,
                        'is_self': is_self,
                        'spectator': is_spec,
                        'seat': seat,
                        'ts': time.time(),
                    })
                    if not is_spec and seat in (0, 1):
                        local_seat = self.table.lan_local_player
                        if local_seat in (0, 1):
                            slot = 'bottom' if seat == local_seat else 'left'
                        else:
                            # Spectator view: Seat 0 is on the left, Seat 1 is on the bottom.
                            slot = 'left' if seat == 0 else 'bottom'
                        self.show_speech_bubble(slot, sender, text, is_self=is_self)
                    else:
                        self.add_danmaku(sender, text, is_self=is_self, is_spectator=True)
                continue

            if kind == 'sticker':
                sender = str(msg.get('sender') or '玩家')
                b64 = str(msg.get('b64') or '')
                sid = str(msg.get('sticker_id') or '')
                fmt = str(msg.get('fmt') or 'png')
                if b64 and sid:
                    is_self = (msg.get('sender_id') == session.client_id)
                    is_spec = bool(msg.get('spectator', True))
                    seat = msg.get('seat')
                    self.chat_events.put({
                        'kind': 'sticker',
                        'sender': sender,
                        'avatar': msg.get('avatar') or '',
                        'sticker_id': sid,
                        'fmt': fmt,
                        'b64': b64,
                        'is_self': is_self,
                        'spectator': is_spec,
                        'seat': seat,
                        'ts': time.time(),
                    })
                    if not is_spec and seat in (0, 1):
                        local_seat = self.table.lan_local_player
                        if local_seat in (0, 1):
                            slot = 'bottom' if seat == local_seat else 'left'
                        else:
                            slot = 'left' if seat == 0 else 'bottom'
                        self.show_sticker_bubble(slot, sender, b64, is_self=is_self)
                    else:
                        self.add_sticker_danmaku(sender, b64, is_self=is_self)
                continue

            if kind == 'gift':
                gift = str(msg.get('gift') or '')
                target_seat = msg.get('target_seat')
                if gift in ('flower', 'egg') and target_seat in (0, 1):
                    self.chat_events.put({
                        'kind': 'gift',
                        'sender': str(msg.get('sender') or '玩家'),
                        'avatar': msg.get('avatar') or '',
                        'target_seat': int(target_seat),
                        'target_name': str(msg.get('target_name') or f'{int(target_seat) + 1}号位'),
                        'gift': gift,
                        'is_self': (msg.get('sender_id') == session.client_id),
                        'spectator': False,
                        'ts': time.time(),
                    })
                continue

            if session.role == 'host':
                snap = session.room_snapshot()
                seats = snap['seats']
                if kind == 'room_update':
                    self.table.lan_connected = True
                    self._sync_room_roster(session)
                    if session.connected:
                        session.send(self.table.export_lan_state())
                        self.last_lan_sync = now
                elif kind == '_connected':
                    self.table.lan_connected = True
                    self._sync_room_roster(session)
                    session.send(self.table.export_lan_state())
                    self.last_lan_sync = now
                    self.lan_events.put(('connected', msg.get('addr')))
                elif kind == '_start_match':
                    self.table.lan_connected = True
                    self._sync_room_roster(session)
                    self.table.reset()
                    self.table.lan_connected = True
                    self._sync_room_roster(session)
                    if self.table.rules is not None:
                        self.table.rules.notice = f'对局开始！{self.table.rules.player_name(0)} 先开球'
                    self.rebuild_ball_sprites()
                    self.hide_transient_layers()
                    self.pointer = TablePointer()
                    session.send(self.table.export_lan_state())
                    self.last_lan_sync = now
                elif kind == '_return_lobby':
                    self._sync_room_roster(session)
                    self.hide_transient_layers()
                    self.pointer = TablePointer()
                    if session.connected:
                        session.send(self.table.export_lan_state())
                        self.last_lan_sync = now
                elif kind == '_peer_left':
                    self._sync_room_roster(session)
                    if msg.get('was_seated') and self.table.rules is not None:
                        self.table.rules.notice = f'{msg.get("name", "玩家")} 离开座位，已返回选座大厅'
                    if session.connected:
                        session.send(self.table.export_lan_state())
                        self.last_lan_sync = now
                elif kind in ('aim', 'shoot', 'place_white', 'restart'):
                    sender_cid = msg.get('_from')
                    if sender_cid not in seats:
                        continue
                    seat_idx = seats.index(sender_cid)
                    if kind == 'aim':
                        self.table.apply_remote_aim(
                            float(msg.get('dx', 1.0)),
                            float(msg.get('dy', 0.0)),
                            float(msg.get('charge', 0.0)),
                            msg.get('spin'),
                            player_index=seat_idx,
                        )
                    elif kind == 'shoot':
                        self.table.apply_remote_shoot(
                            float(msg.get('dx', 1.0)),
                            float(msg.get('dy', 0.0)),
                            float(msg.get('power', 0.3)),
                            msg.get('spin'),
                            now,
                            player_index=seat_idx,
                        )
                    elif kind == 'place_white':
                        self.table.apply_remote_place_white(
                            float(msg.get('nx', 0.2)),
                            float(msg.get('ny', 0.5)),
                            player_index=seat_idx,
                        )
                    elif kind == 'restart' and self.table.lan_match_started:
                        self.table.reset()
                        self.table.lan_connected = True
                        self._sync_room_roster(session)
                        if self.table.rules is not None:
                            self.table.rules.notice = f'{self.table.rules.player_name(seat_idx)} 发起重开！{self.table.rules.player_name(0)} 先开球'
                        self.rebuild_ball_sprites()
                        self.hide_transient_layers()
                        self.pointer = TablePointer()
                        session.send(self.table.export_lan_state())
                        self.last_lan_sync = now
            else:
                latest_state = None
                if kind == 'welcome':
                    self.table.lan_connected = True
                    self.table.guide_allowed = bool(msg.get('guide_allowed', True))
                    self.lan_events.put(('welcome', msg))
                elif kind == 'room_update':
                    self.table.lan_connected = True
                    self._sync_room_roster(session)
                elif kind == 'shot_start':
                    self._pending_guest_shot = msg
                    self._pending_guest_state = None
                elif kind == 'aim_sync':
                    self.table.apply_lan_aim_sync(msg)
                elif kind == 'state':
                    latest_state = msg
                elif kind in ('_disconnected', 'bye', 'busy'):
                    self.table.lan_connected = False
                    reason = str(msg.get('reason') or session.disconnect_reason or '与房主的连接已断开')
                    if self.table.rules is not None:
                        self.table.rules.notice = reason
                    self.lan_events.put(('disconnected', reason))
                if latest_state is not None:
                    self._pending_guest_state = latest_state
        is_online = bool(getattr(session, 'is_online', False))
        if session.role == 'guest' and getattr(self, '_pending_guest_shot', None) is not None:
            shot_msg = self._pending_guest_shot
            self._pending_guest_shot = None
            self.table.lan_connected = True
            incoming_shots = shot_msg.get('shots')
            already_predicted = (
                is_online
                and self.table._guest_sim_active
                and incoming_shots is not None
                and int(incoming_shots) == self.table._guest_sim_shots
            )
            if not already_predicted:
                snap = shot_msg.get('snap')
                if isinstance(snap, dict):
                    rack_changed = self.table.apply_lan_state(snap, online_sim=is_online, force=True)
                    if rack_changed:
                        self.rebuild_ball_sprites()
                        self.hide_transient_layers()
                        self.pointer = TablePointer()
                if is_online:
                    self.table.start_guest_shot(
                        float(shot_msg.get('dx', 1.0)),
                        float(shot_msg.get('dy', 0.0)),
                        float(shot_msg.get('power', 0.3)),
                        shot_msg.get('spin'),
                        shots=incoming_shots,
                        is_host_space=True,
                    )
        if session.role == 'guest' and getattr(self, '_pending_guest_state', None) is not None:
            msg = self._pending_guest_state
            self._pending_guest_state = None
            self.table.lan_connected = True
            prev_turn = self.table.rules.current_player if self.table.rules is not None else None
            rack_changed = self.table.apply_lan_state(msg, online_sim=is_online)
            new_turn = self.table.rules.current_player if self.table.rules is not None else None
            if rack_changed:
                self.rebuild_ball_sprites()
                self.hide_transient_layers()
                self.pointer = TablePointer()
            elif prev_turn is not None and new_turn != prev_turn:
                self.pointer = TablePointer()

    def _broadcast_host_state(self, now):
        session = self.lan_session
        if session is None or session.role != 'host' or not session.connected:
            return
        rules = self.table.rules
        sig = (self.table.round_serial, self.table.state,
               rules.current_player if rules else 0, self.table.shots)
        is_online = bool(getattr(session, 'is_online', False))

        if is_online:
            # 1) Reliable shot_start event: Guest simulates the full shot locally at 60 FPS!
            shot_info = getattr(self.table, 'last_shot_info', None)
            shot_key = (self.table.round_serial, shot_info[5]) if shot_info is not None else None
            if (
                self.table.state == 'stroke'
                and shot_info is not None
                and shot_key != self.last_lan_shot_sent
            ):
                dx, dy, power_norm, sx, sy, shot_num = shot_info
                session.send({
                    'type': 'shot_start',
                    'snap': self.table.export_lan_state(),
                    'dx': float(dx),
                    'dy': float(dy),
                    'power': float(power_norm),
                    'spin': [float(sx), float(sy)],
                    'shots': shot_num,
                })
                self.last_lan_shot_sent = shot_key
                self.last_lan_state_sig = sig
                self.last_lan_sync = now
                return

            # 2) Authoritative transition (e.g. shot settled -> ready/ball_in_hand/finished) sent reliably!
            if sig != self.last_lan_state_sig:
                payload = self.table.export_lan_state()
                if self.table.state not in ('stroke', 'rolling'):
                    payload['_reliable'] = True
                session.send(payload)
                self.last_lan_state_sig = sig
                self.last_lan_sync = now
                self.last_lan_aim_sig = None
                return

            # 3) During rolling: ultra-low 2 Hz safety pulse (avoids public relay rate-limiting!)
            if self.table.state in ('stroke', 'rolling'):
                if now - self.last_lan_sync >= 0.5:
                    session.send(self.table.export_lan_state())
                    self.last_lan_sync = now
                return

            # 4) While aiming / idle: send ultra-lightweight 75-byte aim_sync when cue moves (<= 8 Hz),
            # and full state only when white ball moved or every 3.0s as idle keepalive (97% less traffic!)
            aim_sig = (
                round(self.table.aim[0], 3),
                round(self.table.aim[1], 3),
                round(self.table.charge, 2),
                round(self.table.spin[0], 2),
                round(self.table.spin[1], 2),
            )
            white_sig = (round(self.table.white.x), round(self.table.white.y))
            prev_pair = self.last_lan_aim_sig
            white_moved = (prev_pair is None or prev_pair[1] != white_sig)
            aim_moved = (prev_pair is None or prev_pair[0] != aim_sig)
            if white_moved or (now - self.last_lan_sync >= 3.0):
                session.send(self.table.export_lan_state())
                self.last_lan_aim_sig = (aim_sig, white_sig)
                self.last_lan_sync = now
            elif aim_moved and self.table.state == 'ready' and now - self.last_lan_sync >= 0.125:
                session.send({
                    'type': 'aim_sync',
                    'aim': [round(self.table.aim[0], 4), round(self.table.aim[1], 4)],
                    'charge': round(self.table.charge, 3),
                    'spin': [round(self.table.spin[0], 2), round(self.table.spin[1], 2)],
                })
                self.last_lan_aim_sig = (aim_sig, white_sig)
                self.last_lan_sync = now
            return

        # LAN (same Wi-Fi direct TCP): 60 Hz while balls move, 15 Hz when idle.
        interval = (1 / 60) if self.table.state in ('stroke', 'rolling') else (1 / 15)
        if sig != self.last_lan_state_sig or now - self.last_lan_sync >= interval:
            session.send(self.table.export_lan_state())
            self.last_lan_sync = now
            self.last_lan_state_sig = sig

    def _send_guest_aim(self, now):
        session = self.lan_session
        if session is None or session.role != 'guest' or not session.connected:
            return
        min_gap = 0.125 if getattr(session, 'is_online', False) else 0.04
        if self.table.is_local_turn() and self.table.state == 'ready' and now - self.last_guest_aim_sync >= min_gap:
            key = (
                round(self.table.aim[0], 4),
                round(self.table.aim[1], 4),
                round(self.table.charge, 3),
                round(self.table.spin[0], 2),
                round(self.table.spin[1], 2),
            )
            if key != self.last_guest_aim_key:
                hdx, hdy = self.table.screen_aim_to_host_aim(key[0], key[1])
                session.send({
                    'type': 'aim',
                    'dx': round(hdx, 5),
                    'dy': round(hdy, 5),
                    'charge': key[2],
                    'spin': [key[3], key[4]],
                })
                self.last_guest_aim_key = key
                self.last_guest_aim_sync = now

    def read_pointer(self, now):
        """Suspend only an access-denied cursor read; unrelated failures stay visible."""
        try:
            screen = win32gui.GetCursorPos()
        except win32gui.error as error:
            if error.winerror != 5:
                raise
            if not self.input_suspended:
                self.input_suspended = True
                self.input_pause_owned = self.table.paused_at is None
                if self.input_pause_owned:
                    self.table.pause(now)
                self.pointer = TablePointer()
                self.table.charge = 0.
                self.credit_pressed = None
                self.credit_was_down = True
                self.round_action_pressed = None
                self.round_action_was_down = True
                diag.log('cursor access denied; round paused and pending input cancelled')
            return None
        if self.input_suspended:
            if self.input_pause_owned:
                self.table.resume(now)
            self.input_suspended = self.input_pause_owned = False
            diag.log('cursor access restored; round resumed, waiting for a fresh press')
        return screen

    def update_pointer(self, now, screen=None):
        if screen is None:
            screen = self.read_pointer(now)
            if screen is None:
                return
        x, y = win32gui.ScreenToClient(self.parent, screen)
        left, top, right, bottom = self.table.bounds
        on_desktop = False
        blocked = None
        if left <= x <= right and top <= y <= bottom:
            hwnd = win32gui.WindowFromPoint(screen)
            top_window = win32gui.GetAncestor(hwnd, win32con.GA_ROOT) if hwnd else 0
            if top_window:
                name = win32gui.GetClassName(top_window)
                on_desktop = name in ('Progman', 'WorkerW')
                if not on_desktop and win32process.GetWindowThreadProcessId(top_window)[1] != os.getpid():
                    title = win32gui.GetWindowText(top_window)[:30]
                    blocked = (title or name, name)  # the player sees the title, the log keeps the class
        self.blocked_by = blocked[0] if blocked else None
        if blocked != self.last_blocked:
            self.last_blocked = blocked
            if blocked:
                diag.log(f'mouse over the table is blocked by another window: {blocked[0]} (class {blocked[1]})')
        # GetAsyncKeyState reports the physical buttons; with swapped buttons the player's
        # primary (logical left) button is the physical right one.
        button = win32con.VK_RBUTTON if win32api.GetSystemMetrics(SM_SWAPBUTTON) else win32con.VK_LBUTTON
        down = bool(win32api.GetAsyncKeyState(button) & 0x8000)
        if any(l <= x < r and t <= y < b for (l, t, r, b), _ in self.credit_links):
            hwnd = win32gui.WindowFromPoint(screen)
            root = win32gui.GetAncestor(hwnd, win32con.GA_ROOT) if hwnd else 0
            over_credit = bool(root and win32gui.GetClassName(root) in ('Progman', 'WorkerW'))
        else:
            over_credit = False
        self.update_credit_pointer(x, y, down, over_credit)
        self.update_round_action_pointer(x, y, down, on_desktop)
        sender = self.lan_session.send if (self.lan_session is not None and self.lan_session.connected) else None
        is_online = bool(getattr(self.lan_session, 'is_online', False))
        self.pointer.update(self.table, now, x, y, down, on_desktop, lan_sender=sender, online_sim=is_online)

    def update_round_action_pointer(self, x, y, down, on_desktop):
        serial = self.table.round_serial
        target = None
        if self.table.state == 'finished' and on_desktop:
            _, rows = round_actions_layout(self.table)
            target = next((action for action, _, (l, t, r, b) in rows if l <= x < r and t <= y < b), None)
        self.round_action_hover = target
        if down and not self.round_action_was_down:
            self.round_action_pressed = (serial, target) if target else None
        elif not down and self.round_action_was_down:
            if target and self.round_action_pressed == (serial, target):
                self.round_actions.put((serial, target))
            self.round_action_pressed = None
        if not target:
            self.round_action_pressed = None
        self.round_action_was_down = down

    def update_credit_pointer(self, x, y, down, on_desktop):
        target = next((url for (l, t, r, b), url in self.credit_links
                       if l <= x < r and t <= y < b), None) if self.felt_visible and on_desktop else None
        if down and not self.credit_was_down:
            self.credit_pressed = target
        elif not down and self.credit_was_down:
            if target and target == self.credit_pressed:
                self.link_requests.put(target)
            self.credit_pressed = None
        if not target:
            self.credit_pressed = None
        self.credit_was_down = down

    # -- drawing -----------------------------------------------------------
    def draw_intro(self, now, dt):
        """Fly the real icons from their desktop positions into the rack."""
        transition = self.transition
        transition['elapsed'] += max(0, min(0.05, dt))
        for index, (hwnd, origin) in enumerate(zip(self.windows, transition['origins'])):
            if index + 1 in self.table.inactive_indices:
                # Extra desktop icons beyond 15 fade out in place during 8-ball intro.
                t = max(0, min(1, transition['elapsed'] / (INTRO_DURATION * .45)))
                fade_alpha = round(255 * (1 - t))
                if fade_alpha <= 2:
                    self.present(hwnd, self.empty_frame, round(origin[0]), round(origin[1]))
                    continue
                cx, cy, width, height, _angle, _shift, _label = origin
                width = max(1, round(width))
                height = max(1, round(height))
                picture = self.intro_sources[index].resize((width, height), Image.Resampling.BICUBIC)
                picture.putalpha(picture.getchannel('A').point([v * fade_alpha // 255 for v in range(256)]))
                self.present(hwnd, picture, round(cx - picture.width / 2), round(cy - picture.height / 2))
                continue
            target = self.table.poses[index]
            t = max(0, min(1, (transition['elapsed'] - (index % 7) * INTRO_STAGGER) / INTRO_DURATION))
            ease = t * t * t * (10 + t * (-15 + 6 * t))
            values = [start + (end - start) * ease for start, end in zip(origin, target)]
            dx = target[0] - origin[0]
            dy = target[1] - origin[1]
            distance = max(1, math.hypot(dx, dy))
            arc = math.sin(math.pi * t) ** 2 * min(65, distance * 0.10) * (1 if index % 2 else -1)
            values[0] -= dy / distance * arc
            values[1] += dx / distance * arc
            self.poses[index] = tuple(values)
            cx, cy, width, height, angle, _shift, label = values
            width = max(1, round(width))
            height = max(1, round(height))
            template = self.templates[index]
            source = self.intro_sources[index]
            left, top, center, bottom = self.anchors[index]
            sprite_extent = math.ceil(math.hypot(width, height)) + 4
            frame = Image.new('RGBA', (max(math.ceil(template.width * 2), sprite_extent),
                                       max(math.ceil(template.height * 2), sprite_extent)))
            mx, my = frame.width // 2, frame.height // 2
            if label > 0:
                labels = template.copy()
                labels.putalpha(labels.getchannel('A').point(lambda value: round(value * label)))
                frame.alpha_composite(labels, (round(mx - center), round(my - bottom + height / 2)))
            picture = source.resize((width, height), Image.Resampling.BICUBIC)
            picture = picture.rotate(angle, Image.Resampling.BICUBIC, expand=True)
            frame.alpha_composite(picture, (round(mx - picture.width / 2), round(my - picture.height / 2)))
            self.present(hwnd, frame, round(cx - mx), round(cy - my))
        if transition['elapsed'] >= INTRO_DURATION + 6 * INTRO_STAGGER:
            self.transition = None
            self.drawn = [None] * len(self.items)

    def draw_balls(self):
        for index, (hwnd, values) in enumerate(zip(self.windows, self.table.poses)):
            self.poses[index] = values
            cx, cy, width, height, angle, _shift, _label = values
            angle = round(angle)
            alpha = 0 if index + 1 in self.table.sunk else 255
            effect = self.table.exit_visual(index + 1) if not alpha else None
            fade = 0.0
            if effect:
                cx, cy, fade, scale, spin = effect
                width = max(1, round(width * scale))
                height = max(1, round(height * scale))
                angle = round(angle + spin)
                alpha = round(255 * (1 - fade) ** 1.35)
                self.poses[index] = (cx, cy, width, height, angle, 0, 0.0)
            # A faint ring flashes at the collision radius while a ball is being hit.
            impact = self.table.icons[index].impact
            ring = min(RING_LEVELS, math.ceil(impact / MAX_IMPACT * RING_LEVELS)) if alpha == 255 and impact > .012 else 0
            key = ((round(cx), round(cy), width, height, angle, alpha, round(fade * 40), ring)
                   if alpha or effect else (0,))
            if self.drawn[index] == key:
                continue
            frame = self.sprite_frame(self.sources[index], index, width, height, angle, alpha, ring)
            if fade:
                frame = pocket_particles(frame, index, fade)
            self.present(hwnd, frame, round(cx - BALL_CANVAS / 2), round(cy - BALL_CANVAS / 2))
            self.drawn[index] = key

    def sprite_frame(self, source, identity, width, height, angle, alpha=255, ring=0):
        key = (identity, width, height, angle, BALL_CANVAS, alpha, ring)
        if key in self.frame_cache:
            self.frame_cache.move_to_end(key)
            return self.frame_cache[key]
        frame = Image.new('RGBA', (BALL_CANVAS, BALL_CANVAS))
        if alpha:
            picture = source.resize((width, height), Image.Resampling.BICUBIC)
            picture = picture.rotate(angle, Image.Resampling.BICUBIC, expand=True)
            if alpha < 255:
                picture.putalpha(picture.getchannel('A').point([value * alpha // 255 for value in range(256)]))
            if picture.width > BALL_CANVAS or picture.height > BALL_CANVAS:
                cx0 = max(0, (picture.width - BALL_CANVAS) // 2)
                cy0 = max(0, (picture.height - BALL_CANVAS) // 2)
                picture = picture.crop((cx0, cy0, min(picture.width, cx0 + BALL_CANVAS),
                                        min(picture.height, cy0 + BALL_CANVAS)))
            frame.alpha_composite(picture, ((BALL_CANVAS - picture.width) // 2,
                                            (BALL_CANVAS - picture.height) // 2))
            if ring:
                frame.alpha_composite(self.ring_frames[ring])
        self.frame_cache[key] = frame
        self.frame_cache_bytes += BALL_CANVAS * BALL_CANVAS * 4
        while len(self.frame_cache) > 256 or self.frame_cache_bytes > 16 * 1024 * 1024:
            _, old = self.frame_cache.popitem(last=False)
            self.frame_cache_bytes -= old.width * old.height * 4
        return frame

    def ring_layer(self, level):
        """The collision circle of one ball, drawn very faintly (``level`` 1..RING_LEVELS)."""
        scale = 3
        layer = Image.new('RGBA', (BALL_CANVAS * scale, BALL_CANVAS * scale))
        radius = self.table.radius * scale
        centre = BALL_CANVAS * scale / 2
        box = (centre - radius, centre - radius, centre + radius, centre + radius)
        alpha = round(28 + 12 * level)
        draw = ImageDraw.Draw(layer)
        draw.ellipse(box, fill=(190, 255, 232, alpha // 5), outline=(190, 255, 232, alpha), width=2 * scale)
        return layer.resize((BALL_CANVAS, BALL_CANVAS), Image.Resampling.LANCZOS)

    def table_window(self, part):
        hwnd = win32gui.CreateWindowEx(
            WS_EX_LAYERED | 0x20 | WS_EX_NOACTIVATE, self.classname, '', win32con.WS_CHILD,
            0, 0, 1, 1, self.parent, 0, win32api.GetModuleHandle(None), None)
        self.table_windows[part] = hwnd
        return hwnd

    @staticmethod
    def position_layer(hwnd, after, flags=0):
        win32gui.SetWindowPos(hwnd, after, 0, 0, 0, 0,
                              win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE | flags)

    def stack_table_windows(self):
        """Keep the wallpaper behind the icons and the shot controls above them."""
        self.position_layer(self.table_windows['guide'], win32con.HWND_BOTTOM)
        self.position_layer(self.table_windows['pockets'], win32con.HWND_BOTTOM)
        self.position_layer(self.table_windows['rail'], win32con.HWND_BOTTOM)
        for part in ('white', 'placement', 'cue', 'charge', 'turn_banner', 'danmaku',
                     'bubble_left', 'bubble_bottom', 'spin_toast', 'round_actions'):
            if part in self.table_windows:
                self.position_layer(self.table_windows[part], win32con.HWND_TOP)

    def draw_table(self):
        table = self.table
        if 'rail' not in self.table_windows:
            hwnd = self.table_window('rail')
            self.present(hwnd, *self.rail_frame)
            self.rail_frame = None
            self.position_layer(hwnd, win32con.HWND_BOTTOM, win32con.SWP_SHOWWINDOW)
            pockets = self.table_window('pockets')
            self.present(pockets, *self.pocket_frame)
            self.pocket_frame = None
            self.position_layer(pockets, win32con.HWND_BOTTOM)
            self.position_layer(hwnd, win32con.HWND_BOTTOM)
            self.table_window('guide')
        white = table.white
        while not self.white_requests.empty():
            self.white_texture = self.white_requests.get_nowait()
            self.white_frame = None
        if 'white' not in self.table_windows:
            self.table_window('white')
        if self.white_frame is None:
            self.white_frame = white_art(white.radius, shaded=True, texture=self.white_texture)
            self.white_position = None
        hwnd = self.table_windows['white']
        if table.white_sunk:
            if self.white_position is not None:
                win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
            self.white_position = None
        else:
            position = (round(white.x - self.white_frame.width / 2), round(white.y - self.white_frame.height / 2))
            if self.white_position != position:
                self.present(hwnd, self.white_frame, *position)
                if self.white_position is None:
                    self.position_layer(hwnd, win32con.HWND_TOP,
                                        win32con.SWP_SHOWWINDOW | win32con.SWP_NOZORDER)
                self.white_position = position
        cue = (table.cue() if (self.aim_visible and (table.mode != MODE_8BALL_LAN or table.lan_match_started))
               else None)
        if cue is None:
            if self.cue_key is not None:
                win32gui.ShowWindow(self.table_windows['cue'], win32con.SW_HIDE)
                self.cue_key = None
            return
        if table.is_eight_ball:
            if table.mode == MODE_8BALL_PVP and table.rules is not None:
                cue_owner = 'self' if table.rules.current_player == 0 else 'opponent'
            else:
                cue_owner = 'self' if table.is_local_turn() else 'opponent'
        else:
            cue_owner = 'default'
        key = (cue_owner, *(round(value) for point in cue for value in point))
        if key == self.cue_key:
            return
        hwnd = self.table_windows.get('cue') or self.table_window('cue')
        self.present(hwnd, *cue_art(cue, thickness=1.65, owner=cue_owner))
        if self.cue_key is None:
            self.position_layer(hwnd, win32con.HWND_TOP,
                                win32con.SWP_SHOWWINDOW | win32con.SWP_NOZORDER)
        self.cue_key = key

    def draw_turn_banner(self):
        table = self.table
        show = (
            not self.use_external_hud
            and self.transition is None
            and self.felt_visible
            and table.is_eight_ball
            and table.rules is not None
        )
        if not show:
            if self.turn_banner_key is not None and 'turn_banner' in self.table_windows:
                win32gui.ShowWindow(self.table_windows['turn_banner'], win32con.SW_HIDE)
                self.turn_banner_key = None
            return
        rules = table.rules
        is_lan = table.mode == MODE_8BALL_LAN
        spectating = is_lan and table.local_player is None
        local_idx = (table.local_player if table.local_player is not None else 0) if is_lan else 0
        opp_idx = 1 - local_idx
        self_name = rules.player_name(local_idx)
        opp_name = rules.player_name(opp_idx)
        is_self_turn = (rules.current_player == local_idx)
        waiting_text = ''
        tag_text = ''
        if table.state == 'finished' and rules.winner is not None:
            is_self_turn = (rules.winner == local_idx)
            winner_name = self_name if is_self_turn else opp_name
            waiting_text = f'{winner_name} 获胜！'
        elif is_lan and not table.lan_connected:
            is_self_turn = True
            waiting_text = '联机已断开'
        elif is_lan and not table.lan_match_started:
            is_self_turn = True
            waiting_text = '房间选座中（点「局域网」选座/开局）'
        else:
            alive = table.alive_ball_numbers()
            target = rules.target_group_for(rules.current_player, alive)
            tag_text = '攻打黑8' if target == 'eight' else group_label(target)
            if table.state == 'ball_in_hand':
                tag_text = f'{tag_text} · 自由球'
        spec_count = table.lan_spectator_count if is_lan else 0
        key = (self_name, opp_name, is_self_turn, tag_text, waiting_text, spectating, spec_count)
        if key == self.turn_banner_key:
            return
        hwnd = self.table_windows.get('turn_banner') or self.table_window('turn_banner')
        self.present(hwnd, *turn_banner_art(
            table, self_name, opp_name, is_self_turn, tag_text, waiting_text,
            spectating=spectating, spectator_count=spec_count,
        ))
        if self.turn_banner_key is None:
            self.position_layer(hwnd, win32con.HWND_TOP, win32con.SWP_SHOWWINDOW)
        self.turn_banner_key = key

    def draw_danmaku(self, dt):
        if self.danmaku_items:
            step_dt = max(0.0, min(0.05, dt))
            alive = []
            for item in self.danmaku_items:
                item['x'] -= item['speed'] * step_dt
                if item['x'] + item['sprite'].width > -12:
                    alive.append(item)
            self.danmaku_items = alive
        if not self.danmaku_items or self.transition is not None or self.hidden:
            if self.danmaku_visible and 'danmaku' in self.table_windows:
                win32gui.ShowWindow(self.table_windows['danmaku'], win32con.SW_HIDE)
                self.danmaku_visible = False
            return
        now = time.perf_counter()
        if self.danmaku_visible and now - self.danmaku_drawn < 1 / 45:
            return
        lane_height = max(32, min(44, round(self.table.height / 20)))
        strip = danmaku_strip_art(self.table.width, lane_height, 3, self.danmaku_items)
        hwnd = self.table_windows.get('danmaku') or self.table_window('danmaku')
        left, top, _, _ = self.table.bounds
        self.present(hwnd, strip, round(left), round(top + 8))
        if not self.danmaku_visible:
            self.position_layer(hwnd, win32con.HWND_TOP, win32con.SWP_SHOWWINDOW)
            self.danmaku_visible = True
        self.danmaku_drawn = now

    def draw_bubbles(self, now):
        """Render expanding speech bubbles anchored to the left opponent and bottom self avatars."""
        pop_dur = 0.24
        hold_dur = 5.0
        fade_dur = 0.45
        total_dur = pop_dur + hold_dur + fade_dur
        left_b, top_b, right_b, bottom_b = self.primary_bounds

        for slot in ('left', 'bottom'):
            part = f'bubble_{slot}'
            item = self.bubbles.get(slot)
            if item is None or self.transition is not None or self.hidden or not self.felt_visible:
                if self.bubble_visible[slot] and part in self.table_windows:
                    win32gui.ShowWindow(self.table_windows[part], win32con.SW_HIDE)
                    self.bubble_visible[slot] = False
                continue

            age = now - item['started']
            if age >= total_dur:
                self.bubbles[slot] = None
                if self.bubble_visible[slot] and part in self.table_windows:
                    win32gui.ShowWindow(self.table_windows[part], win32con.SW_HIDE)
                    self.bubble_visible[slot] = False
                continue

            is_gif = (item.get('kind') == 'sticker' and len(item.get('frames', ())) > 1)
            gif_idx = 0
            if is_gif:
                elapsed_ms = int(age * 1000) % item['total_ms']
                acc = 0
                for idx, dur in enumerate(item['durations']):
                    acc += dur
                    if elapsed_ms < acc:
                        gif_idx = idx
                        break

            animating = (age < pop_dur) or (age > pop_dur + hold_dur)
            gif_changed = is_gif and (gif_idx != item.get('last_frame_idx', -1))
            if self.bubble_visible[slot] and not animating and not gif_changed and self.bubble_drawn[slot] > 0:
                continue
            if self.bubble_visible[slot] and animating and not gif_changed and now - self.bubble_drawn[slot] < 1 / 60:
                continue

            if age < pop_dur:
                t = max(0.0, min(1.0, age / pop_dur))
                # Cubic ease-out expansion from avatar toward table center
                sc = 0.22 + 0.78 * (1.0 - (1.0 - t) ** 3)
                alpha_mul = min(1.0, 0.35 + 0.65 * t)
            elif age <= pop_dur + hold_dur:
                sc = 1.0
                alpha_mul = 1.0
            else:
                t = max(0.0, min(1.0, (age - pop_dur - hold_dur) / fade_dur))
                sc = 1.0
                alpha_mul = max(0.0, 1.0 - t)

            direction = 'right' if slot == 'left' else 'up'
            if item.get('kind') == 'sticker':
                item['last_frame_idx'] = gif_idx
                shell = item.get('shell')
                if shell is not None and not animating:
                    cached = item['cached_hold'].get(gif_idx)
                    if cached is None:
                        cached = compose_sticker_bubble(shell, item['frames'][gif_idx], scale_progress=1.0, alpha_mul=1.0)
                        item['cached_hold'][gif_idx] = cached
                    frame, tip_x, tip_y = cached
                elif shell is not None:
                    frame, tip_x, tip_y = compose_sticker_bubble(
                        shell, item['frames'][gif_idx], scale_progress=sc, alpha_mul=alpha_mul,
                    )
                else:
                    frame, tip_x, tip_y = sticker_bubble_art(
                        item['sender'], item['frames'][gif_idx], item['color'],
                        direction=direction, scale_progress=sc, alpha_mul=alpha_mul,
                    )
            else:
                frame, tip_x, tip_y = speech_bubble_art(
                    item['sender'], item['text'], item['color'],
                    direction=direction, scale_progress=sc, alpha_mul=alpha_mul,
                )

            anchor_screen = self.bubble_anchors_screen.get(slot)
            if anchor_screen is not None:
                ax, ay = win32gui.ScreenToClient(self.parent, anchor_screen)
            elif slot == 'left':
                ax = left_b + 122
                ay = top_b + (bottom_b - top_b) // 2
            else:
                ax = left_b + int((right_b - left_b) * 0.22)
                ay = bottom_b - 68

            # Slide slightly outward toward felt center as it pops in
            push = round((1.0 - sc) * 14)
            if slot == 'left':
                ox = ax - tip_x - push
                oy = ay - tip_y
            else:
                ox = ax - tip_x
                oy = ay - tip_y + push

            ox = max(left_b + 4, min(right_b - frame.width - 4, ox))
            oy = max(top_b + 4, min(bottom_b - frame.height - 4, oy))
            hwnd = self.table_windows.get(part) or self.table_window(part)
            self.present(hwnd, frame, ox, oy)
            if not self.bubble_visible[slot]:
                self.position_layer(hwnd, win32con.HWND_TOP, win32con.SWP_SHOWWINDOW)
                self.bubble_visible[slot] = True
            self.bubble_drawn[slot] = now

    def _poll_spin_keys(self, now):
        """Allow arrow keys (Up/Down/Left/Right) to adjust cue hit-point and Space to reset to center."""
        keys = (win32con.VK_UP, win32con.VK_DOWN, win32con.VK_LEFT, win32con.VK_RIGHT, win32con.VK_SPACE)
        states = {vk: bool(win32api.GetAsyncKeyState(vk) & 0x8000) for vk in keys}
        prev = self._spin_key_prev
        self._spin_key_prev = states

        if self.transition is not None or self.hidden or self.text_input_focused:
            return
        if self.table is None or self.table.state not in ('ready', 'ball_in_hand'):
            return
        if self.table.mode == MODE_8BALL_LAN and not self.table.is_local_turn():
            return

        # Only react when desktop or our own app (not a text Entry) has keyboard focus.
        try:
            fg = win32gui.GetForegroundWindow()
            if fg:
                cls = win32gui.GetClassName(fg)
                pid = win32process.GetWindowThreadProcessId(fg)[1]
                if cls not in ('Progman', 'WorkerW') and pid != os.getpid():
                    return
        except win32gui.error:
            return

        sx, sy = self.table.spin
        changed = False
        if states[win32con.VK_SPACE] and not prev.get(win32con.VK_SPACE, False):
            sx, sy = 0.0, 0.0
            changed = True
        else:
            dx = (1 if (states[win32con.VK_RIGHT] and not prev.get(win32con.VK_RIGHT, False)) else 0) - (
                1 if (states[win32con.VK_LEFT] and not prev.get(win32con.VK_LEFT, False)) else 0
            )
            dy = (1 if (states[win32con.VK_UP] and not prev.get(win32con.VK_UP, False)) else 0) - (
                1 if (states[win32con.VK_DOWN] and not prev.get(win32con.VK_DOWN, False)) else 0
            )
            if dx != 0 or dy != 0:
                sx, sy = step_spin(sx, sy, dx, dy)
                changed = True

        if changed:
            self.table.set_spin(sx, sy)
            self.spin_toast_until = now + 1.8
            self.spin_toast_key = None
            if self.table.snapshot_sink is not None:
                self.table.snapshot_sink(self.table.snapshot())

    def draw_spin_toast(self, now):
        """Show a sleek brief mini cue-ball hit-point indicator on the felt whenever spin is adjusted."""
        remaining = self.spin_toast_until - now
        if remaining <= 0 or self.transition is not None or self.hidden or not self.felt_visible:
            if self.spin_toast_visible and 'spin_toast' in self.table_windows:
                win32gui.ShowWindow(self.table_windows['spin_toast'], win32con.SW_HIDE)
                self.spin_toast_visible = False
                self.spin_toast_key = None
            return
        alpha = min(1.0, remaining / 0.35)
        sx, sy = self.table.spin
        key = (round(sx, 2), round(sy, 2), round(alpha * 20))
        if key == self.spin_toast_key:
            return
        frame = spin_toast_art(sx, sy, spin_label(sx, sy), alpha_mul=alpha)
        left, _, right, bottom = self.table.bounds
        # Place cleanly in the bottom-right span between bottom-middle pocket and bottom-right pocket.
        cx = left + self.table.width * 0.74
        ox = round(max(left + 12, min(right - frame.width - 12, cx - frame.width / 2)))
        oy = round(bottom - frame.height - 14)
        hwnd = self.table_windows.get('spin_toast') or self.table_window('spin_toast')
        self.present(hwnd, frame, ox, oy)
        if not self.spin_toast_visible:
            self.position_layer(hwnd, win32con.HWND_TOP, win32con.SWP_SHOWWINDOW)
            self.spin_toast_visible = True
        self.spin_toast_key = key

    def background_luma(self, x, y):
        """Wallpaper brightness (0-255) under a table point, or None without a readable wallpaper."""
        if self.luma_map is None:
            return None
        origin_x, origin_y = self.table.work_area[:2]
        px, py = int((x - origin_x) // LUMA_CELL), int((y - origin_y) // LUMA_CELL)
        width, height = self.luma_map.size
        return self.luma_map.getpixel((px, py)) if 0 <= px < width and 0 <= py < height else None

    def draw_ball_in_hand(self):
        show = (
            self.transition is None
            and self.table.state == 'ball_in_hand'
            and self.table.is_local_turn()
            and self.pointer.over_table
            and self.pointer.cursor is not None
        )
        if not show:
            if self.placement_key is not None and 'placement' in self.table_windows:
                win32gui.ShowWindow(self.table_windows['placement'], win32con.SW_HIDE)
                self.placement_key = None
            return
        cx, cy = self.pointer.cursor
        valid = self.table.can_place_white(cx, cy)
        key = (round(cx), round(cy), valid)
        if key == self.placement_key:
            return
        frame = self.placement_frames.get(valid)
        if frame is None:
            frame = ball_in_hand_art(self.table.white_radius, valid=valid)
            self.placement_frames[valid] = frame
        hwnd = self.table_windows.get('placement') or self.table_window('placement')
        self.present(hwnd, frame, round(cx - frame.width / 2), round(cy - frame.height / 2))
        if self.placement_key is None:
            self.position_layer(hwnd, win32con.HWND_TOP, win32con.SWP_SHOWWINDOW)
        self.placement_key = key

    def draw_guide(self):
        show_guide = (
            self.aim_visible
            and self.guide_enabled
            and self.table.guide_allowed
            and self.transition is None
            and self.table.is_local_turn()
        )
        lines, circles = self.table.aim_preview() if show_guide else ((), ())
        rounded = [(role, (round(x0), round(y0)), (round(x1), round(y1)))
                   for role, (x0, y0), (x1, y1) in lines]
        lines_key = tuple((role, start, end) for role, start, end in rounded if start != end)
        key = (lines_key, tuple((role, (round(x), round(y)), round(radius)) for role, (x, y), radius in circles))             if lines_key else None
        if key == self.guide_key:
            return
        clock = time.perf_counter()
        if key is not None and clock - self.guide_drawn < GUIDE_INTERVAL:
            return  # redrawing the guide is the costliest step: cap it, the next frame catches up
        hwnd = self.table_windows['guide']
        if key is None:
            win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
        else:
            self.present(hwnd, *guide_art(key[0], key[1], self.background_luma))
            self.guide_drawn = clock
            if self.guide_key is None:
                self.position_layer(hwnd, win32con.HWND_TOP, win32con.SWP_SHOWWINDOW | win32con.SWP_NOZORDER)
        self.guide_key = key

    def draw_charge(self):
        origin = self.pointer.charge_origin
        if origin is None or self.table.state != 'ready':
            if self.charge_key is not None:
                win32gui.ShowWindow(self.table_windows['charge'], win32con.SW_HIDE)
                self.charge_key = None
            return

        percent = round(self.table.charge * 100)
        key = (origin, percent, self.pointer.charge_falling)
        if key == self.charge_key:
            return
        frame = charge_art(percent, self.charge_font, self.pointer.charge_falling)
        width, height = frame.size

        left, top, right, bottom = self.primary_bounds
        x, y = origin
        gap = self.charge_font.size
        x = x + gap if x + gap + width <= right else x - gap - width
        y = y + gap if y + gap + height <= bottom else y - gap - height
        hwnd = self.table_windows.get('charge') or self.table_window('charge')
        self.present(hwnd, frame, max(left, x), max(top, y))
        if self.charge_key is None:
            self.position_layer(hwnd, win32con.HWND_TOP, win32con.SWP_SHOWWINDOW)
        self.charge_key = key

    def draw_round_actions(self):
        if self.table.state != 'finished':
            if self.round_actions_key is not None:
                win32gui.ShowWindow(self.table_windows['round_actions'], win32con.SW_HIDE)
                self.round_actions_key = None
            return
        pressed = self.round_action_pressed[1] if self.round_action_pressed else None
        headline = self.table.rules.win_reason if (self.table.is_eight_ball and self.table.rules is not None) else ''
        key = (self.table.round_serial, self.round_action_hover, pressed, headline)
        if key == self.round_actions_key:
            return
        hwnd = self.table_windows.get('round_actions') or self.table_window('round_actions')
        self.present(hwnd, *round_actions_art(self.table, self.round_action_hover, pressed, headline=headline))
        self.position_layer(hwnd, win32con.HWND_TOP, win32con.SWP_SHOWWINDOW)
        self.round_actions_key = key

    def clear_table(self):
        for hwnd in self.table_windows.values():
            surface = self.surfaces.pop(hwnd, None)
            if surface:
                surface.close()
            if win32gui.IsWindow(hwnd):
                win32gui.DestroyWindow(hwnd)
        self.table_windows.clear()
        self.guide_key = None
        self.guide_drawn = 0.0
        self.cue_key = None
        self.charge_key = None
        self.placement_key = None
        self.turn_banner_key = None
        self.danmaku_visible = False
        self.bubble_visible = {'left': False, 'bottom': False}
        self.spin_toast_visible = False
        self.spin_toast_key = None
        self.white_position = None
        self.round_actions_key = None

    def present(self, hwnd, frame, x, y):
        if not self.felt_visible and hwnd in (self.table_windows.get('cue'),
                                            self.table_windows.get('guide'),
                                            self.table_windows.get('charge')):
            frame = frame.copy()
            frame.putalpha(frame.getchannel('A').point([value // 2 for value in range(256)]))
        left, top, right, bottom = self.primary_bounds
        x0, y0 = max(left, x), max(top, y)
        x1, y1 = min(right, x + frame.width), min(bottom, y + frame.height)
        if x0 >= x1 or y0 >= y1:
            frame, x, y = self.empty_frame, left, top
        elif (x0, y0, x1, y1) != (x, y, x + frame.width, y + frame.height):
            frame = frame.crop((x0 - x, y0 - y, x1 - x, y1 - y))
            x, y = x0, y0
        if hwnd in self.surfaces and self.surfaces[hwnd].size != frame.size:
            self.surfaces.pop(hwnd).close()
        if hwnd not in self.surfaces:
            self.surfaces[hwnd] = LayerSurface(hwnd, frame.size, x, y)
        self.surfaces[hwnd].present(frame, x, y)

    def close(self):
        if self.lan_session is not None:
            self.lan_session.close()
            self.lan_session = None
        if self.was_visible and win32gui.IsWindow(self.listview):
            win32gui.ShowWindow(self.listview, win32con.SW_SHOWNA)
        self.clear_table()
        for surface in self.surfaces.values():
            surface.close()
        self.surfaces = {}
        for hwnd in self.windows:
            if win32gui.IsWindow(hwnd):
                win32gui.DestroyWindow(hwnd)
        self.windows = []
        if hasattr(self, 'frame_cache'):
            self.frame_cache.clear()
            self.frame_cache_bytes = 0
        if hasattr(self, 'ring_frames'):
            self.ring_frames.clear()
