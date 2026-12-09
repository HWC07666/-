"""Windows made of plain Tk widgets: the main panel, the shareable result window and the update dialog.

Only widgets live here. The game logic stays in :mod:`dib.ui`, which fills the string
variables and supplies the callbacks, so every window can also be previewed on its own.

The main panel is a single borderless toolbar with all actions visible.
"""
from __future__ import annotations

import math
import os
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import win32api
import win32con
import win32gui

from PIL import Image, ImageTk

from . import card, diag
from .lan import DEFAULT_GAME_PORT, LanScanner, default_room_name, local_lan_ip, parse_address, physical_lan_adapters
from .online import OnlineScanner
from .profile import (
    DEFAULT_AVATAR,
    EMPTY_AVATAR,
    PRESET_AVATARS,
    avatar_photo,
    load_avatar_from_file,
    random_positive_nickname,
    sanitize_avatar,
)
from .release_notes import note_blocks
from .table import clamp_spin, spin_label

BG = '#0e1a18'
CARD = '#152623'
TEXT = '#e8f5f0'
MUTED = '#8aa69e'
ACCENT = '#69ddb3'
SELF_COLOR = '#4ade80'
OPP_COLOR = '#facc15'
WARN = '#f2b880'
GOLD = '#f2ca87'
FONT = 'Microsoft YaHei UI'
NUMBERS = 'Segoe UI Semibold'

# kind -> (background, hover, foreground)
KINDS = {
    'primary': (ACCENT, '#86eac8', BG),
    'soft': ('#1f3733', '#294843', TEXT),
    'on': ('#1f5444', '#28695a', '#b6fbe0'),
    'off': ('#25322f', '#2f3f3b', MUTED),
    'ghost': (BG, '#18302c', MUTED),
    'gold': (BG, '#18302c', GOLD),
}


def format_duration(milliseconds):
    """``MM:SS.cc`` (``H:MM:SS.cc`` from one hour) for a round time in whole milliseconds."""
    centiseconds = max(0, int(milliseconds)) // 10
    seconds, centiseconds = divmod(centiseconds, 100)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    clock = f'{hours}:{minutes:02d}:{seconds:02d}' if hours else f'{minutes:02d}:{seconds:02d}'
    return f'{clock}.{centiseconds:02d}'


class Pill(tk.Label):
    """A flat button with hover feedback; ``set`` changes its text, look and availability."""

    def __init__(self, parent, text, command, kind='soft', *, bold=False, padx=10, pady=4, font_size=8):
        super().__init__(parent, text=text, font=(FONT, font_size, 'bold' if bold else 'normal'), cursor='hand2',
                         padx=padx, pady=pady, bd=0)
        self.command = command
        self.kind = kind
        self.enabled = True
        self.hover = False
        self.bind('<Enter>', lambda event: self._hover(True))
        self.bind('<Leave>', lambda event: self._hover(False))
        self.bind('<ButtonRelease-1>', self._release)
        self._paint()

    def set(self, text=None, kind=None, enabled=None):
        if text is not None:
            self.configure(text=text)
        if kind is not None:
            self.kind = kind
        if enabled is not None:
            self.enabled = enabled
        self._paint()

    def _hover(self, value):
        self.hover = value
        self._paint()

    def _release(self, event):
        inside = 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()
        if self.enabled and inside and self.command:
            self.command()

    def _paint(self):
        background, hover, foreground = KINDS[self.kind]
        if not self.enabled:
            self.configure(bg=KINDS['off'][0], fg='#5d726c', cursor='arrow')
            return
        self.configure(bg=hover if self.hover else background, fg=foreground, cursor='hand2')


class SpinPad(tk.Frame):
    """Interactive cue-ball hit-point selector (高杆/低杆/左塞/右塞). Left-drag sets spin, right-click resets."""

    SIZE = 24

    def __init__(self, parent, on_change):
        super().__init__(parent, bg=BG)
        self.on_change = on_change
        self.sx = 0.0
        self.sy = 0.0
        self.canvas = tk.Canvas(self, width=self.SIZE, height=self.SIZE, bg=BG,
                                highlightthickness=0, bd=0, cursor='crosshair')
        self.canvas.pack(side='left', padx=(0, 4))
        self.text_var = tk.StringVar(self, value='中杆')
        self.value_label = tk.Label(self, textvariable=self.text_var, font=(FONT, 8, 'bold'),
                                    fg=TEXT, bg=BG, cursor='hand2')
        self.value_label.pack(side='left')
        self.value_label.bind('<ButtonRelease-1>', lambda event: self._reset())
        self.canvas.bind('<ButtonPress-1>', self._pick)
        self.canvas.bind('<B1-Motion>', self._pick)
        self.canvas.bind('<ButtonPress-3>', lambda event: self._reset())
        self.canvas.bind('<Double-Button-1>', lambda event: self._reset())
        self._redraw()

    def set_spin(self, sx: float, sy: float):
        nx, ny = clamp_spin(sx, sy)
        if abs(nx - self.sx) < 1e-3 and abs(ny - self.sy) < 1e-3:
            return
        self.sx, self.sy = nx, ny
        self._redraw()

    def _pick(self, event):
        c = self.SIZE / 2
        r = self.SIZE / 2 - 3
        sx = (event.x - c) / max(1.0, r)
        # Screen Y grows downward; +sy means topspin (高杆, upper half of cue ball).
        sy = (c - event.y) / max(1.0, r)
        nx, ny = clamp_spin(sx, sy)
        self.sx, self.sy = nx, ny
        self._redraw()
        if self.on_change:
            self.on_change(self.sx, self.sy)

    def _reset(self):
        self.sx, self.sy = 0.0, 0.0
        self._redraw()
        if self.on_change:
            self.on_change(0.0, 0.0)

    def _redraw(self):
        c = self.SIZE / 2
        r = self.SIZE / 2 - 3
        self.canvas.delete('all')
        self.canvas.create_oval(c - r, c - r, c + r, c + r, fill='#edf3f5', outline='#7b9a92', width=1.5)
        self.canvas.create_line(c - r * 0.55, c, c + r * 0.55, c, fill='#b8cbc5', width=1)
        self.canvas.create_line(c, c - r * 0.55, c, c + r * 0.55, fill='#b8cbc5', width=1)
        dx = c + self.sx * r * 0.85
        dy = c - self.sy * r * 0.85
        dot_r = 3.6
        color = '#ef4444' if (abs(self.sx) >= 0.12 or abs(self.sy) >= 0.12) else '#3b82f6'
        self.canvas.create_oval(dx - dot_r, dy - dot_r, dx + dot_r, dy + dot_r,
                                fill=color, outline='#ffffff', width=1)
        label = spin_label(self.sx, self.sy)
        self.text_var.set(label)
        self.value_label.configure(fg=WARN if label != '中杆' else TEXT)


def configure_styles(root):
    """ttk styles for the dialogs (the main window uses plain Tk widgets)."""
    style = ttk.Style(root)
    style.theme_use('clam')
    style.configure('Panel.TFrame', background=BG)
    style.configure('Table.TLabel', background=BG, foreground=TEXT, font=(FONT, 9))
    style.configure('Table.TButton', padding=(11, 6), font=(FONT, 9), background=CARD, foreground=TEXT,
                    borderwidth=0, focusthickness=1, focuscolor=ACCENT)
    style.map('Table.TButton', background=[('active', '#1d3531'), ('pressed', '#24423c')])
    style.configure('Dark.Vertical.TScrollbar', background='#2b4a44', troughcolor=CARD, bordercolor=CARD,
                    lightcolor='#2b4a44', darkcolor='#2b4a44', arrowcolor=MUTED, relief='flat', gripcount=0)
    style.map('Dark.Vertical.TScrollbar', background=[('active', '#3a645b'), ('pressed', '#3a645b')])
    style.configure('Update.Horizontal.TProgressbar', troughcolor=CARD, background=ACCENT,
                    bordercolor='#29443c', lightcolor=ACCENT, darkcolor=ACCENT)


class MainPanel:
    """A draggable toolbar with functions above the current round and its actions."""

    DEFAULT_LOOK = {
        'mode': {'text': '▶ 开始游戏', 'kind': 'primary'},
        'moyu': {'text': '🐟 摸鱼', 'kind': 'gold'},
        'guide': {'text': '辅助线 开', 'kind': 'on'},
        'rank': {'text': '排名', 'kind': 'off'},
        'settings': {'text': '⚙ 设置(F12)', 'kind': 'ghost'},
        'felt': {'text': '台面 开', 'kind': 'ghost'},
        'boss': {'text': '🙈 老板键(F12)', 'kind': 'soft'},
        'update': {'text': '检查更新', 'kind': 'ghost'},
    }

    def __init__(self, root, version, callbacks, credit=''):
        configure_styles(root)
        root.configure(bg=BG)
        root.overrideredirect(True)
        self.root = root
        self.drag_enabled = True
        self.pills = {}
        self.look = {key: dict(value) for key, value in self.DEFAULT_LOOK.items()}
        self.time_title = tk.StringVar(root, value='本局用时')
        self.time_value = tk.StringVar(root, value='00:00')
        self.count_title = tk.StringVar(root, value='图标入袋')
        self.count_value = tk.StringVar(root, value='—')
        self.remaining_title = tk.StringVar(root, value='剩余')
        self.remaining_value = tk.StringVar(root, value='—')
        self.notice_text = tk.StringVar(root, value='')
        self.shell = tk.Frame(root, bg=BG, padx=6, pady=3)
        self.shell.pack(fill='both', expand=True)
        self.shell.columnconfigure(1, weight=1)
        grip = tk.Label(self.shell, text='⋮⋮', font=(FONT, 9), fg=MUTED, bg=BG, cursor='fleur')
        grip.grid(row=0, column=0, rowspan=4, padx=(0, 6), sticky='ns')
        self._draggable(grip)
        self._draggable(self.shell)
        functions = tk.Frame(self.shell, bg=BG)
        functions.grid(row=0, column=1, sticky='ew')
        groups = []
        for items in (
                (('mode', '▶ 开始游戏', 'cycle_mode', 'primary'),
                 ('moyu', '🐟 摸鱼', 'open_moyu', 'gold'),
                 ('guide', '辅助线', 'toggle_guide', 'on'),
                 ('felt', '台面', 'toggle_felt', 'ghost'),
                 ('white', '白球', 'white_ball', 'ghost')),
                (('boss', '🙈 老板键(F12)', 'toggle_boss_hide', 'soft'),
                 ('settings', '⚙ 设置', 'open_settings', 'ghost'),
                 ('rank', '排名', 'toggle_rank', 'off'),
                 ('leaderboard', '榜单', 'leaderboard', 'soft'),
                 ('update', '更新', 'check_updates', 'ghost'))):
            group = tk.Frame(functions, bg=BG)
            groups.append(group)
            self._draggable(group)
            for key, text, command, kind in items:
                look = self.look.get(key, {})
                pill = Pill(group, look.get('text', text), callbacks.get(command),
                            look.get('kind', kind), padx=6, pady=2, font_size=8)
                pill.set(enabled=look.get('enabled', True))
                pill.pack(side='left', padx=(0, 3))
                self.pills[key] = pill
        if credit:
            author_lbl = tk.Label(functions, text=credit, font=(FONT, 8, 'bold'), fg=GOLD, bg=BG)
            self._draggable(author_lbl)
            groups.append(author_lbl)
        root.update_idletasks()
        monitor = win32api.MonitorFromPoint((root.winfo_rootx(), root.winfo_rooty()),
                                           win32con.MONITOR_DEFAULTTONEAREST)
        left, _, right, _ = win32api.GetMonitorInfo(monitor)['Work']
        available = max(1, right - left - 48)
        row = column = used = 0
        for group in groups:
            width = group.winfo_reqwidth() + 8
            if used and used + width > available:
                row, column, used = row + 1, 0, 0
            group.grid(row=row, column=column, sticky='w', padx=(0, 8), pady=0)
            column += 1
            used += width
        separator = tk.Frame(self.shell, bg='#263d36', height=1)
        separator.grid(row=1, column=1, sticky='ew', pady=3)
        stats = tk.Frame(self.shell, bg=BG)
        stats.grid(row=2, column=1, sticky='ew')
        self._draggable(stats)
        self.stat_value_labels = []
        for title, value in ((self.time_title, self.time_value), (self.count_title, self.count_value),
                             (self.remaining_title, self.remaining_value)):
            box = tk.Frame(stats, bg=BG)
            box.pack(side='left', padx=(0, 9))
            self._draggable(box)
            for idx, (variable, color, font) in enumerate(((title, MUTED, (FONT, 8)), (value, TEXT, (NUMBERS, 9)))):
                label = tk.Label(box, textvariable=variable, font=font, fg=color, bg=BG)
                label.pack(side='left', padx=(0, 3))
                self._draggable(label)
                if idx == 1:
                    self.stat_value_labels.append(label)
        self.spin_pad = SpinPad(stats, callbacks.get('set_spin'))
        self.spin_pad.pack(side='left', padx=(0, 8))
        self.pills['quit'] = Pill(stats, '退出', callbacks['quit'], 'soft', padx=7, pady=2, font_size=8)
        self.pills['quit'].pack(side='right')
        self.pills['leave'] = Pill(stats, '离开房间', callbacks.get('leave_or_switch'), 'soft', padx=7, pady=2, font_size=8)
        self.pills['leave'].pack(side='right', padx=(0, 5))
        self.pills['leave'].pack_forget()
        self.pills['restart'] = Pill(stats, '重开', callbacks['restart'], 'primary', bold=True, padx=7, pady=2, font_size=8)
        self.pills['restart'].pack(side='right', padx=(0, 5))
        self.notice_label = tk.Label(self.shell, textvariable=self.notice_text, font=(FONT, 8),
                                     fg=ACCENT, bg=BG, anchor='w', justify='left')
        self.notice_label.grid(row=3, column=1, sticky='ew', pady=(2, 0))
        self.notice_label.grid_remove()
        self._draggable(self.notice_label)
        root.update_idletasks()

    def set_leave_visible(self, visible: bool, text: str = '离开房间', kind: str = 'soft'):
        pill = self.pills.get('leave')
        if pill is None or not pill.winfo_exists():
            return
        pill.set(text=text, kind=kind, enabled=True)
        if visible:
            if not pill.winfo_ismapped():
                pill.pack(side='right', padx=(0, 5), before=self.pills['restart'])
        else:
            pill.pack_forget()

    def set_danmaku_visible(self, visible: bool):
        # Chat / danmaku input now lives in the dedicated bottom GameHud bar.
        return

    def set_notice(self, text='', *, foul=False):
        if text:
            self.notice_text.set(text)
            self.notice_label.configure(fg=WARN if foul else ACCENT)
            self.notice_label.grid()
        else:
            self.notice_text.set('')
            self.notice_label.grid_remove()

    def set_turn_color(self, color=TEXT):
        if self.stat_value_labels:
            self.stat_value_labels[0].configure(fg=color)

    def set_spin_display(self, sx: float, sy: float):
        if hasattr(self, 'spin_pad') and self.spin_pad.winfo_exists():
            self.spin_pad.set_spin(sx, sy)

    def set_drag_enabled(self, enabled: bool):
        self.drag_enabled = bool(enabled)

    def _draggable(self, widget):
        widget.bind('<ButtonPress-1>', self._drag_start)
        widget.bind('<B1-Motion>', self._drag_move)

    def _drag_start(self, event):
        if not self.drag_enabled:
            return
        self.drag_offset = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _drag_move(self, event):
        if not self.drag_enabled or not hasattr(self, 'drag_offset'):
            return
        x, y = self.drag_offset
        self.root.geometry(f'+{event.x_root - x}+{event.y_root - y}')

    def set_look(self, key, text=None, kind=None, enabled=None):
        look = self.look.setdefault(key, {})
        for name, value in (('text', text), ('kind', kind), ('enabled', enabled)):
            if value is not None:
                look[name] = value
        pill = self.pills.get(key)
        if pill is not None and pill.winfo_exists():
            pill.set(text, kind, enabled)

    def is_enabled(self, key):
        return self.look.get(key, {}).get('enabled', True)


class ResultDialog:
    """The round-end window: a preview of the shareable result card and the buttons to share it.

    :meth:`update` takes a ``view`` dict and may be called every frame; the card is only redrawn
    when the view changes. Keys: ``time``, ``average``, ``balls``, ``shots``, ``note`` and
    ``rank`` (phase ``off`` / ``unavailable`` / ``skipped`` / ``pending`` / ``ok`` / ``error``).
    """

    PREVIEW = (600, 750)

    def __init__(self, root, callbacks, credit='', site=''):
        self.callbacks = callbacks
        self.credit = credit
        self.site = site
        self.image = None
        self.photo = None
        self.last = None
        self.folder = None
        self.root = root
        self.top = tk.Toplevel(root)
        try:
            self._build(root, callbacks)
        except Exception:
            self.close()
            raise

    def _build(self, root, callbacks):
        top = self.top
        top.title('清台完成')
        for event in ('<Map>', '<Unmap>', '<Destroy>'):
            top.bind(event, lambda e, name=event: diag.log(f'result window event: {name}')
                     if e.widget is top else None, add='+')
        top.configure(bg=BG)
        top.transient(root)
        top.resizable(False, False)
        top.iconbitmap(str(card.LOGO.with_suffix('.ico')))
        shell = tk.Frame(top, bg=BG)
        shell.pack(fill='both', expand=True)

        self.photo = ImageTk.PhotoImage(Image.new('RGB', self.PREVIEW, CARD), master=top)
        self.preview = tk.Label(shell, image=self.photo, bg=BG, bd=0)
        self.preview.pack()

        if callbacks.get('leaderboard'):
            Pill(shell, '查看排行榜  ›', callbacks['leaderboard'], 'ghost', pady=8).pack(fill='x')

        share = tk.Frame(shell, bg=BG, padx=12, pady=12)
        share.pack(fill='x')
        for column, (text, command, kind) in enumerate((
                ('保存图片', self.save, 'soft'), ('复制图片', self.copy, 'soft'),
                ('再来一局', callbacks['again'], 'primary'))):
            share.columnconfigure(column, weight=1, uniform='actions')
            Pill(share, text, command, kind, bold=kind == 'primary', padx=8, pady=11).grid(
                row=0, column=column, sticky='ew', padx=(0 if column == 0 else 6, 0 if column == 2 else 6))
        status = self.status = tk.Frame(shell, bg=BG, height=30)
        status.pack_propagate(False)
        self.feedback_text = tk.StringVar(top)
        self.feedback = tk.Label(status, textvariable=self.feedback_text, font=(FONT, 8), fg=MUTED, bg=BG,
                                 anchor='w', justify='left')
        self.feedback.pack(side='left', fill='x', expand=True)
        self.feedback.bind('<ButtonRelease-1>', lambda event: self.open_folder())

        self.offer = Pill(status, '开启全球排名', callbacks['enable_rank'], 'ghost', padx=0, pady=0)
        top.bind('<Escape>', lambda event: self.close())
        top.protocol('WM_DELETE_WINDOW', self.close)
        top.update_idletasks()
        self._fit_screen(root)
        top.lift()

    def _fit_screen(self, root):
        # Use the toolbar's monitor and its work area (excluding the taskbar),
        # with measured native borders and DPI-scaled controls rather than a fixed height.
        monitor = win32api.MonitorFromPoint((root.winfo_rootx(), root.winfo_rooty()),
                                           win32con.MONITOR_DEFAULTTONEAREST)
        left, upper, right, bottom = win32api.GetMonitorInfo(monitor)['Work']
        top = self.top
        hwnd = win32gui.GetAncestor(top.winfo_id(), win32con.GA_ROOT)
        x0, y0, x1, y1 = win32gui.GetWindowRect(hwnd)
        border_w = x1 - x0 - top.winfo_width()
        border_h = y1 - y0 - top.winfo_height()
        extra_w = top.winfo_reqwidth() - self.photo.width() + border_w
        extra_h = top.winfo_reqheight() - self.photo.height() + border_h
        scale = min(1, (right - left - extra_w - 32) / self.PREVIEW[0],
                    (bottom - upper - extra_h - 32) / self.PREVIEW[1])
        self.preview_size = (max(1, int(self.PREVIEW[0] * scale)), max(1, int(self.PREVIEW[1] * scale)))
        frame = self.image.resize(self.preview_size, Image.Resampling.LANCZOS) if self.image else Image.new('RGB', self.preview_size, CARD)
        self.photo = ImageTk.PhotoImage(frame, master=top)
        self.preview.configure(image=self.photo)
        top.update_idletasks()
        width, height = top.winfo_reqwidth() + border_w, top.winfo_reqheight() + border_h
        x = left + max(0, (right - left - width) // 2)
        y = upper + max(0, (bottom - upper - height) // 2)
        top.geometry(f'+{x}+{y}')

    def alive(self):
        return self.top is not None and self.top.winfo_exists()

    def close(self):
        if self.alive():
            diag.log('result close requested')
            self.top.destroy()
        self.top = None

    def update(self, view):
        if not self.alive() or view == self.last:
            return
        image = card.render_card(view, credit=self.credit, site=self.site)
        previous, previous_image = self.last, self.image
        self.last, self.image = view, image
        try:
            if view['rank']['phase'] == 'off':
                self.offer.pack(side='right')
            else:
                self.offer.pack_forget()
            self._layout_status()
        except Exception:
            self.last, self.image = previous, previous_image
            raise
        diag.log(f'result rendered: rank_phase={view["rank"]["phase"]} '
                 f'window_state={self.top.state()} visible={self.top.winfo_viewable()}')

    def _layout_status(self):
        if self.feedback_text.get() or (self.last and self.last['rank']['phase'] == 'off'):
            self.status.pack(fill='x', padx=12, pady=(0, 8))
        else:
            self.status.pack_forget()
        self.top.update_idletasks()
        self._fit_screen(self.root)

    def save(self):
        if self.image is None:
            return
        try:
            path = card.save_card(self.image)
        except OSError as error:
            self._say(f'保存失败：{error}', MUTED)
            return
        self.folder = path.parent
        self._say('已保存，点此打开所在文件夹', ACCENT)

    def copy(self):
        if self.image is None:
            return
        try:
            card.copy_card(self.image)
        except Exception:  # the clipboard can be locked by another program
            self._say('复制失败，请改用「保存图片」', WARN)
            return
        self._say('已复制，可直接粘贴到微信、QQ 或帖子里', ACCENT)

    def open_folder(self):
        if self.folder is not None:
            try:
                os.startfile(self.folder)
            except OSError:
                pass

    def _say(self, text, colour):
        self.feedback_text.set(text)
        self._layout_status()
        self.feedback.configure(fg=colour, cursor='hand2' if self.folder is not None and '点此' in text else 'arrow')


def show_update_dialog(root, current, info, entries, on_download):
    """Native, display-only rich release notes with fixed header/footer."""
    dialog = tk.Toplevel(root)
    dialog.withdraw()
    dialog.title('软件更新')
    dialog.configure(bg=BG)
    if root.state() != 'withdrawn':
        dialog.transient(root)
    dialog.resizable(True, True)
    scale = max(1., root.winfo_fpixels('1i') / 96)
    pad = round(18 * scale)
    try:
        dialog.iconbitmap(str(card.LOGO.with_suffix('.ico')))
    except tk.TclError:
        pass
    shell = tk.Frame(dialog, bg=BG, padx=pad, pady=pad)
    shell.pack(fill='both', expand=True)
    header = tk.Frame(shell, bg=BG)
    header.pack(fill='x', pady=(0, round(12 * scale)))
    tk.Label(header, text='更新内容', font=(FONT, 13, 'bold'), fg=TEXT, bg=BG).pack(side='left')
    tk.Label(header, text=f'当前 v{current}', font=(FONT, 9), fg=MUTED, bg=BG).pack(side='right')

    footer = tk.Frame(shell, bg=BG)
    footer.pack(side='bottom', fill='x', pady=(round(12 * scale), 0))
    Pill(footer, '下载更新', lambda: on_download(dialog), 'primary', bold=True,
         padx=20, pady=10).pack(side='right')
    Pill(footer, '稍后', dialog.destroy, 'soft', padx=18, pady=10).pack(side='right', padx=(0, 10))
    body = tk.Frame(shell, bg=CARD, highlightthickness=1, highlightbackground='#29443c')
    body.pack(fill='both', expand=True)
    notes = tk.Text(body, width=38, height=10, wrap='word', bg=CARD, fg=TEXT, relief='flat', bd=0,
                    highlightthickness=0, padx=round(18 * scale), pady=round(14 * scale),
                    font=(FONT, 10), spacing1=2, spacing3=round(9 * scale), cursor='arrow',
                    insertwidth=0, selectbackground='#2b4a44')
    scrollbar = ttk.Scrollbar(body, orient='vertical', command=notes.yview, style='Dark.Vertical.TScrollbar')
    notes.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side='right', fill='y')
    notes.pack(side='left', fill='both', expand=True)
    notes.tag_configure('body', foreground='#c4d9d2')
    notes.tag_configure('heading', font=(FONT, 12, 'bold'), foreground=TEXT,
                        spacing1=round(12 * scale), spacing3=round(8 * scale))
    notes.tag_configure('version', font=(NUMBERS, 13, 'bold'), foreground=ACCENT,
                        spacing1=round(18 * scale), spacing3=round(12 * scale))
    notes.tag_configure('first_version', spacing1=0)
    notes.tag_configure('date', font=(FONT, 9), foreground=MUTED)
    notes.tag_configure('list', lmargin1=0, lmargin2=round(19 * scale), foreground='#c4d9d2')
    notes.tag_configure('quote', foreground=MUTED, lmargin1=round(12 * scale), lmargin2=round(12 * scale))
    notes.tag_configure('bold', font=(FONT, 10, 'bold'), foreground=TEXT)
    notes.tag_configure('code', font=('Consolas', 10), foreground=ACCENT, background='#203a32')
    notes.tag_configure('space', font=(FONT, 3), spacing1=0, spacing3=0)

    def render():
        notes.configure(state='normal')
        notes.delete('1.0', 'end')
        for index, entry in enumerate(entries):
            tags = ('version', 'first_version') if index == 0 else ('version',)
            notes.insert('end', f'v{entry["version"]}'+ ('  ·  最新版本' if index == 0 else ''), tags)
            if entry.get('date'):
                notes.insert('end', f'    {entry["date"]}', (*tags, 'date'))
            notes.insert('end', '\n', tags)
            for kind, spans in note_blocks(entry['notes'] or '暂无更新说明'):
                if kind == 'space':
                    notes.insert('end', '\n', 'space')
                    continue
                for text, style in spans:
                    tags = (kind, style) if style and not (kind == 'heading' and style == 'bold') else (kind,)
                    notes.insert('end', text, tags)
                notes.insert('end', '\n', kind)
        notes.configure(state='disabled')
        notes.yview_moveto(0)

    render()
    dialog.bind('<Escape>', lambda event: dialog.destroy())
    dialog.update_idletasks()
    monitor = win32api.MonitorFromPoint((root.winfo_rootx(), root.winfo_rooty()),
                                       win32con.MONITOR_DEFAULTTONEAREST)
    left, top, right, bottom = win32api.GetMonitorInfo(monitor)['Work']
    # Leave space for native borders and taskbar, including high-DPI small displays.
    width = max(1, min(round(620 * scale), right - left - round(32 * scale)))
    height = max(1, min(round(520 * scale), bottom - top - round(64 * scale)))
    dialog.minsize(min(width, round(400 * scale)), min(height, round(280 * scale)))
    dialog.maxsize(width, height)
    x = left + (right - left - width) // 2
    y = top + (bottom - top - height) // 2
    dialog.geometry(f'{width}x{height}+{x}+{y}')
    dialog.deiconify()
    dialog.lift()
    return dialog


class LanDialog:
    """LAN multiplayer hub: browse/create rooms, choose player seats vs spectate, and send danmaku."""

    def __init__(self, root, callbacks, get_status, *, sticker_store=None, get_chat_history=None, initial_tab: str = 'lan'):
        self.root = root
        self.callbacks = callbacks
        self.get_status = get_status
        self.sticker_store = sticker_store
        self.get_chat_history = get_chat_history
        self.lobby_chat_view = None
        self.browser_tab = 'online' if initial_tab == 'online' else 'lan'
        self.scanner = LanScanner()
        self.scanner.start()
        self.online_scanner = OnlineScanner()
        self.online_scanner.start()
        self.discovered = []
        self.online_discovered = []
        self.has_scanned = False
        self.has_scanned_online = False
        self.last_match_started = False
        self.active_view = None
        self.top = tk.Toplevel(root)
        self.top.title('黑8联机大厅（局域网 & 在线跨网）')
        self.top.configure(bg=BG)
        if root.state() != 'withdrawn':
            self.top.transient(root)
        self.top.resizable(False, False)
        try:
            self.top.iconbitmap(str(card.LOGO.with_suffix('.ico')))
        except tk.TclError:
            pass
        self._build()
        self.top.protocol('WM_DELETE_WINDOW', self.close)
        self.top.bind('<Escape>', lambda event: self.close())
        self.select_tab(self.browser_tab)
        self._refresh()
        self._center()

    def _build(self):
        shell = self.shell = tk.Frame(self.top, bg=BG, padx=16, pady=14)
        shell.pack(fill='both', expand=True)

        header = tk.Frame(shell, bg=BG)
        header.pack(fill='x', pady=(0, 10))
        tk.Label(header, text='黑8联机大厅', font=(FONT, 12, 'bold'), fg=TEXT, bg=BG).pack(side='left')
        real_ips = [a.ip for a in physical_lan_adapters()[:2]]
        ip_display = ' / '.join(real_ips) if real_ips else local_lan_ip()
        self.ip_text = tk.StringVar(self.top, value=f'本机局域网 IP: {ip_display}')
        tk.Label(header, textvariable=self.ip_text, font=(NUMBERS, 9), fg=MUTED, bg=BG).pack(side='right')

        self.status_var = tk.StringVar(self.top, value='')
        self.status_label = tk.Label(shell, textvariable=self.status_var, font=(FONT, 9),
                                     fg=ACCENT, bg=CARD, padx=10, pady=8, anchor='w', justify='left')
        self.status_label.pack(fill='x', pady=(0, 10))

        # --- View A: Create / Join (LAN tab + Cross-Network Online tab) ---
        self.browser_view = tk.Frame(shell, bg=BG)

        tab_bar = tk.Frame(self.browser_view, bg=BG)
        tab_bar.pack(fill='x', pady=(0, 10))
        self.tab_lan_btn = Pill(tab_bar, '📡 局域网房间（同 Wi-Fi）', lambda: self.select_tab('lan'),
                                'primary', bold=True, padx=14, pady=6, font_size=9)
        self.tab_lan_btn.pack(side='left', padx=(0, 6))
        self.tab_online_btn = Pill(tab_bar, '🌍 在线房间（公开大厅 / 私密房号）', lambda: self.select_tab('online'),
                                   'soft', bold=True, padx=14, pady=6, font_size=9)
        self.tab_online_btn.pack(side='left')

        # --- Tab A1: LAN Body ---
        self.lan_tab_body = tk.Frame(self.browser_view, bg=BG)

        host_card = tk.Frame(self.lan_tab_body, bg=CARD, padx=12, pady=10, highlightthickness=1, highlightbackground='#263d36')
        host_card.pack(fill='x', pady=(0, 10))
        tk.Label(host_card, text='创建局域网房间（房主）', font=(FONT, 10, 'bold'), fg=TEXT, bg=CARD).pack(anchor='w', pady=(0, 6))

        row1 = tk.Frame(host_card, bg=CARD)
        row1.pack(fill='x', pady=(0, 6))
        tk.Label(row1, text='房间名称', font=(FONT, 9), fg=MUTED, bg=CARD).pack(side='left', padx=(0, 8))
        self.room_var = tk.StringVar(self.top, value=default_room_name())
        tk.Entry(row1, textvariable=self.room_var, font=(FONT, 9), bg=BG, fg=TEXT, insertbackground=TEXT,
                 relief='flat', bd=4, width=26).pack(side='left', fill='x', expand=True)

        row2 = tk.Frame(host_card, bg=CARD)
        row2.pack(fill='x')
        self.guide_allowed_var = tk.BooleanVar(self.top, value=True)
        tk.Checkbutton(
            row2, text='允许双方开启辅助线（取消勾选则为无辅助竞技局）',
            variable=self.guide_allowed_var,
            font=(FONT, 9), fg=TEXT, bg=CARD, selectcolor=BG,
            activebackground=CARD, activeforeground=TEXT, cursor='hand2',
        ).pack(side='left')

        row3 = tk.Frame(host_card, bg=CARD)
        row3.pack(fill='x', pady=(8, 0))
        Pill(row3, '创建局域网房间', self._on_host, 'primary', bold=True, padx=14, pady=6).pack(side='left')

        join_card = tk.Frame(self.lan_tab_body, bg=CARD, padx=12, pady=10, highlightthickness=1, highlightbackground='#263d36')
        join_card.pack(fill='x', pady=(0, 10))
        join_hdr = tk.Frame(join_card, bg=CARD)
        join_hdr.pack(fill='x', pady=(0, 6))
        tk.Label(join_hdr, text='加入同一局域网房间（支持多人观战与选座）',
                 font=(FONT, 10, 'bold'), fg=TEXT, bg=CARD).pack(side='left')
        self.scan_btn = Pill(join_hdr, '扫描房间', self._on_scan, 'on', padx=12, pady=4)
        self.scan_btn.pack(side='right')
        self.scan_hint_var = tk.StringVar(self.top, value='点击「扫描房间」主动探测同一 Wi-Fi / 局域网内的房间')
        tk.Label(join_card, textvariable=self.scan_hint_var, font=(FONT, 8), fg=MUTED, bg=CARD,
                 anchor='w').pack(fill='x', pady=(0, 4))

        self.room_list = tk.Listbox(
            join_card, height=4, width=56, bg=BG, fg=TEXT, selectbackground='#1f5444',
            selectforeground='#e8f5f0', font=(FONT, 9), relief='flat', highlightthickness=1,
            highlightbackground='#263d36', activestyle='none',
        )
        self.room_list.pack(fill='x', pady=(0, 6))
        self.room_list.bind('<Double-Button-1>', lambda event: self._on_join_selected())

        manual = tk.Frame(join_card, bg=CARD)
        manual.pack(fill='x')
        tk.Label(manual, text='手动 IP', font=(FONT, 9), fg=MUTED, bg=CARD).pack(side='left', padx=(0, 6))
        self.ip_entry_var = tk.StringVar(self.top, value='')
        ip_entry = tk.Entry(manual, textvariable=self.ip_entry_var, font=(NUMBERS, 9), bg=BG, fg=TEXT,
                            insertbackground=TEXT, relief='flat', bd=4, width=20)
        ip_entry.pack(side='left', fill='x', expand=True)
        ip_entry.bind('<Return>', lambda event: self._on_join_manual())
        Pill(manual, '加入所选', self._on_join_selected, 'primary', bold=True, padx=10, pady=5).pack(side='left', padx=(8, 0))
        Pill(manual, '手动连接', self._on_join_manual, 'soft', padx=10, pady=5).pack(side='left', padx=(6, 0))

        # --- Tab A2: Cross-Network Online Body ---
        self.online_tab_body = tk.Frame(self.browser_view, bg=BG)

        ohost_card = tk.Frame(self.online_tab_body, bg=CARD, padx=12, pady=10, highlightthickness=1, highlightbackground='#263d36')
        ohost_card.pack(fill='x', pady=(0, 10))
        tk.Label(ohost_card, text='创建在线黑8房间（不限网络，支持公开大厅直进或私密房号）',
                 font=(FONT, 10, 'bold'), fg=TEXT, bg=CARD).pack(anchor='w', pady=(0, 6))
        orow1 = tk.Frame(ohost_card, bg=CARD)
        orow1.pack(fill='x', pady=(0, 6))
        tk.Label(orow1, text='房间名称', font=(FONT, 9), fg=MUTED, bg=CARD).pack(side='left', padx=(0, 8))
        tk.Entry(orow1, textvariable=self.room_var, font=(FONT, 9), bg=BG, fg=TEXT, insertbackground=TEXT,
                 relief='flat', bd=4, width=26).pack(side='left', fill='x', expand=True)
        orow2 = tk.Frame(ohost_card, bg=CARD)
        orow2.pack(fill='x', pady=(0, 4))
        tk.Checkbutton(
            orow2, text='允许双方开启辅助线（取消勾选则为无辅助竞技局）',
            variable=self.guide_allowed_var,
            font=(FONT, 9), fg=TEXT, bg=CARD, selectcolor=BG,
            activebackground=CARD, activeforeground=TEXT, cursor='hand2',
        ).pack(side='left')
        orow3 = tk.Frame(ohost_card, bg=CARD)
        orow3.pack(fill='x', pady=(0, 8))
        self.online_private_var = tk.BooleanVar(self.top, value=False)
        tk.Checkbutton(
            orow3, text='🔒 设为私密房间（不公开在大厅，仅凭 6 位房间号才能加入）',
            variable=self.online_private_var,
            font=(FONT, 9), fg=GOLD, bg=CARD, selectcolor=BG,
            activebackground=CARD, activeforeground=GOLD, cursor='hand2',
        ).pack(side='left')
        self.online_host_btn = Pill(ohost_card, '🌍 创建在线房间', self._on_host_online,
                                    'primary', bold=True, padx=14, pady=6, font_size=9)
        self.online_host_btn.pack(anchor='w')

        ojoin_card = tk.Frame(self.online_tab_body, bg=CARD, padx=12, pady=10, highlightthickness=1, highlightbackground='#263d36')
        ojoin_card.pack(fill='x', pady=(0, 10))
        ojoin_hdr = tk.Frame(ojoin_card, bg=CARD)
        ojoin_hdr.pack(fill='x', pady=(0, 6))
        tk.Label(ojoin_hdr, text='公开在线房间大厅（直接点击进入，或下方输入私密房间号）',
                 font=(FONT, 10, 'bold'), fg=TEXT, bg=CARD).pack(side='left')
        self.online_scan_btn = Pill(ojoin_hdr, '刷新大厅', self._on_scan_online, 'on', padx=12, pady=4)
        self.online_scan_btn.pack(side='right')
        self.online_scan_hint_var = tk.StringVar(self.top, value='点击「刷新大厅」查看当前公开的在线房间（不同网络均可直接加入）')
        tk.Label(ojoin_card, textvariable=self.online_scan_hint_var, font=(FONT, 8), fg=MUTED, bg=CARD,
                 anchor='w').pack(fill='x', pady=(0, 4))

        self.online_room_list = tk.Listbox(
            ojoin_card, height=4, width=56, bg=BG, fg=TEXT, selectbackground='#1f5444',
            selectforeground='#e8f5f0', font=(FONT, 9), relief='flat', highlightthickness=1,
            highlightbackground='#263d36', activestyle='none',
        )
        self.online_room_list.pack(fill='x', pady=(0, 6))
        self.online_room_list.bind('<Double-Button-1>', lambda event: self._on_join_online_selected())

        ojrow = tk.Frame(ojoin_card, bg=CARD)
        ojrow.pack(fill='x')
        tk.Label(ojrow, text='房间号', font=(FONT, 9), fg=MUTED, bg=CARD).pack(side='left', padx=(0, 6))
        self.room_code_var = tk.StringVar(self.top, value='')
        code_entry = tk.Entry(ojrow, textvariable=self.room_code_var, font=(NUMBERS, 11, 'bold'),
                              bg=BG, fg=GOLD, insertbackground=GOLD, relief='flat', bd=4, width=14)
        code_entry.pack(side='left', fill='x', expand=True)
        code_entry.bind('<Return>', lambda e: self._on_join_online())
        self.online_join_sel_btn = Pill(ojrow, '加入所选', self._on_join_online_selected, 'primary', bold=True, padx=10, pady=5)
        self.online_join_sel_btn.pack(side='left', padx=(8, 0))
        self.online_join_btn = Pill(ojrow, '按房号加入', self._on_join_online, 'soft', padx=10, pady=5)
        self.online_join_btn.pack(side='left', padx=(6, 0))

        # --- View B: Room Lobby (Seat selection, Spectator list, Start match, Danmaku) ---
        self.lobby_view = tk.Frame(shell, bg=BG)

        info_row = tk.Frame(self.lobby_view, bg=BG)
        info_row.pack(fill='x', pady=(0, 8))
        self.room_addr_var = tk.StringVar(self.top, value='')
        tk.Label(info_row, textvariable=self.room_addr_var, font=(NUMBERS, 9), fg=MUTED, bg=BG).pack(side='left')
        self.copy_btn = Pill(info_row, '复制房间地址', self._on_copy_addr, 'soft', padx=10, pady=4)
        self.copy_btn.pack(side='right')

        seats_card = tk.Frame(self.lobby_view, bg=CARD, padx=12, pady=10, highlightthickness=1, highlightbackground='#263d36')
        seats_card.pack(fill='x', pady=(0, 10))
        tk.Label(seats_card, text='对局座位（点击空位即可上场打球，开局前可自由换座）',
                 font=(FONT, 10, 'bold'), fg=TEXT, bg=CARD).pack(anchor='w', pady=(0, 8))

        self.seat_avatar_labels = []
        self.seat_avatar_photos = [None, None]
        self.seat_avatar_keys = [None, None]
        self.seat_name_vars = []
        self.seat_name_labels = []
        self.seat_action_btns = []
        self.seat_kick_btns = []
        self._seat_is_me = [False, False]
        for idx, title in enumerate(('1 号座（先手开球）', '2 号座（后手对阵）')):
            row = tk.Frame(seats_card, bg=BG, padx=10, pady=7)
            row.pack(fill='x', pady=(0, 6 if idx == 0 else 0))
            tk.Label(row, text=title, font=(FONT, 9), fg=MUTED, bg=BG, width=16, anchor='w').pack(side='left')
            av_lbl = tk.Label(row, bg=BG, bd=0)
            av_lbl.pack(side='left', padx=(2, 8))
            nvar = tk.StringVar(self.top, value='空位')
            nlbl = tk.Label(row, textvariable=nvar, font=(FONT, 10, 'bold'), fg=MUTED, bg=BG, anchor='w')
            nlbl.pack(side='left', fill='x', expand=True, padx=(0, 8))
            av_lbl.bind('<ButtonRelease-1>', lambda e, i=idx: self._on_click_seat_profile(i))
            nlbl.bind('<ButtonRelease-1>', lambda e, i=idx: self._on_click_seat_profile(i))
            kick_btn = Pill(row, '移回观战', lambda i=idx: self._on_kick_seat(i), 'ghost', padx=8, pady=4)
            kick_btn.pack(side='right', padx=(4, 0))
            act_btn = Pill(row, '坐下参赛', lambda i=idx: self._on_seat_toggle(i), 'on', padx=10, pady=4)
            act_btn.pack(side='right')
            self.seat_avatar_labels.append(av_lbl)
            self.seat_name_vars.append(nvar)
            self.seat_name_labels.append(nlbl)
            self.seat_action_btns.append(act_btn)
            self.seat_kick_btns.append(kick_btn)

        spec_card = tk.Frame(self.lobby_view, bg=CARD, padx=12, pady=10, highlightthickness=1, highlightbackground='#263d36')
        spec_card.pack(fill='x', pady=(0, 10))
        self.spec_title_var = tk.StringVar(self.top, value='观战席（0 人）')
        tk.Label(spec_card, textvariable=self.spec_title_var, font=(FONT, 10, 'bold'), fg=TEXT, bg=CARD).pack(anchor='w', pady=(0, 6))
        self.spec_chips_frame = tk.Frame(spec_card, bg=CARD)
        self.spec_chips_frame.pack(fill='x')
        self._spec_sig = None
        self._spec_photos = []

        ctrl_row = tk.Frame(self.lobby_view, bg=BG)
        ctrl_row.pack(fill='x', pady=(0, 10))
        self.start_match_btn = Pill(ctrl_row, '开始对局', self._on_start_match, 'primary', bold=True, padx=16, pady=7)
        self.start_match_btn.pack(side='left')
        self.return_lobby_btn = Pill(ctrl_row, '结束并返回选座', self._on_return_lobby, 'soft', padx=12, pady=7)
        self.return_lobby_btn.pack(side='left', padx=(8, 0))

        danmaku_card = tk.Frame(self.lobby_view, bg=CARD, padx=12, pady=10, highlightthickness=1, highlightbackground='#263d36')
        danmaku_card.pack(fill='x', pady=(0, 10))
        chat_hdr = tk.Frame(danmaku_card, bg=CARD)
        chat_hdr.pack(fill='x', pady=(0, 6))
        tk.Label(chat_hdr, text='房间聊天与表情包（开局前也能打字/发表情，点击他人表情即可一键收藏）',
                 font=(FONT, 9, 'bold'), fg=TEXT, bg=CARD).pack(side='left')
        self.lobby_feedback_var = tk.StringVar(self.top, value='')
        tk.Label(chat_hdr, textvariable=self.lobby_feedback_var, font=(FONT, 8), fg=SELF_COLOR, bg=CARD).pack(side='right')

        if self.sticker_store is not None:
            from .chat_ui import ChatLogView
            self.lobby_chat_view = ChatLogView(
                danmaku_card,
                self.sticker_store,
                width=468,
                height=165,
                on_collect_sticker=self.callbacks.get('on_collect_sticker'),
                on_feedback=self.lobby_feedback_var.set,
            )
            self.lobby_chat_view.pack(fill='x', pady=(0, 8))

        drow = tk.Frame(danmaku_card, bg=CARD)
        drow.pack(fill='x')
        self.dialog_danmaku_var = tk.StringVar(self.top, value='')
        d_entry = tk.Entry(drow, textvariable=self.dialog_danmaku_var, font=(FONT, 9), bg=BG, fg=TEXT,
                           insertbackground=TEXT, relief='flat', bd=4, width=28)
        d_entry.pack(side='left', fill='x', expand=True)
        d_entry.bind('<Return>', self._on_send_danmaku)
        Pill(drow, '发送', self._on_send_danmaku, 'on', padx=10, pady=5).pack(side='left', padx=(6, 0))
        if self.callbacks.get('open_stickers'):
            Pill(drow, '😊 表情', self.callbacks['open_stickers'], 'soft', padx=9, pady=5).pack(side='left', padx=(5, 0))
        if self.callbacks.get('open_history'):
            Pill(drow, '📜 完整记录', self.callbacks['open_history'], 'ghost', padx=8, pady=5).pack(side='left', padx=(4, 0))

        # --- Footer ---
        footer = tk.Frame(shell, bg=BG)
        footer.pack(fill='x', pady=(2, 0))
        self.leave_btn = Pill(footer, '离开房间（返回扫描）', self._on_leave, 'soft', padx=12, pady=6)
        self.leave_btn.pack(side='left')
        Pill(footer, '收起窗口', self.close, 'ghost', padx=12, pady=6).pack(side='right')

    def select_tab(self, tab: str):
        self.browser_tab = 'online' if tab == 'online' else 'lan'
        if self.browser_tab == 'online':
            self.lan_tab_body.pack_forget()
            self.online_tab_body.pack(fill='x')
            self.tab_lan_btn.set(kind='soft')
            self.tab_online_btn.set(kind='primary')
            if not self.get_status().get('role') and not self.has_scanned_online:
                self._on_scan_online()
        else:
            self.online_tab_body.pack_forget()
            self.lan_tab_body.pack(fill='x')
            self.tab_lan_btn.set(kind='primary')
            self.tab_online_btn.set(kind='soft')
            if not self.get_status().get('role') and not self.has_scanned:
                self._on_scan()
        if self.active_view == 'browser':
            self._center()

    def _switch_view(self, view_name):
        if self.active_view == view_name:
            return
        self.active_view = view_name
        if view_name == 'lobby':
            self.browser_view.pack_forget()
            self.lobby_view.pack(fill='x', before=self.leave_btn.master)
        else:
            self.lobby_view.pack_forget()
            self.browser_view.pack(fill='x', before=self.leave_btn.master)
        self._center()

    def _center(self):
        self.top.update_idletasks()
        if self.root.state() == 'withdrawn':
            monitor = win32api.MonitorFromPoint((0, 0), win32con.MONITOR_DEFAULTTOPRIMARY)
        else:
            monitor = win32api.MonitorFromPoint((self.root.winfo_rootx(), self.root.winfo_rooty()),
                                               win32con.MONITOR_DEFAULTTONEAREST)
        left, upper, right, bottom = win32api.GetMonitorInfo(monitor)['Work']
        w, h = self.top.winfo_reqwidth(), self.top.winfo_reqheight()
        x = left + max(0, (right - left - w) // 2)
        y = upper + max(0, (bottom - upper - h) // 2)
        self.top.geometry(f'+{x}+{y}')
        self.top.lift()
        self.top.focus_force()

    def _refresh(self):
        if not self.alive():
            return
        status = self.get_status()
        role = status.get('role', '')
        addr = status.get('address', '')
        guide_allowed = status.get('guide_allowed', True)
        roster = status.get('roster') or {}

        if not role:
            self._switch_view('browser')
            if self.browser_tab == 'online':
                self.status_var.set('当前：在线联机大厅（公开房间点击即进；私密房间输入 6 位房间号即可加入）')
            else:
                self.status_var.set('当前：局域网大厅（扫描同一 Wi-Fi 下的房间，或切换到「在线房间」跨网联机）')
            self.status_label.configure(fg=MUTED)
            self.leave_btn.set(enabled=False)
            self._refresh_browser()
        else:
            self._switch_view('lobby')
            self.leave_btn.set(enabled=True)
            tag = '允许辅助线' if guide_allowed else '禁用辅助线'
            is_online = bool(status.get('is_online') or roster.get('is_online'))
            members = roster.get('members') or []
            seats = roster.get('seats') or [None, None]
            my_id = roster.get('my_id', '')
            started = bool(roster.get('match_started', False))
            room_name = roster.get('room') or '黑8房间'
            net_tag = '在线跨网' if is_online else '局域网'
            role_label = '房主' if role == 'host' else '成员'
            state_label = '对局进行中' if started else '选座准备中'
            self.status_var.set(f'[{net_tag}] 房间「{room_name}」· {role_label} · {state_label} · {len(members)} 人在线 · {tag}')
            self.status_label.configure(fg=ACCENT if started else GOLD)
            if is_online:
                is_priv = bool(status.get('is_private') or roster.get('is_private'))
                vis_tag = '🔒 私密房间 · 仅凭此 6 位房间号加入' if is_priv else '🌐 公开房间 · 已展示在在线大厅，也可凭房号加入'
                self.room_addr_var.set(f'在线房间号: {addr}（{vis_tag}）')
                self.copy_btn.set('复制房间号', enabled=bool(addr))
            else:
                self.room_addr_var.set(f'房间地址: {addr}')
                self.copy_btn.set('复制房间地址', enabled=bool(addr))

            members_map = {m['id']: m for m in members}
            for idx in (0, 1):
                cid = seats[idx]
                if cid and cid in members_map:
                    m = members_map[cid]
                    is_me = (cid == my_id)
                    self._seat_is_me[idx] = is_me
                    av_tok = sanitize_avatar(m.get('avatar'))
                    border = SELF_COLOR if is_me else OPP_COLOR
                    av_key = (av_tok, border)
                    if self.seat_avatar_keys[idx] != av_key:
                        self.seat_avatar_keys[idx] = av_key
                        photo = avatar_photo(av_tok, 34, self.top, border_color=border, border_width=2, bg_hex=BG)
                        self.seat_avatar_photos[idx] = photo
                        self.seat_avatar_labels[idx].configure(image=photo)
                    display = f'{m["name"]} (你 · 点此改资料)' if is_me else m['name']
                    self.seat_name_vars[idx].set(display)
                    self.seat_name_labels[idx].configure(fg=SELF_COLOR if is_me else OPP_COLOR,
                                                         cursor='hand2' if is_me else 'arrow')
                    self.seat_avatar_labels[idx].configure(cursor='hand2' if is_me else 'arrow')
                    if is_me:
                        self.seat_action_btns[idx].set('站起观战', 'soft', enabled=not started)
                    else:
                        self.seat_action_btns[idx].set('已入座', 'off', enabled=False)
                    if role == 'host' and not is_me:
                        self.seat_kick_btns[idx].pack(side='right', padx=(4, 0))
                        self.seat_kick_btns[idx].set('移回观战', 'ghost', enabled=not started)
                    else:
                        self.seat_kick_btns[idx].pack_forget()
                else:
                    self._seat_is_me[idx] = False
                    av_key = (EMPTY_AVATAR, '#2c4740')
                    if self.seat_avatar_keys[idx] != av_key:
                        self.seat_avatar_keys[idx] = av_key
                        photo = avatar_photo(EMPTY_AVATAR, 34, self.top, border_color='#2c4740', border_width=1, bg_hex=BG)
                        self.seat_avatar_photos[idx] = photo
                        self.seat_avatar_labels[idx].configure(image=photo)
                    self.seat_name_vars[idx].set('空位（等待入座）')
                    self.seat_name_labels[idx].configure(fg=MUTED, cursor='arrow')
                    self.seat_avatar_labels[idx].configure(cursor='arrow')
                    self.seat_action_btns[idx].set(f'坐 {idx + 1} 号位', 'on', enabled=not started)
                    self.seat_kick_btns[idx].pack_forget()

            seated_ids = {cid for cid in seats if cid}
            spectators = [m for m in members if m['id'] not in seated_ids]
            self.spec_title_var.set(f'观战席（{len(spectators)} 人，点击自己头像/昵称可修改资料）')
            spec_sig = tuple((m['id'], m['name'], sanitize_avatar(m.get('avatar')), m['id'] == my_id) for m in spectators)
            if spec_sig != self._spec_sig:
                self._spec_sig = spec_sig
                for child in self.spec_chips_frame.winfo_children():
                    child.destroy()
                self._spec_photos = []
                if not spectators:
                    tk.Label(self.spec_chips_frame, text='暂无观战成员（点击「站起观战」或让更多好友加入即可观战）',
                             font=(FONT, 9), fg=MUTED, bg=CARD, anchor='w').pack(fill='x')
                else:
                    row_frame = None
                    for i, m in enumerate(spectators):
                        if i % 3 == 0:
                            row_frame = tk.Frame(self.spec_chips_frame, bg=CARD)
                            row_frame.pack(fill='x', pady=(0, 4))
                        is_me = (m['id'] == my_id)
                        chip_bg = '#1b3830' if is_me else BG
                        chip = tk.Frame(row_frame, bg=chip_bg, padx=6, pady=4,
                                        highlightthickness=1, highlightbackground=SELF_COLOR if is_me else '#263d36')
                        chip.pack(side='left', padx=(0, 6))
                        photo = avatar_photo(sanitize_avatar(m.get('avatar')), 24, self.top,
                                             border_color=SELF_COLOR if is_me else MUTED, border_width=1, bg_hex=chip_bg)
                        self._spec_photos.append(photo)
                        av_w = tk.Label(chip, image=photo, bg=chip_bg, bd=0, cursor='hand2' if is_me else 'arrow')
                        av_w.pack(side='left', padx=(0, 5))
                        nm_txt = f'{m["name"]} (你)' if is_me else m['name']
                        nm_w = tk.Label(chip, text=nm_txt, font=(FONT, 8, 'bold' if is_me else 'normal'),
                                        fg=SELF_COLOR if is_me else TEXT, bg=chip_bg,
                                        cursor='hand2' if is_me else 'arrow')
                        nm_w.pack(side='left')
                        if is_me:
                            for w in (chip, av_w, nm_w):
                                w.bind('<ButtonRelease-1>', lambda e: self._on_edit_profile())

            if role == 'host':
                both_seated = bool(seats[0] and seats[1])
                self.start_match_btn.pack(side='left')
                self.return_lobby_btn.pack(side='left', padx=(8, 0))
                self.start_match_btn.set('对局进行中' if started else '开始对局', 'primary' if (both_seated and not started) else 'off',
                                         enabled=(both_seated and not started))
                self.return_lobby_btn.set('结束并返回选座', 'soft', enabled=started)
            else:
                self.start_match_btn.pack_forget()
                self.return_lobby_btn.pack_forget()

            if self.lobby_chat_view is not None and self.get_chat_history is not None:
                self.lobby_chat_view.sync(self.get_chat_history())

            # Auto-close lobby dialog for guests when the host starts the match so the table is clear!
            if started and not self.last_match_started and role == 'guest':
                self.last_match_started = True
                self.close()
                return
            self.last_match_started = started

        self.top.after(350, self._refresh)

    def _refresh_browser(self):
        if self.browser_tab == 'online':
            self._refresh_online_browser()
            return
        rooms = self.scanner.rooms()
        scanning = self.scanner.scanning
        if scanning:
            self.scan_btn.set('扫描中…', 'off', enabled=False)
            self.scan_hint_var.set('正在主动探测同一 Wi-Fi / 局域网网段，请稍候约 1 秒…')
        else:
            self.scan_btn.set('扫描房间', 'on', enabled=True)
            if rooms:
                self.scan_hint_var.set(f'已发现 {len(rooms)} 个可加入的局域网房间（双击或点「加入所选」）')
            elif self.has_scanned:
                self.scan_hint_var.set('暂未发现房间：请确认对方已建房并允许防火墙，或手动输入房主真实局域网 IP')
        if rooms != self.discovered or self.room_list.size() == 0:
            selected = self.room_list.curselection()
            selected_id = self.discovered[selected[0]].host_id if (selected and selected[0] < len(self.discovered)) else None
            self.discovered = rooms
            self.room_list.delete(0, 'end')
            if not rooms:
                placeholder = '  正在扫描局域网房间…' if scanning else '  暂未发现局域网房间（点右上角「扫描房间」刷新，或下方手动输入 IP）'
                self.room_list.insert('end', placeholder)
            else:
                for idx, room in enumerate(rooms):
                    guide_str = '允许辅助线' if room.guide_allowed else '禁用辅助线'
                    stage = '对战中(可观战)' if room.started else '选座中'
                    self.room_list.insert('end', f'  {room.room} [{room.ip}:{room.port}] · {room.members}人 · {stage} · {guide_str}')
                    if room.host_id == selected_id:
                        self.room_list.selection_set(idx)

    def _refresh_online_browser(self):
        rooms = self.online_scanner.rooms()
        scanning = self.online_scanner.scanning
        err = self.online_scanner.last_error
        if scanning:
            self.online_scan_btn.set('刷新中…', 'off', enabled=False)
            self.online_scan_hint_var.set('正在从在线大厅节点拉取公开房间列表，请稍候…')
        else:
            self.online_scan_btn.set('刷新大厅', 'on', enabled=True)
            if err:
                self.online_scan_hint_var.set(f'在线大厅连接失败：{err}')
            elif rooms:
                self.online_scan_hint_var.set(f'当前在线大厅共有 {len(rooms)} 个公开房间（双击或点「加入所选」直接进入）')
            elif self.has_scanned_online:
                self.online_scan_hint_var.set('当前暂无公开在线房间：可直接创建公开房间，或在下方输入好友的私密 6 位房间号')
        if rooms != self.online_discovered or self.online_room_list.size() == 0:
            selected = self.online_room_list.curselection()
            selected_code = (
                self.online_discovered[selected[0]].code
                if (selected and selected[0] < len(self.online_discovered))
                else None
            )
            self.online_discovered = rooms
            self.online_room_list.delete(0, 'end')
            if not rooms:
                placeholder = (
                    '  正在刷新在线大厅公开房间…'
                    if scanning
                    else '  暂无公开在线房间（点击右上角「刷新大厅」，或在下方输入 6 位房间号加入私密房间）'
                )
                self.online_room_list.insert('end', placeholder)
            else:
                for idx, room in enumerate(rooms):
                    guide_str = '允许辅助线' if room.guide_allowed else '禁用辅助线'
                    stage = '对战中(可观战)' if room.started else '等待入座'
                    self.online_room_list.insert(
                        'end',
                        f'  🌐 {room.room} [房号 {room.code}] · 房主 {room.host_name} · {room.members}人 · {stage} · {guide_str}',
                    )
                    if room.code == selected_code:
                        self.online_room_list.selection_set(idx)

    def _on_scan(self):
        self.has_scanned = True
        self.scanner.scan_now()
        if hasattr(self, 'scan_btn'):
            self.scan_btn.set('扫描中…', 'off', enabled=False)
            self.scan_hint_var.set('正在主动探测同一 Wi-Fi / 局域网网段，请稍候约 1 秒…')

    def _on_scan_online(self):
        self.has_scanned_online = True
        self.online_scanner.scan_now()
        if hasattr(self, 'online_scan_btn'):
            self.online_scan_btn.set('刷新中…', 'off', enabled=False)
            self.online_scan_hint_var.set('正在从在线大厅节点拉取公开房间列表，请稍候…')

    def _on_host(self):
        name = self.room_var.get().strip() or default_room_name()
        ok, message = self.callbacks['host'](name, bool(self.guide_allowed_var.get()))
        if not ok:
            messagebox.showerror('创建房间失败', message, parent=self.top)

    def _on_host_online(self):
        cb = self.callbacks.get('host_online')
        if not cb:
            return
        name = self.room_var.get().strip() or default_room_name()
        is_private = bool(self.online_private_var.get())
        self.online_host_btn.set('正在连接在线节点…', 'off', enabled=False)
        self.top.update()
        try:
            ok, message = cb(name, bool(self.guide_allowed_var.get()), is_private)
        finally:
            if self.alive():
                self.online_host_btn.set('🌍 创建在线房间', 'primary', enabled=True)
        if not ok and self.alive():
            messagebox.showerror('创建在线房间失败', message, parent=self.top)

    def _join_online_code(self, code: str):
        cb = self.callbacks.get('join_online')
        if not cb:
            return
        self.online_join_btn.set('加入中…', 'off', enabled=False)
        self.online_join_sel_btn.set('加入中…', 'off', enabled=False)
        self.top.update()
        try:
            ok, message = cb(code)
        finally:
            if self.alive():
                self.online_join_btn.set('按房号加入', 'soft', enabled=True)
                self.online_join_sel_btn.set('加入所选', 'primary', enabled=True)
        if not ok and self.alive():
            messagebox.showerror('加入在线房间失败', message, parent=self.top)

    def _on_join_online_selected(self):
        selected = self.online_room_list.curselection()
        if not selected or not self.online_discovered or selected[0] >= len(self.online_discovered):
            messagebox.showinfo('加入在线房间', '请先在公开大厅列表中选择一个房间，或在下方输入 6 位房间号加入。', parent=self.top)
            return
        room = self.online_discovered[selected[0]]
        self._join_online_code(room.code)

    def _on_join_online(self):
        code = self.room_code_var.get().strip()
        if not code:
            messagebox.showinfo('加入在线房间', '请输入房主发给你的 6 位数字房间号，或在上方公开大厅列表中直接双击房间加入。', parent=self.top)
            return
        self._join_online_code(code)

    def _on_copy_addr(self):
        status = self.get_status()
        addr = status.get('address', '')
        if not addr:
            return
        self.top.clipboard_clear()
        self.top.clipboard_append(addr)
        if status.get('is_online'):
            self.status_var.set(f'已复制在线房间号 {addr}，直接发给好友即可跨网加入！')
        else:
            self.status_var.set(f'已复制房间地址 {addr}，直接发给局域网好友即可加入')

    def _on_join_selected(self):
        selected = self.room_list.curselection()
        if not selected or not self.discovered or selected[0] >= len(self.discovered):
            messagebox.showinfo('加入房间', '请先在列表中选择一个发现的房间，或直接输入房主 IP 连接。', parent=self.top)
            return
        room = self.discovered[selected[0]]
        self._connect(room.ip, room.port)

    def _on_join_manual(self):
        try:
            host, port = parse_address(self.ip_entry_var.get(), DEFAULT_GAME_PORT)
        except ValueError as exc:
            messagebox.showwarning('地址格式错误', str(exc), parent=self.top)
            return
        self._connect(host, port)

    def _connect(self, host: str, port: int):
        ok, message = self.callbacks['join'](host, port)
        if not ok:
            messagebox.showerror('连接失败', message, parent=self.top)

    def _on_seat_toggle(self, seat_idx: int):
        roster = self.get_status().get('roster') or {}
        seats = roster.get('seats') or [None, None]
        my_id = roster.get('my_id', '')
        if seats[seat_idx] == my_id:
            self.callbacks['stand'](None)
        elif seats[seat_idx] is None:
            self.callbacks['sit'](seat_idx)

    def _on_kick_seat(self, seat_idx: int):
        roster = self.get_status().get('roster') or {}
        seats = roster.get('seats') or [None, None]
        target = seats[seat_idx]
        if target:
            self.callbacks['stand'](target)

    def _on_start_match(self):
        if self.callbacks['start_match']():
            self.last_match_started = True
            self.close()

    def _on_return_lobby(self):
        self.callbacks['return_lobby']()

    def _on_send_danmaku(self, event=None):
        text = self.dialog_danmaku_var.get().strip()
        if not text:
            return
        if self.callbacks['send_danmaku'](text):
            self.dialog_danmaku_var.set('')

    def _on_click_seat_profile(self, seat_idx: int):
        if 0 <= seat_idx < len(self._seat_is_me) and self._seat_is_me[seat_idx]:
            self._on_edit_profile()

    def _on_edit_profile(self):
        cb = self.callbacks.get('edit_profile')
        if cb:
            cb()

    def _on_leave(self):
        self.callbacks['leave']()
        self.last_match_started = False
        self._switch_view('browser')
        if self.browser_tab == 'lan':
            self._on_scan()
        else:
            self._on_scan_online()

    def sync_chat(self, entries: list[dict]):
        if self.alive() and self.lobby_chat_view is not None:
            self.lobby_chat_view.sync(entries)

    def alive(self) -> bool:
        return self.top is not None and self.top.winfo_exists()

    def close(self):
        self.scanner.close()
        self.online_scanner.close()
        if self.alive():
            self.top.destroy()
        self.top = None


def ask_profile(
    root,
    initial_name: str = '',
    initial_avatar: str = DEFAULT_AVATAR,
    *,
    title: str = '设置摸鱼台球资料',
    first_time: bool = False,
) -> tuple[str, str] | None:
    """Modal dialog to choose nickname and circular avatar (presets or local image upload).

    Returns ``(nickname, avatar_token)``, or ``None`` if cancelled when ``first_time=False``.
    """
    default_name = (initial_name or '').strip()[:16] or random_positive_nickname()
    state = {
        'name': default_name,
        'avatar': sanitize_avatar(initial_avatar),
        'confirmed': False,
    }

    dialog = tk.Toplevel(root)
    dialog.withdraw()
    dialog.title(title)
    dialog.configure(bg=BG)
    dialog.resizable(False, False)
    dialog.attributes('-topmost', True)
    try:
        dialog.iconbitmap(str(card.LOGO.with_suffix('.ico')))
    except tk.TclError:
        pass

    shell = tk.Frame(dialog, bg=BG, padx=22, pady=18)
    shell.pack(fill='both', expand=True)

    heading = '欢迎来到摸鱼台球！先设置你的头像和昵称' if first_time else '修改头像与昵称'
    sub = '仅首次打开需要设置，后续随时点击自己的头像/昵称即可更换' if first_time else '修改后会立刻同步到当前牌桌和局域网房间'
    tk.Label(shell, text=heading, font=(FONT, 12, 'bold'), fg=TEXT, bg=BG).pack(anchor='w')
    tk.Label(shell, text=sub, font=(FONT, 8), fg=MUTED, bg=BG).pack(anchor='w', pady=(3, 14))

    # Live preview + Nickname input card
    top_card = tk.Frame(shell, bg=CARD, padx=14, pady=12, highlightthickness=1, highlightbackground='#263d36')
    top_card.pack(fill='x', pady=(0, 12))

    preview_lbl = tk.Label(top_card, bg=CARD, bd=0)
    preview_lbl.pack(side='left', padx=(0, 14))

    right_col = tk.Frame(top_card, bg=CARD)
    right_col.pack(side='left', fill='both', expand=True)
    tk.Label(right_col, text='你的昵称（最多 16 字）', font=(FONT, 8), fg=MUTED, bg=CARD).pack(anchor='w', pady=(0, 4))
    name_row = tk.Frame(right_col, bg=CARD)
    name_row.pack(fill='x', pady=(0, 8))
    name_var = tk.StringVar(dialog, value=default_name)
    entry = tk.Entry(name_row, textvariable=name_var, font=(FONT, 11, 'bold'), bg=BG, fg=SELF_COLOR,
                     insertbackground=SELF_COLOR, relief='flat', bd=6, width=18)
    entry.pack(side='left', fill='x', expand=True)

    def reroll_name():
        name_var.set(random_positive_nickname(exclude=name_var.get().strip()))

    Pill(name_row, '🎲 换一个', reroll_name, 'soft', padx=8, pady=5, font_size=8).pack(side='left', padx=(6, 0))

    upload_row = tk.Frame(right_col, bg=CARD)
    upload_row.pack(fill='x')

    photo_refs = {'preview': None, 'presets': []}
    preset_frames = {}

    def refresh_preview():
        photo = avatar_photo(state['avatar'], 68, dialog, border_color=SELF_COLOR, border_width=3, bg_hex=CARD)
        photo_refs['preview'] = photo
        preview_lbl.configure(image=photo)
        for key, frame in preset_frames.items():
            selected = (state['avatar'] == f'preset:{key}')
            frame.configure(
                highlightbackground=SELF_COLOR if selected else '#263d36',
                highlightthickness=2 if selected else 1,
                bg='#1c3a32' if selected else BG,
            )
            for child in frame.winfo_children():
                child.configure(bg='#1c3a32' if selected else BG)

    def pick_preset(key):
        state['avatar'] = f'preset:{key}'
        refresh_preview()

    def upload_custom():
        path = filedialog.askopenfilename(
            parent=dialog,
            title='选择本地头像图片',
            filetypes=[('图片文件', '*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.gif'), ('所有文件', '*.*')],
        )
        if not path:
            return
        try:
            state['avatar'] = load_avatar_from_file(path)
        except Exception as exc:
            messagebox.showerror('读取图片失败', f'无法读取该图片：{exc}', parent=dialog)
            return
        refresh_preview()

    Pill(upload_row, '上传本地头像…', upload_custom, 'on', padx=10, pady=4, font_size=8).pack(side='left')
    tk.Label(upload_row, text='支持 PNG / JPG / WebP', font=(FONT, 8), fg=MUTED, bg=CARD).pack(side='left', padx=(8, 0))

    # Preset gallery (4x2)
    grid_card = tk.Frame(shell, bg=CARD, padx=12, pady=10, highlightthickness=1, highlightbackground='#263d36')
    grid_card.pack(fill='x', pady=(0, 14))
    tk.Label(grid_card, text='或直接选择一款摸鱼头像：', font=(FONT, 9), fg=MUTED, bg=CARD).pack(anchor='w', pady=(0, 8))
    grid = tk.Frame(grid_card, bg=CARD)
    grid.pack(fill='x')

    for idx, (key, label, _, _) in enumerate(PRESET_AVATARS):
        r, c = divmod(idx, 4)
        grid.columnconfigure(c, weight=1, uniform='av')
        cell = tk.Frame(grid, bg=BG, padx=8, pady=6, cursor='hand2',
                        highlightthickness=1, highlightbackground='#263d36')
        cell.grid(row=r, column=c, padx=4, pady=4, sticky='ew')
        photo = avatar_photo(f'preset:{key}', 42, dialog, border_color='#33574d', border_width=1, bg_hex=BG)
        photo_refs['presets'].append(photo)
        img_lbl = tk.Label(cell, image=photo, bg=BG, bd=0, cursor='hand2')
        img_lbl.pack()
        txt_lbl = tk.Label(cell, text=label, font=(FONT, 8), fg=TEXT, bg=BG, cursor='hand2')
        txt_lbl.pack(pady=(3, 0))
        for w in (cell, img_lbl, txt_lbl):
            w.bind('<ButtonRelease-1>', lambda e, k=key: pick_preset(k))
        preset_frames[key] = cell

    refresh_preview()

    def confirm(event=None):
        cleaned = name_var.get().strip()[:16]
        if cleaned:
            state['name'] = cleaned
        state['confirmed'] = True
        dialog.destroy()

    def cancel(event=None):
        state['confirmed'] = False
        dialog.destroy()

    footer = tk.Frame(shell, bg=BG)
    footer.pack(fill='x')
    ok_text = '保存并进入' if first_time else '保存修改'
    cancel_text = '使用默认' if first_time else '取消'
    Pill(footer, ok_text, confirm, 'primary', bold=True, padx=18, pady=7, font_size=9).pack(side='right')
    Pill(footer, cancel_text, cancel, 'ghost', padx=12, pady=7, font_size=9).pack(side='right', padx=(0, 8))

    entry.bind('<Return>', confirm)
    dialog.bind('<Escape>', cancel)
    dialog.protocol('WM_DELETE_WINDOW', cancel)
    dialog.update_idletasks()
    monitor = win32api.MonitorFromPoint((0, 0), win32con.MONITOR_DEFAULTTOPRIMARY)
    left, upper, right, bottom = win32api.GetMonitorInfo(monitor)['Work']
    w, h = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
    x = left + max(0, (right - left - w) // 2)
    y = upper + max(0, (bottom - upper - h) // 2)
    dialog.geometry(f'+{x}+{y}')
    dialog.deiconify()
    dialog.lift()
    dialog.focus_force()
    entry.focus_set()
    entry.selection_range(0, 'end')
    dialog.grab_set()
    root.wait_window(dialog)
    if not state['confirmed'] and not first_time:
        return None
    return state['name'], state['avatar']


def ask_nickname(root, initial: str = '', *, title: str = '设置台球昵称') -> str:
    """Backward-compatible wrapper around :func:`ask_profile`."""
    res = ask_profile(root, initial, DEFAULT_AVATAR, title=title, first_time=True)
    return res[0] if res else (initial or '桌球高手')


def ask_startup_mode(
    root,
    nickname: str,
    avatar: str,
    on_edit_profile=None,
    *,
    is_startup: bool = True,
    in_game: bool = False,
) -> str | None:
    """Mode launcher modal shown after login (or when clicking Mode in toolbar).

    Returns ``'ai'``, ``'lan'``, ``'pvp'``, ``'classic'``, or ``None`` if closed.
    """
    state = {'choice': None, 'name': nickname, 'avatar': sanitize_avatar(avatar)}

    dialog = tk.Toplevel(root)
    dialog.withdraw()
    dialog.title('摸鱼台球 · 选择游戏模式')
    dialog.configure(bg=BG)
    dialog.resizable(False, False)
    dialog.attributes('-topmost', True)
    try:
        dialog.iconbitmap(str(card.LOGO.with_suffix('.ico')))
    except tk.TclError:
        pass

    shell = tk.Frame(dialog, bg=BG, padx=22, pady=18)
    shell.pack(fill='both', expand=True)

    # Top header with clickable self avatar & nickname
    header = tk.Frame(shell, bg=BG)
    header.pack(fill='x', pady=(0, 14))

    title_col = tk.Frame(header, bg=BG)
    title_col.pack(side='left')
    tk.Label(title_col, text='摸鱼台球', font=(FONT, 15, 'bold'), fg=TEXT, bg=BG).pack(anchor='w')
    tk.Label(title_col, text='请选择要进入的对战模式', font=(FONT, 9), fg=MUTED, bg=BG).pack(anchor='w', pady=(2, 0))

    prof_chip = tk.Frame(header, bg=CARD, padx=10, pady=6, cursor='hand2',
                         highlightthickness=1, highlightbackground='#2b4c42')
    prof_chip.pack(side='right')
    prof_photo_ref = {'photo': None}
    prof_av_lbl = tk.Label(prof_chip, bg=CARD, bd=0, cursor='hand2')
    prof_av_lbl.pack(side='left', padx=(0, 8))
    prof_text_col = tk.Frame(prof_chip, bg=CARD, cursor='hand2')
    prof_text_col.pack(side='left')
    prof_name_var = tk.StringVar(dialog, value=state['name'])
    prof_name_lbl = tk.Label(prof_text_col, textvariable=prof_name_var, font=(FONT, 9, 'bold'),
                             fg=SELF_COLOR, bg=CARD, anchor='w', cursor='hand2')
    prof_name_lbl.pack(anchor='w')
    prof_hint_lbl = tk.Label(prof_text_col, text='点此修改头像/昵称', font=(FONT, 7),
                             fg=MUTED, bg=CARD, anchor='w', cursor='hand2')
    prof_hint_lbl.pack(anchor='w')

    def paint_profile():
        photo = avatar_photo(state['avatar'], 36, dialog, border_color=SELF_COLOR, border_width=2, bg_hex=CARD)
        prof_photo_ref['photo'] = photo
        prof_av_lbl.configure(image=photo)
        prof_name_var.set(state['name'])

    def handle_edit(event=None):
        dialog.grab_release()
        if on_edit_profile:
            updated = on_edit_profile()
            if updated:
                state['name'], state['avatar'] = updated
                paint_profile()
        if dialog.winfo_exists():
            dialog.lift()
            dialog.focus_force()
            dialog.grab_set()

    for w in (prof_chip, prof_av_lbl, prof_text_col, prof_name_lbl, prof_hint_lbl):
        w.bind('<ButtonRelease-1>', handle_edit)
    paint_profile()

    # Three prominent mode cards: AI, LAN 8-ball, Cross-Network Online 8-ball
    cards = tk.Frame(shell, bg=BG)
    cards.pack(fill='x', pady=(0, 12))
    cards.columnconfigure(0, weight=1, uniform='modecard')
    cards.columnconfigure(1, weight=1, uniform='modecard')
    cards.columnconfigure(2, weight=1, uniform='modecard')

    def pick(choice):
        state['choice'] = choice
        dialog.destroy()

    def make_mode_card(col, icon_text, title_text, desc_text, badge_text, accent_fg, choice):
        card_f = tk.Frame(cards, bg=CARD, padx=14, pady=14, cursor='hand2',
                          highlightthickness=2, highlightbackground='#263d36')
        pad_l = 0 if col == 0 else 6
        pad_r = 0 if col == 2 else 6
        card_f.grid(row=0, column=col, sticky='nsew', padx=(pad_l, pad_r))
        top_r = tk.Frame(card_f, bg=CARD, cursor='hand2')
        top_r.pack(fill='x', pady=(0, 8))
        ico = tk.Label(top_r, text=icon_text, font=(FONT, 18), fg=accent_fg, bg=CARD, cursor='hand2')
        ico.pack(side='left')
        badge = tk.Label(top_r, text=badge_text, font=(FONT, 7, 'bold'), fg=BG, bg=accent_fg,
                         padx=6, pady=2, cursor='hand2')
        badge.pack(side='right', anchor='n')
        ttl = tk.Label(card_f, text=title_text, font=(FONT, 11, 'bold'), fg=TEXT, bg=CARD, anchor='w', cursor='hand2')
        ttl.pack(fill='x', pady=(0, 4))
        dsc = tk.Label(card_f, text=desc_text, font=(FONT, 8), fg=MUTED, bg=CARD,
                       wraplength=160, justify='left', anchor='w', cursor='hand2')
        dsc.pack(fill='x', pady=(0, 12))
        btn = Pill(card_f, f'进入{title_text}', lambda c=choice: pick(c),
                   'primary' if choice == 'online' else 'on', bold=True, padx=10, pady=5, font_size=8)
        btn.pack(anchor='w')

        def on_enter(e):
            card_f.configure(highlightbackground=accent_fg)

        def on_leave(e):
            card_f.configure(highlightbackground='#263d36')

        for w in (card_f, top_r, ico, badge, ttl, dsc):
            w.bind('<Enter>', on_enter)
            w.bind('<Leave>', on_leave)
            w.bind('<ButtonRelease-1>', lambda e, c=choice: pick(c))

    make_mode_card(
        0, '🎱', '人机对战',
        '标准中式黑8规则，单人随时挑战电脑 AI，练习走位与加塞。',
        '单人模式', SELF_COLOR, 'ai',
    )
    make_mode_card(
        1, '📡', '局域网黑8',
        '扫描同一 Wi-Fi 下的房间，低延迟多人选座对战与观战弹幕。',
        '同网联机', GOLD, 'lan',
    )
    make_mode_card(
        2, '🌍', '在线联机黑8',
        '跨网络 6 位房间号联机，不同城市/不同 Wi-Fi 也能一起打黑8。',
        '跨网联机', ACCENT, 'online',
    )

    # Subtle secondary row for extra modes + exit/cancel
    footer = tk.Frame(shell, bg=BG)
    footer.pack(fill='x')
    Pill(footer, '本地双人黑8', lambda: pick('pvp'), 'ghost', padx=8, pady=4, font_size=8).pack(side='left')
    Pill(footer, '经典图标清台', lambda: pick('classic'), 'ghost', padx=8, pady=4, font_size=8).pack(side='left', padx=(4, 0))
    if in_game:
        Pill(footer, '返回桌面待机', lambda: pick('standby'), 'ghost', padx=8, pady=4, font_size=8).pack(side='left', padx=(4, 0))
    close_txt = '退出软件' if is_startup else '取消'
    Pill(footer, close_txt, lambda: pick(None), 'soft', padx=12, pady=5, font_size=8).pack(side='right')

    dialog.bind('<Escape>', lambda e: pick(None))
    dialog.protocol('WM_DELETE_WINDOW', lambda: pick(None))
    dialog.update_idletasks()
    monitor = win32api.MonitorFromPoint((0, 0), win32con.MONITOR_DEFAULTTOPRIMARY)
    left, upper, right, bottom = win32api.GetMonitorInfo(monitor)['Work']
    w, h = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
    x = left + max(0, (right - left - w) // 2)
    y = upper + max(0, (bottom - upper - h) // 2)
    dialog.geometry(f'+{x}+{y}')
    dialog.deiconify()
    dialog.lift()
    dialog.focus_force()
    dialog.grab_set()
    root.wait_window(dialog)
    return state['choice']


class AutoUpdateDialog:
    """One-click self-update dialog: shows available release, progress bar, and optional online feed URL."""

    def __init__(self, root, current_version, info, online_url, callbacks, *, on_dismiss=None):
        self.root = root
        self.current_version = current_version
        self.info = info
        self.callbacks = callbacks
        self.on_dismiss = on_dismiss
        self.downloading = False
        self.top = tk.Toplevel(root)
        self.top.title('摸鱼台球 · 在线更新')
        self.top.configure(bg=BG)
        if root.state() != 'withdrawn':
            self.top.transient(root)
        else:
            self.top.attributes('-topmost', True)
        self.top.resizable(False, False)
        try:
            self.top.iconbitmap(str(card.LOGO.with_suffix('.ico')))
        except tk.TclError:
            pass
        self._build(online_url)
        self.top.protocol('WM_DELETE_WINDOW', self.close)
        self.top.bind('<Escape>', lambda event: self.close())
        self._center()

    def _build(self, online_url):
        shell = tk.Frame(self.top, bg=BG, padx=18, pady=16)
        shell.pack(fill='both', expand=True)

        header = tk.Frame(shell, bg=BG)
        header.pack(fill='x', pady=(0, 10))
        tk.Label(header, text='摸鱼台球 · 在线更新', font=(FONT, 12, 'bold'), fg=TEXT, bg=BG).pack(side='left')
        tk.Label(header, text=f'当前版本 v{self.current_version}', font=(NUMBERS, 9), fg=MUTED, bg=BG).pack(side='right')

        info_card = tk.Frame(shell, bg=CARD, padx=12, pady=10, highlightthickness=1, highlightbackground='#263d36')
        info_card.pack(fill='x', pady=(0, 10))

        self.headline_var = tk.StringVar(self.top)
        self.headline_lbl = tk.Label(info_card, textvariable=self.headline_var, font=(FONT, 10, 'bold'),
                                     fg=SELF_COLOR, bg=CARD, anchor='w', justify='left')
        self.headline_lbl.pack(fill='x', pady=(0, 6))

        self.notes_var = tk.StringVar(self.top)
        tk.Label(info_card, textvariable=self.notes_var, font=(FONT, 9), fg=TEXT, bg=CARD,
                 wraplength=430, justify='left', anchor='w').pack(fill='x', pady=(0, 8))

        self.progress = ttk.Progressbar(info_card, mode='determinate', maximum=100,
                                        style='Update.Horizontal.TProgressbar', length=430)
        self.progress.pack(fill='x', pady=(0, 4))
        self.progress_var = tk.StringVar(self.top, value='')
        tk.Label(info_card, textvariable=self.progress_var, font=(FONT, 8), fg=MUTED, bg=CARD,
                 anchor='w').pack(fill='x')
        target_path_txt = sys.executable if getattr(sys, 'frozen', False) else '当前运行的 摸鱼台球.exe 原位置'
        tk.Label(info_card, text=f'原地覆盖位置：{target_path_txt}', font=(FONT, 8), fg='#769c92', bg=CARD,
                 wraplength=430, justify='left', anchor='w').pack(fill='x', pady=(4, 0))

        btn_row = tk.Frame(info_card, bg=CARD)
        btn_row.pack(fill='x', pady=(8, 0))
        self.install_btn = Pill(btn_row, '立即更新并覆盖原文件', self._on_install, 'primary',
                                bold=True, padx=14, pady=6, font_size=9)
        self.install_btn.pack(side='left')
        self.recheck_btn = Pill(btn_row, '重新检查', self._on_recheck, 'soft', padx=10, pady=6, font_size=9)
        self.recheck_btn.pack(side='left', padx=(8, 0))

        # Optional online feed URL config (works alongside zero-config LAN auto-update).
        url_card = tk.Frame(shell, bg=CARD, padx=12, pady=10, highlightthickness=1, highlightbackground='#263d36')
        url_card.pack(fill='x', pady=(0, 10))
        tk.Label(url_card, text='更新方式：默认自动同步同 Wi-Fi 内新版摸鱼台球，也可配置在线 update.json 地址',
                 font=(FONT, 8), fg=MUTED, bg=CARD, anchor='w').pack(fill='x', pady=(0, 6))
        urow = tk.Frame(url_card, bg=CARD)
        urow.pack(fill='x')
        self.url_var = tk.StringVar(self.top, value=online_url or '')
        u_entry = tk.Entry(urow, textvariable=self.url_var, font=(NUMBERS, 8), bg=BG, fg=TEXT,
                           insertbackground=TEXT, relief='flat', bd=4, width=40)
        u_entry.pack(side='left', fill='x', expand=True)
        Pill(urow, '保存并检查', self._on_save_url, 'soft', padx=10, pady=4, font_size=8).pack(side='left', padx=(6, 0))

        footer = tk.Frame(shell, bg=BG)
        footer.pack(fill='x')
        Pill(footer, '关闭', self.close, 'ghost', padx=12, pady=5, font_size=8).pack(side='right')
        self.set_info(self.info)

    def _center(self):
        self.top.update_idletasks()
        if self.root.state() == 'withdrawn':
            monitor = win32api.MonitorFromPoint((0, 0), win32con.MONITOR_DEFAULTTOPRIMARY)
        else:
            monitor = win32api.MonitorFromPoint((self.root.winfo_rootx(), self.root.winfo_rooty()),
                                               win32con.MONITOR_DEFAULTTONEAREST)
        left, upper, right, bottom = win32api.GetMonitorInfo(monitor)['Work']
        w, h = self.top.winfo_reqwidth(), self.top.winfo_reqheight()
        x = left + max(0, (right - left - w) // 2)
        y = upper + max(0, (bottom - upper - h) // 2)
        self.top.geometry(f'+{x}+{y}')
        self.top.lift()
        self.top.focus_force()

    def set_info(self, info):
        self.info = info
        if not self.alive():
            return
        if info:
            src = info.get('source_label') or '在线更新'
            size_mb = f' · {info["size"] / 1048576:.1f} MB' if info.get('size') else ''
            self.headline_var.set(f'发现可用更新：v{info["version"]}（来源：{src}{size_mb}）')
            self.headline_lbl.configure(fg=SELF_COLOR)
            self.notes_var.set(info.get('notes') or '包含新功能与问题修复，点击下方按钮将自动下载、覆盖原文件并重启。')
            self.progress['value'] = 0
            self.progress_var.set('就绪：点击「立即更新并覆盖原文件」自动完成安装')
            self.install_btn.set('立即更新并覆盖原文件', 'primary', enabled=not self.downloading)
        else:
            self.headline_var.set(f'当前已是最新版本（v{self.current_version}）')
            self.headline_lbl.configure(fg=MUTED)
            self.notes_var.set('提示：同一局域网内只要有人打开了更新版本的摸鱼台球.exe，旧版本顶部就会自动亮起「有可用更新」提示。')
            self.progress['value'] = 0
            self.progress_var.set('未检测到更高版本')
            self.install_btn.set('暂无更新', 'off', enabled=False)

    def set_progress(self, percent: float, text: str):
        if not self.alive():
            return
        self.progress['value'] = max(0.0, min(100.0, percent))
        self.progress_var.set(text)

    def set_busy(self, busy: bool, button_text: str = ''):
        self.downloading = busy
        if not self.alive():
            return
        if busy:
            self.install_btn.set(button_text or '更新中…', 'off', enabled=False)
            self.recheck_btn.set(enabled=False)
        else:
            self.recheck_btn.set(enabled=True)
            self.set_info(self.info)

    def _on_install(self):
        if self.info and not self.downloading:
            self.callbacks['install'](self.info, self)

    def _on_recheck(self):
        if not self.downloading:
            self.progress_var.set('正在扫描局域网及在线更新源…')
            self.callbacks['recheck'](self)

    def _on_save_url(self):
        if not self.downloading:
            self.progress_var.set('已保存更新源，正在检查更新…')
            self.callbacks['save_url'](self.url_var.get().strip(), self)

    def sync_chat(self, entries: list[dict]):
        if self.alive() and self.lobby_chat_view is not None:
            self.lobby_chat_view.sync(entries)

    def alive(self) -> bool:
        return self.top is not None and self.top.winfo_exists()

    def close(self):
        if self.downloading:
            self.callbacks['cancel']()
        was_alive = self.alive()
        if was_alive:
            self.top.destroy()
        self.top = None
        if was_alive and self.on_dismiss:
            cb = self.on_dismiss
            self.on_dismiss = None
            cb()
