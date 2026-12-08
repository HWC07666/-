"""Sticker picker (static + GIF, Ctrl+V & file import), Chat History with one-click collect,
and customizable Boss Hotkey recorder dialog.
"""
from __future__ import annotations

import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import win32api
import win32con
from PIL import Image, ImageTk

from . import card, config
from .hotkeys import format_hotkey, tk_event_to_hotkey
from .panel import ACCENT, BG, CARD, FONT, GOLD, MUTED, NUMBERS, OPP_COLOR, SELF_COLOR, TEXT, WARN, Pill
from .profile import DEFAULT_AVATAR, avatar_photo, sanitize_avatar
from .stickers import StickerItem, StickerStore, decode_sticker_frames


def _flatten_to_photo(img: Image.Image, master, bg_hex: str) -> ImageTk.PhotoImage:
    c = bg_hex.lstrip('#')
    rgb_bg = (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))
    rgba = img.convert('RGBA')
    flat = Image.new('RGB', rgba.size, rgb_bg)
    flat.paste(rgba, (0, 0), rgba.getchannel('A'))
    return ImageTk.PhotoImage(flat, master=master)


class AnimatedImageLabel(tk.Label):
    """Tk Label that plays multi-frame GIF stickers smoothly (or shows a static image)."""

    def __init__(self, parent, b64: str, max_size: int, bg_hex: str, **kwargs):
        super().__init__(parent, bg=bg_hex, bd=0, **kwargs)
        self._photos: list[ImageTk.PhotoImage] = []
        self._durations: list[int] = []
        self._index = 0
        self._job = None
        try:
            frames, durations = decode_sticker_frames(b64, max_size=max_size)
            self._photos = [_flatten_to_photo(fr, self, bg_hex) for fr in frames]
            self._durations = list(durations)
        except Exception:
            self._photos = []
        if self._photos:
            self.configure(image=self._photos[0])
            if len(self._photos) > 1:
                self._schedule()
        self.bind('<Destroy>', self._on_destroy, add='+')

    def _schedule(self):
        if not self._photos or len(self._photos) <= 1:
            return
        dur = self._durations[self._index] if self._index < len(self._durations) else 100
        self._job = self.after(max(55, dur), self._next_frame)

    def _next_frame(self):
        self._job = None
        if not self.winfo_exists() or not self._photos:
            return
        self._index = (self._index + 1) % len(self._photos)
        self.configure(image=self._photos[self._index])
        self._schedule()

    def _on_destroy(self, event=None):
        if self._job is not None:
            try:
                self.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None


class StickerPickerDialog:
    """Personal sticker gallery: send stickers, paste from clipboard (Ctrl+V), import files, or delete."""

    def __init__(self, root, store: StickerStore, on_send_sticker):
        self.root = root
        self.store = store
        self.on_send_sticker = on_send_sticker
        self.top = tk.Toplevel(root)
        self.top.title('摸鱼表情包仓库')
        self.top.configure(bg=BG)
        self.top.transient(root)
        self.top.resizable(False, False)
        try:
            self.top.iconbitmap(str(card.LOGO.with_suffix('.ico')))
        except tk.TclError:
            pass
        self._build()
        self.top.protocol('WM_DELETE_WINDOW', self.close)
        self.top.bind('<Escape>', lambda e: self.close())
        self.top.bind('<Control-v>', self._on_paste)
        self.top.bind('<Control-V>', self._on_paste)
        self._center()

    def _build(self):
        shell = tk.Frame(self.top, bg=BG, padx=14, pady=12)
        shell.pack(fill='both', expand=True)

        hdr = tk.Frame(shell, bg=BG)
        hdr.pack(fill='x', pady=(0, 8))
        tk.Label(hdr, text='😊 我的表情包', font=(FONT, 12, 'bold'), fg=TEXT, bg=BG).pack(side='left')
        Pill(hdr, '📁 导入图片/GIF', self._on_import_files, 'soft', padx=9, pady=4, font_size=8).pack(side='right')
        Pill(hdr, '📋 粘贴导入 (Ctrl+V)', self._on_paste, 'primary', bold=True, padx=10, pady=4, font_size=8).pack(side='right', padx=(0, 6))

        self.hint_var = tk.StringVar(
            self.top,
            value='微信/QQ 复制表情或截图后按 Ctrl+V 直接入库 · 支持静态图与轻量 GIF · 点击发送',
        )
        self.hint_lbl = tk.Label(shell, textvariable=self.hint_var, font=(FONT, 8), fg=MUTED, bg=BG, anchor='w')
        self.hint_lbl.pack(fill='x', pady=(0, 8))

        # Scrollable grid body
        wrap = tk.Frame(shell, bg=CARD, highlightthickness=1, highlightbackground='#263d36')
        wrap.pack(fill='both', expand=True)
        self.canvas = tk.Canvas(wrap, width=412, height=296, bg=CARD, highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(wrap, orient='vertical', command=self.canvas.yview, style='Dark.Vertical.TScrollbar')
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)

        self.grid_frame = tk.Frame(self.canvas, bg=CARD, padx=8, pady=8)
        self.grid_window = self.canvas.create_window((0, 0), window=self.grid_frame, anchor='nw')
        self.grid_frame.bind('<Configure>', lambda e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<MouseWheel>', lambda e: self.canvas.yview_scroll(int(-e.delta / 120), 'units'))

        self.refresh()

    def refresh(self):
        if not self.alive():
            return
        for child in self.grid_frame.winfo_children():
            child.destroy()

        items = self.store.all_stickers()
        cols = 4
        for idx, item in enumerate(items):
            r, c = divmod(idx, cols)
            cell = tk.Frame(self.grid_frame, bg=BG, padx=6, pady=6, cursor='hand2',
                            highlightthickness=1, highlightbackground='#263d36', width=92, height=96)
            cell.grid(row=r, column=c, padx=4, pady=4, sticky='nsew')
            cell.pack_propagate(False)

            lbl = AnimatedImageLabel(cell, item.b64, max_size=66, bg_hex=BG, cursor='hand2')
            lbl.pack(expand=True)

            tag_text = 'GIF' if item.fmt == 'gif' else (item.label[:6] if item.label else '自定义')
            tag_fg = GOLD if item.fmt == 'gif' else MUTED
            sub = tk.Label(cell, text=tag_text, font=(FONT, 7), fg=tag_fg, bg=BG, cursor='hand2')
            sub.pack()

            def _send(e, it=item):
                if self.on_send_sticker:
                    self.on_send_sticker(it)
                self.close()

            def _enter(e, f=cell):
                f.configure(highlightbackground=SELF_COLOR)

            def _leave(e, f=cell):
                f.configure(highlightbackground='#263d36')

            for w in (cell, lbl, sub):
                w.bind('<ButtonRelease-1>', _send)
                w.bind('<Enter>', _enter)
                w.bind('<Leave>', _leave)

            if not item.builtin:
                del_btn = tk.Label(cell, text='×', font=(FONT, 8, 'bold'), fg=MUTED, bg=BG, cursor='hand2')
                del_btn.place(relx=1.0, rely=0.0, anchor='ne', x=-1, y=0)
                del_btn.bind('<Enter>', lambda e, b=del_btn: b.configure(fg='#ff7676'))
                del_btn.bind('<Leave>', lambda e, b=del_btn: b.configure(fg=MUTED))
                del_btn.bind('<ButtonRelease-1>', lambda e, sid=item.sticker_id: self._delete(sid))

    def _delete(self, sticker_id: str):
        if self.store.remove(sticker_id):
            self.hint_var.set('已从你的表情包仓库移除')
            self.hint_lbl.configure(fg=MUTED)
            self.refresh()

    def _on_paste(self, event=None):
        try:
            added = self.store.add_from_clipboard()
        except Exception as exc:
            self.hint_var.set(f'粘贴导入失败：{exc}')
            self.hint_lbl.configure(fg=WARN)
            return
        if not added:
            self.hint_var.set('剪贴板里暂无图片（请先在微信/QQ右键复制图片，或用 Win+Shift+S 截图后再粘贴）')
            self.hint_lbl.configure(fg=WARN)
            return
        new_cnt = sum(1 for _, is_new in added if is_new)
        if new_cnt:
            self.hint_var.set(f'🎉 成功导入 {new_cnt} 张表情包！点击即可发送到牌桌')
            self.hint_lbl.configure(fg=SELF_COLOR)
        else:
            self.hint_var.set('这张表情包已经在你的仓库里啦~')
            self.hint_lbl.configure(fg=ACCENT)
        self.refresh()

    def _on_import_files(self):
        paths = filedialog.askopenfilenames(
            parent=self.top,
            title='选择要导入的表情包（支持多选静态图片和 GIF 动图）',
            filetypes=[('图片与动图', '*.png;*.jpg;*.jpeg;*.webp;*.gif;*.bmp'), ('所有文件', '*.*')],
        )
        if not paths:
            return
        ok_new = 0
        dup = 0
        fail = 0
        for p in paths:
            try:
                _, is_new = self.store.add_file(p)
                if is_new:
                    ok_new += 1
                else:
                    dup += 1
            except Exception:
                fail += 1
        msg = f'导入完成：新增 {ok_new} 张'
        if dup:
            msg += f'，跳过重复 {dup} 张'
        if fail:
            msg += f'，失败 {fail} 张'
        self.hint_var.set(msg)
        self.hint_lbl.configure(fg=SELF_COLOR if ok_new else MUTED)
        self.refresh()

    def _center(self):
        self.top.update_idletasks()
        monitor = win32api.MonitorFromPoint((self.root.winfo_rootx(), self.root.winfo_rooty()),
                                           win32con.MONITOR_DEFAULTTONEAREST)
        left, upper, right, bottom = win32api.GetMonitorInfo(monitor)['Work']
        w, h = self.top.winfo_reqwidth(), self.top.winfo_reqheight()
        x = left + max(0, (right - left - w) // 2)
        y = upper + max(0, (bottom - upper - h) // 2)
        self.top.geometry(f'+{x}+{y}')
        self.top.lift()
        self.top.focus_set()

    def alive(self) -> bool:
        return self.top is not None and self.top.winfo_exists()

    def close(self):
        if self.alive():
            self.top.destroy()
        self.top = None


class ChatLogView(tk.Frame):
    """Reusable scrollable chat log (text, static/GIF stickers with one-click collect, and gifts)."""

    def __init__(self, parent, store: StickerStore, *, width: int = 420, height: int = 200,
                 on_collect_sticker=None, on_feedback=None):
        super().__init__(parent, bg=CARD, highlightthickness=1, highlightbackground='#263d36')
        self.store = store
        self.on_collect_sticker = on_collect_sticker
        self.on_feedback = on_feedback
        self._avatar_photos: list = []
        self._rendered_count = 0
        self._wrap_width = max(180, width - 92)

        self.canvas = tk.Canvas(self, width=width, height=height, bg=CARD, highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(self, orient='vertical', command=self.canvas.yview, style='Dark.Vertical.TScrollbar')
        self.canvas.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        self.canvas.pack(side='left', fill='both', expand=True)

        self.list_frame = tk.Frame(self.canvas, bg=CARD, padx=8, pady=6)
        self.list_window = self.canvas.create_window((0, 0), window=self.list_frame, anchor='nw', width=width - 4)
        self.list_frame.bind('<Configure>', lambda e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<MouseWheel>', lambda e: self.canvas.yview_scroll(int(-e.delta / 120), 'units'))

        self.empty_lbl = tk.Label(self.list_frame, text='暂无聊天记录，打字或发表情包即可开始聊天~',
                                  font=(FONT, 8), fg=MUTED, bg=CARD, pady=18)
        self.empty_lbl.pack(fill='x')

    def sync(self, entries: list[dict]):
        if not self.winfo_exists() or not entries:
            return
        if len(entries) < self._rendered_count:
            # History was reset/trimmed; rebuild cleanly.
            for child in self.list_frame.winfo_children():
                if child is not self.empty_lbl:
                    child.destroy()
            self._avatar_photos = []
            self._rendered_count = 0
        if self.empty_lbl.winfo_ismapped():
            self.empty_lbl.pack_forget()
        added = False
        while self._rendered_count < len(entries):
            self._append_row(entries[self._rendered_count])
            self._rendered_count += 1
            added = True
        if added:
            self.update_idletasks()
            self.canvas.yview_moveto(1.0)

    def _append_row(self, entry: dict):
        kind = entry.get('kind', 'text')
        ts_str = time.strftime('%H:%M:%S', time.localtime(entry.get('ts', time.time())))
        sender = str(entry.get('sender') or '玩家')
        avatar = sanitize_avatar(entry.get('avatar') or DEFAULT_AVATAR)
        is_self = bool(entry.get('is_self', False))
        is_spec = bool(entry.get('spectator', False))

        row = tk.Frame(self.list_frame, bg=BG, padx=7, pady=6, highlightthickness=1, highlightbackground='#223832')
        row.pack(fill='x', pady=(0, 5))

        name_col = SELF_COLOR if is_self else (ACCENT if is_spec else OPP_COLOR)
        photo = avatar_photo(avatar, 28, self, border_color=name_col, border_width=1, bg_hex=BG)
        self._avatar_photos.append(photo)
        tk.Label(row, image=photo, bg=BG, bd=0).pack(side='left', anchor='n', padx=(0, 7))

        body = tk.Frame(row, bg=BG)
        body.pack(side='left', fill='x', expand=True)

        meta = tk.Frame(body, bg=BG)
        meta.pack(fill='x', pady=(0, 2))
        role_tag = ' [观战]' if is_spec else ''
        tk.Label(meta, text=f'{sender}{role_tag}', font=(FONT, 8, 'bold'), fg=name_col, bg=BG).pack(side='left')
        tk.Label(meta, text=ts_str, font=(NUMBERS, 7), fg=MUTED, bg=BG).pack(side='right')

        if kind == 'text':
            tk.Label(body, text=str(entry.get('text') or ''), font=(FONT, 9), fg=TEXT, bg=BG,
                     wraplength=self._wrap_width, justify='left', anchor='w').pack(fill='x')
        elif kind == 'gift':
            gift = entry.get('gift')
            target = entry.get('target_name') or '玩家'
            txt = f'🌸 给 {target} 送出了一朵绽放鲜花！' if gift == 'flower' else f'🥚 朝 {target} 砸出了一枚鸡蛋！'
            fg = '#ff8aa6' if gift == 'flower' else GOLD
            tk.Label(body, text=txt, font=(FONT, 9, 'bold'), fg=fg, bg=BG, anchor='w').pack(fill='x')
        elif kind == 'sticker':
            srow = tk.Frame(body, bg=BG)
            srow.pack(fill='x')
            sid = str(entry.get('sticker_id') or '')
            fmt = str(entry.get('fmt') or 'png')
            b64 = str(entry.get('b64') or '')
            AnimatedImageLabel(srow, b64, max_size=68, bg_hex=BG).pack(side='left')

            already = self.store.has_sticker(sid)
            btn_holder = {}

            def _collect():
                try:
                    _, added = self.store.add_encoded(sid, fmt, b64)
                    btn_holder['btn'].set('已收藏', 'off', enabled=False)
                    msg = '⭐ 已添加到你的表情包仓库！' if added else '已经在你的表情包仓库里啦'
                    if self.on_feedback:
                        self.on_feedback(msg)
                    if self.on_collect_sticker:
                        self.on_collect_sticker()
                except Exception as exc:
                    messagebox.showerror('收藏失败', str(exc), parent=self.winfo_toplevel())

            collect_btn = Pill(
                srow,
                '已收藏' if already else '⭐ 收藏到我的表情包',
                _collect,
                'off' if already else 'on',
                padx=7, pady=3, font_size=8,
            )
            collect_btn.set(enabled=not already)
            collect_btn.pack(side='right', anchor='s')
            btn_holder['btn'] = collect_btn


class ChatHistoryDialog:
    """Scrollable match chat history showing text, stickers (with one-click collect!), and gifts."""

    def __init__(self, root, store: StickerStore, entries: list[dict], on_collect_sticker=None):
        self.root = root
        self.store = store
        self.on_collect_sticker = on_collect_sticker

        self.top = tk.Toplevel(root)
        self.top.title('对局聊天记录')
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
        self.top.bind('<Escape>', lambda e: self.close())
        self.sync(entries)
        self._center()

    def _build(self):
        shell = tk.Frame(self.top, bg=BG, padx=14, pady=12)
        shell.pack(fill='both', expand=True)

        hdr = tk.Frame(shell, bg=BG)
        hdr.pack(fill='x', pady=(0, 8))
        tk.Label(hdr, text='📜 对局聊天记录', font=(FONT, 12, 'bold'), fg=TEXT, bg=BG).pack(side='left')
        tk.Label(hdr, text='看到好友发的好玩表情包，点「⭐ 收藏」一键入库',
                 font=(FONT, 8), fg=MUTED, bg=BG).pack(side='right')

        self.feedback_var = tk.StringVar(self.top, value='')
        self.log_view = ChatLogView(
            shell,
            self.store,
            width=424,
            height=340,
            on_collect_sticker=self.on_collect_sticker,
            on_feedback=self.feedback_var.set,
        )
        self.log_view.pack(fill='both', expand=True)

        footer = tk.Frame(shell, bg=BG)
        footer.pack(fill='x', pady=(8, 0))
        tk.Label(footer, textvariable=self.feedback_var, font=(FONT, 8), fg=SELF_COLOR, bg=BG).pack(side='left')
        Pill(footer, '关闭', self.close, 'ghost', padx=12, pady=4, font_size=8).pack(side='right')

    def sync(self, entries: list[dict]):
        if self.alive():
            self.log_view.sync(entries)

    def _center(self):
        self.top.update_idletasks()
        monitor = win32api.MonitorFromPoint((self.root.winfo_rootx(), self.root.winfo_rooty()),
                                           win32con.MONITOR_DEFAULTTONEAREST)
        left, upper, right, bottom = win32api.GetMonitorInfo(monitor)['Work']
        w, h = self.top.winfo_reqwidth(), self.top.winfo_reqheight()
        x = left + max(0, (right - left - w) // 2)
        y = upper + max(0, (bottom - upper - h) // 2)
        self.top.geometry(f'+{x}+{y}')
        self.top.lift()

    def alive(self) -> bool:
        return self.top is not None and self.top.winfo_exists()

    def close(self):
        if self.alive():
            self.top.destroy()
        self.top = None


def ask_boss_hotkey(root, current_vk: int, current_mods: int) -> tuple[int, int, str] | None:
    """Interactive modal for customizing the one-key Boss Hide hotkey (default F12)."""
    state = {
        'vk': int(current_vk),
        'mods': int(current_mods),
        'label': format_hotkey(current_vk, current_mods),
        'saved': False,
    }

    dialog = tk.Toplevel(root)
    dialog.withdraw()
    dialog.title('设置一键隐藏快捷键（老板键）')
    dialog.configure(bg=BG)
    dialog.resizable(False, False)
    dialog.attributes('-topmost', True)
    try:
        dialog.iconbitmap(str(card.LOGO.with_suffix('.ico')))
    except tk.TclError:
        pass

    shell = tk.Frame(dialog, bg=BG, padx=20, pady=16)
    shell.pack(fill='both', expand=True)

    tk.Label(shell, text='一键隐藏快捷键（老板键）', font=(FONT, 12, 'bold'), fg=TEXT, bg=BG).pack(anchor='w')
    tk.Label(shell, text='按一下立刻隐藏整个摸鱼台球（恢复真实桌面），再按一下恢复继续玩',
             font=(FONT, 8), fg=MUTED, bg=BG).pack(anchor='w', pady=(3, 12))

    box = tk.Frame(shell, bg=CARD, padx=16, pady=14, highlightthickness=2, highlightbackground=ACCENT)
    box.pack(fill='x', pady=(0, 12))
    key_var = tk.StringVar(dialog, value=state['label'])
    tk.Label(box, text='请直接按下你想设置的按键或组合键：', font=(FONT, 8), fg=MUTED, bg=CARD).pack()
    tk.Label(box, textvariable=key_var, font=(NUMBERS, 16, 'bold'), fg=SELF_COLOR, bg=CARD, pady=6).pack()
    tk.Label(box, text='例如：F12、F9、Pause、Alt+Q、Ctrl+Shift+H', font=(FONT, 8), fg=MUTED, bg=CARD).pack()

    def on_key(event):
        if event.keysym == 'Escape':
            dialog.destroy()
            return 'break'
        parsed = tk_event_to_hotkey(event)
        if parsed is not None:
            vk, mods, label = parsed
            state['vk'], state['mods'], state['label'] = vk, mods, label
            key_var.set(label)
        return 'break'

    def reset_default():
        state['vk'] = config.HIDE_HOTKEY_VK
        state['mods'] = config.HIDE_HOTKEY_MODIFIERS
        state['label'] = config.HIDE_HOTKEY_LABEL
        key_var.set(state['label'])

    def save():
        state['saved'] = True
        dialog.destroy()

    footer = tk.Frame(shell, bg=BG)
    footer.pack(fill='x')
    Pill(footer, '恢复默认 F12', reset_default, 'ghost', padx=10, pady=6, font_size=8).pack(side='left')
    Pill(footer, '保存快捷键', save, 'primary', bold=True, padx=14, pady=6, font_size=9).pack(side='right')
    Pill(footer, '取消', dialog.destroy, 'soft', padx=10, pady=6, font_size=9).pack(side='right', padx=(0, 8))

    dialog.bind('<KeyPress>', on_key)
    dialog.protocol('WM_DELETE_WINDOW', dialog.destroy)
    dialog.update_idletasks()
    monitor = win32api.MonitorFromPoint((root.winfo_rootx(), root.winfo_rooty()),
                                       win32con.MONITOR_DEFAULTTONEAREST)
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
    if not state['saved']:
        return None
    return state['vk'], state['mods'], state['label']


def ask_app_settings(root, toolbar_mode: str, current_vk: int, current_mods: int) -> dict | None:
    """Unified Settings modal: in-game toolbar mode (fixed draggable vs top auto-hide) + boss hotkey."""
    state = {
        'toolbar_mode': 'autohide' if toolbar_mode == 'autohide' else 'fixed',
        'vk': int(current_vk),
        'mods': int(current_mods),
        'label': format_hotkey(current_vk, current_mods),
        'saved': False,
        'recording': False,
    }

    dialog = tk.Toplevel(root)
    dialog.withdraw()
    dialog.title('摸鱼台球 · 设置')
    dialog.configure(bg=BG)
    dialog.resizable(False, False)
    dialog.attributes('-topmost', True)
    try:
        dialog.iconbitmap(str(card.LOGO.with_suffix('.ico')))
    except tk.TclError:
        pass

    shell = tk.Frame(dialog, bg=BG, padx=20, pady=16)
    shell.pack(fill='both', expand=True)

    tk.Label(shell, text='⚙ 摸鱼台球设置', font=(FONT, 12, 'bold'), fg=TEXT, bg=BG).pack(anchor='w', pady=(0, 12))

    # Section 1: In-game toolbar mode
    bar_card = tk.Frame(shell, bg=CARD, padx=14, pady=12, highlightthickness=1, highlightbackground='#263d36')
    bar_card.pack(fill='x', pady=(0, 10))
    tk.Label(bar_card, text='进入游戏后的顶部任务栏显示方式', font=(FONT, 10, 'bold'), fg=TEXT, bg=CARD).pack(anchor='w', pady=(0, 8))

    mode_var = tk.StringVar(dialog, value=state['toolbar_mode'])
    for val, title, desc in (
        ('fixed', '固定显示（可自由拖动）', '任务栏一直可见，按住左侧 ⋮⋮ 可拖到屏幕任意位置'),
        ('autohide', '顶部自动隐藏（推荐沉浸打球）', '吸附在屏幕最上方，鼠标移开自动缩回顶部，鼠标靠到屏幕最上方自动滑出'),
    ):
        row = tk.Frame(bar_card, bg=BG, padx=10, pady=7, cursor='hand2')
        row.pack(fill='x', pady=(0, 6 if val == 'fixed' else 0))
        rb = tk.Radiobutton(
            row, text=title, variable=mode_var, value=val,
            font=(FONT, 9, 'bold'), fg=SELF_COLOR if val == 'autohide' else TEXT, bg=BG,
            selectcolor=CARD, activebackground=BG, activeforeground=SELF_COLOR, cursor='hand2',
        )
        rb.pack(anchor='w')
        lbl = tk.Label(row, text=desc, font=(FONT, 8), fg=MUTED, bg=BG, anchor='w', padx=22, cursor='hand2')
        lbl.pack(fill='x')
        lbl.bind('<ButtonRelease-1>', lambda e, v=val: mode_var.set(v))

    # Section 2: Customizable Boss Key
    key_card = tk.Frame(shell, bg=CARD, padx=14, pady=12, highlightthickness=1, highlightbackground='#263d36')
    key_card.pack(fill='x', pady=(0, 14))
    tk.Label(key_card, text='一键隐藏老板键（按一下隐藏整个软件，再按一下恢复）',
             font=(FONT, 10, 'bold'), fg=TEXT, bg=CARD).pack(anchor='w', pady=(0, 8))

    krow = tk.Frame(key_card, bg=CARD)
    krow.pack(fill='x')
    key_var = tk.StringVar(dialog, value=state['label'])
    key_box = tk.Label(krow, textvariable=key_var, font=(NUMBERS, 12, 'bold'), fg=SELF_COLOR, bg=BG,
                       padx=14, pady=5, highlightthickness=1, highlightbackground='#2b4c42')
    key_box.pack(side='left')
    rec_hint_var = tk.StringVar(dialog, value='点击右侧「修改按键」后按下新键')

    def start_record():
        state['recording'] = True
        key_box.configure(highlightbackground=GOLD, fg=GOLD)
        rec_hint_var.set('请直接按下你想绑定的按键或组合键（如 F12、F9、Alt+Q）…')
        dialog.focus_force()

    def reset_default():
        state['recording'] = False
        state['vk'] = config.HIDE_HOTKEY_VK
        state['mods'] = config.HIDE_HOTKEY_MODIFIERS
        state['label'] = config.HIDE_HOTKEY_LABEL
        key_var.set(state['label'])
        key_box.configure(highlightbackground='#2b4c42', fg=SELF_COLOR)
        rec_hint_var.set('已恢复默认 F12')

    Pill(krow, '修改按键', start_record, 'on', padx=10, pady=5, font_size=8).pack(side='left', padx=(8, 0))
    Pill(krow, '恢复 F12', reset_default, 'ghost', padx=8, pady=5, font_size=8).pack(side='left', padx=(4, 0))
    tk.Label(key_card, textvariable=rec_hint_var, font=(FONT, 8), fg=MUTED, bg=CARD, anchor='w').pack(fill='x', pady=(6, 0))

    def on_key(event):
        if event.keysym == 'Escape':
            if state['recording']:
                state['recording'] = False
                key_box.configure(highlightbackground='#2b4c42', fg=SELF_COLOR)
                rec_hint_var.set('已取消录键')
                return 'break'
            dialog.destroy()
            return 'break'
        if not state['recording']:
            return
        parsed = tk_event_to_hotkey(event)
        if parsed is not None:
            vk, mods, label = parsed
            state['vk'], state['mods'], state['label'] = vk, mods, label
            state['recording'] = False
            key_var.set(label)
            key_box.configure(highlightbackground='#2b4c42', fg=SELF_COLOR)
            rec_hint_var.set(f'已捕获新快捷键：{label}（点下方「保存设置」生效）')
        return 'break'

    def save():
        state['toolbar_mode'] = mode_var.get()
        state['saved'] = True
        dialog.destroy()

    footer = tk.Frame(shell, bg=BG)
    footer.pack(fill='x')
    Pill(footer, '保存设置', save, 'primary', bold=True, padx=16, pady=6, font_size=9).pack(side='right')
    Pill(footer, '取消', dialog.destroy, 'soft', padx=12, pady=6, font_size=9).pack(side='right', padx=(0, 8))

    dialog.bind('<KeyPress>', on_key)
    dialog.protocol('WM_DELETE_WINDOW', dialog.destroy)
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
    if not state['saved']:
        return None
    return {
        'toolbar_mode': state['toolbar_mode'],
        'vk': state['vk'],
        'mods': state['mods'],
        'label': state['label'],
    }


def show_welcome_guide(root, version: str):
    """First-time modal introducing core gameplay, online/LAN rooms, Moyu fishing, stickers, and F12 boss key."""
    dialog = tk.Toplevel(root)
    dialog.withdraw()
    dialog.title(f'欢迎来到摸鱼台球 v{version} · 玩法与功能指南')
    dialog.configure(bg=BG)
    dialog.resizable(False, False)
    dialog.attributes('-topmost', True)
    try:
        dialog.iconbitmap(str(card.LOGO.with_suffix('.ico')))
    except tk.TclError:
        pass

    shell = tk.Frame(dialog, bg=BG, padx=22, pady=18)
    shell.pack(fill='both', expand=True)

    tk.Label(shell, text=f'🎱 欢迎来到摸鱼台球 v{version}！', font=(FONT, 13, 'bold'), fg=SELF_COLOR, bg=BG).pack(anchor='w')
    tk.Label(shell, text='快速了解核心玩法与摸鱼神器功能（仅首次打开显示）',
             font=(FONT, 8), fg=MUTED, bg=BG).pack(anchor='w', pady=(3, 12))

    card_box = tk.Frame(shell, bg=CARD, padx=14, pady=12, highlightthickness=1, highlightbackground='#263d36')
    card_box.pack(fill='x', pady=(0, 14))

    sections = (
        ('🎯 怎么打球与加塞',
         '点顶部「▶ 开始游戏」把桌面图标变成台球！鼠标瞄准、按住左键蓄力松手击球；方向键 ↑↓←→ 调高低杆/左右塞，空格键一键回中杆。'),
        ('🌍 局域网 & 跨网络在线联机',
         '支持单人黑8人机、同 Wi-Fi 局域网扫描房间，以及跨网络 6 位房间号在线黑8！支持多人选座、观战、中途随时点「离开房间」换房或换模式。'),
        ('🐟 星露谷风「摸鱼」+ 三国杀特效',
         '不开局也能直接点「🐟摸鱼」玩小游戏赚鱼（草帽渔夫偷看时赶紧松开鼠标装乖），用鱼兑换鲜花 🌸 / 鸡蛋 🥚 在对局中砸向对手头像！'),
        ('😊 聊天、表情包与一键偷图',
         '对局与开局前房间均可打字和发静图/GIF 动图；按 Ctrl+V 直接从微信/QQ 导入表情包，聊天记录里看到好友表情可一键收藏。'),
        ('🕵 一键隐藏老板键（默认 F12）',
         '按一下 F12 瞬间隐藏整个软件并恢复真实桌面，再按恢复；点「⚙ 设置」可自由改键，还能把顶部任务栏设为「顶部自动隐藏」。'),
    )
    for idx, (title, body) in enumerate(sections):
        row = tk.Frame(card_box, bg=BG, padx=10, pady=7)
        row.pack(fill='x', pady=(0, 6 if idx < len(sections) - 1 else 0))
        tk.Label(row, text=title, font=(FONT, 9, 'bold'), fg=GOLD, bg=BG, anchor='w').pack(fill='x')
        tk.Label(row, text=body, font=(FONT, 8), fg=TEXT, bg=BG, wraplength=440, justify='left', anchor='w').pack(fill='x', pady=(2, 0))

    footer = tk.Frame(shell, bg=BG)
    footer.pack(fill='x')
    Pill(footer, '我知道了，开始摸鱼！', dialog.destroy, 'primary', bold=True, padx=18, pady=7, font_size=9).pack(side='right')

    dialog.bind('<Escape>', lambda e: dialog.destroy())
    dialog.bind('<Return>', lambda e: dialog.destroy())
    dialog.protocol('WM_DELETE_WINDOW', dialog.destroy)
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


def show_whats_new(root, version: str, prev_version: str, notes: str):
    """Post-update modal shown once after upgrading to a newer version."""
    dialog = tk.Toplevel(root)
    dialog.withdraw()
    dialog.title(f'摸鱼台球已更新至 v{version}')
    dialog.configure(bg=BG)
    dialog.resizable(False, False)
    dialog.attributes('-topmost', True)
    try:
        dialog.iconbitmap(str(card.LOGO.with_suffix('.ico')))
    except tk.TclError:
        pass

    shell = tk.Frame(dialog, bg=BG, padx=22, pady=18)
    shell.pack(fill='both', expand=True)

    sub = f'已从 v{prev_version} 成功更新到最新版本 v{version}' if prev_version else f'欢迎体验最新版本 v{version}'
    tk.Label(shell, text=f'✨ 摸鱼台球 v{version} 更新内容', font=(FONT, 13, 'bold'), fg=SELF_COLOR, bg=BG).pack(anchor='w')
    tk.Label(shell, text=sub, font=(FONT, 8), fg=MUTED, bg=BG).pack(anchor='w', pady=(3, 12))

    card_box = tk.Frame(shell, bg=CARD, padx=14, pady=12, highlightthickness=1, highlightbackground='#263d36')
    card_box.pack(fill='x', pady=(0, 14))
    lines = [ln.strip() for ln in (notes or '').splitlines() if ln.strip()] or ['本次版本包含新功能与体验优化，祝摸鱼愉快！']
    for idx, line in enumerate(lines):
        tk.Label(card_box, text=line, font=(FONT, 9), fg=TEXT, bg=CARD,
                 wraplength=430, justify='left', anchor='w').pack(fill='x', pady=(0, 6 if idx < len(lines) - 1 else 0))

    footer = tk.Frame(shell, bg=BG)
    footer.pack(fill='x')
    Pill(footer, '太棒了，开始体验', dialog.destroy, 'primary', bold=True, padx=18, pady=7, font_size=9).pack(side='right')

    dialog.bind('<Escape>', lambda e: dialog.destroy())
    dialog.bind('<Return>', lambda e: dialog.destroy())
    dialog.protocol('WM_DELETE_WINDOW', dialog.destroy)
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
