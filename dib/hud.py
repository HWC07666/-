"""In-game Black-8 floating HUD windows:
- Bottom HUD: self avatar + nickname (click to edit) + chat/danmaku input box
- Left HUD: opponent avatar + nickname + turn/group badge
- Right Spectator HUD: standalone spectator badge + hover popup showing all spectators' avatars & nicknames
"""
from __future__ import annotations

import tkinter as tk
import win32api
import win32con

from .panel import ACCENT, BG, CARD, FONT, GOLD, MUTED, OPP_COLOR, SELF_COLOR, TEXT, Pill
from .profile import AI_AVATAR, DEFAULT_AVATAR, EMPTY_AVATAR, avatar_photo, sanitize_avatar


class Black8GameHud:
    """Manage the three floating Black-8 HUD overlays cleanly without covering any pocket."""

    def __init__(
        self,
        root,
        *,
        on_edit_profile,
        on_send_chat,
        on_open_room=None,
        on_open_stickers=None,
        on_open_history=None,
        on_send_gift=None,
    ):
        self.root = root
        self.on_edit_profile = on_edit_profile
        self.on_send_chat = on_send_chat
        self.on_open_room = on_open_room
        self.on_open_stickers = on_open_stickers
        self.on_open_history = on_open_history
        self.on_send_gift = on_send_gift
        self.visible = False
        self._closed = False
        self._state_sig = None
        self._spec_list: list[dict] = []
        self._spec_my_id: str = ''
        self._spec_mode_is_lan: bool = False
        self._hover_hide_job = None
        self._popup_photos: list = []
        self._badge_photos: list = []
        self._last_anchors = None
        self._left_seat: int | None = 1
        self._bottom_seat: int | None = 0
        self._spectating: bool = False

        # 1) Left Opponent Window
        self.left_win = self._make_floating()
        self.left_card = tk.Frame(self.left_win, bg=BG, padx=10, pady=9,
                                  highlightthickness=2, highlightbackground='#263d36')
        self.left_card.pack()
        self.left_av_lbl = tk.Label(self.left_card, bg=BG, bd=0)
        self.left_av_lbl.pack(pady=(0, 4))
        self.left_name_var = tk.StringVar(self.left_win, value='对手')
        self.left_name_lbl = tk.Label(self.left_card, textvariable=self.left_name_var,
                                      font=(FONT, 9, 'bold'), fg=OPP_COLOR, bg=BG,
                                      wraplength=92, justify='center')
        self.left_name_lbl.pack()
        self.left_tag_var = tk.StringVar(self.left_win, value='未分球')
        self.left_tag_lbl = tk.Label(self.left_card, textvariable=self.left_tag_var,
                                     font=(FONT, 7), fg=MUTED, bg=CARD, padx=6, pady=2)
        self.left_tag_lbl.pack(pady=(3, 0))
        self.left_gift_row = tk.Frame(self.left_card, bg=BG)
        self.left_gift_row.pack(pady=(5, 0))
        self.left_flower_btn = Pill(self.left_gift_row, '🌸0', lambda: self._send_gift_slot('left', 'flower'),
                                    'soft', padx=5, pady=1, font_size=8)
        self.left_flower_btn.pack(side='left', padx=(0, 3))
        self.left_egg_btn = Pill(self.left_gift_row, '🥚0', lambda: self._send_gift_slot('left', 'egg'),
                                 'soft', padx=5, pady=1, font_size=8)
        self.left_egg_btn.pack(side='left')
        self._left_photo = None
        self._left_av_key = None

        # 2) Bottom Self + Chat Window
        self.bottom_win = self._make_floating()
        self.bottom_card = tk.Frame(self.bottom_win, bg=BG, padx=9, pady=6,
                                    highlightthickness=2, highlightbackground='#263d36')
        self.bottom_card.pack()

        # Optional Seat-2 display block shown only when local user is spectating
        self.p2_block = tk.Frame(self.bottom_card, bg=BG)
        self.p2_av_lbl = tk.Label(self.p2_block, bg=BG, bd=0)
        self.p2_av_lbl.pack(side='left', padx=(0, 6))
        p2_col = tk.Frame(self.p2_block, bg=BG)
        p2_col.pack(side='left')
        self.p2_name_var = tk.StringVar(self.bottom_win, value='2号位')
        tk.Label(p2_col, textvariable=self.p2_name_var, font=(FONT, 9, 'bold'),
                 fg=OPP_COLOR, bg=BG, anchor='w').pack(anchor='w')
        p2_sub = tk.Frame(p2_col, bg=BG)
        p2_sub.pack(anchor='w')
        self.p2_tag_var = tk.StringVar(self.bottom_win, value='2号位')
        tk.Label(p2_sub, textvariable=self.p2_tag_var, font=(FONT, 7),
                 fg=MUTED, bg=BG, anchor='w').pack(side='left', padx=(0, 4))
        self.p2_flower_btn = Pill(p2_sub, '🌸', lambda: self._send_gift_slot('bottom', 'flower'),
                                  'soft', padx=4, pady=0, font_size=7)
        self.p2_flower_btn.pack(side='left', padx=(0, 2))
        self.p2_egg_btn = Pill(p2_sub, '🥚', lambda: self._send_gift_slot('bottom', 'egg'),
                               'soft', padx=4, pady=0, font_size=7)
        self.p2_egg_btn.pack(side='left')
        tk.Frame(self.p2_block, bg='#263d36', width=1, height=34).pack(side='left', padx=(8, 8))
        self._p2_photo = None
        self._p2_av_key = None

        # Clickable Self Profile Block
        self.self_block = tk.Frame(self.bottom_card, bg=BG, cursor='hand2')
        self.self_block.pack(side='left', padx=(0, 10))
        self.self_av_lbl = tk.Label(self.self_block, bg=BG, bd=0, cursor='hand2')
        self.self_av_lbl.pack(side='left', padx=(0, 7))
        self.self_col = tk.Frame(self.self_block, bg=BG, cursor='hand2')
        self.self_col.pack(side='left')
        self.self_name_var = tk.StringVar(self.bottom_win, value='我')
        self.self_name_lbl = tk.Label(self.self_col, textvariable=self.self_name_var,
                                      font=(FONT, 9, 'bold'), fg=SELF_COLOR, bg=BG,
                                      anchor='w', cursor='hand2')
        self.self_name_lbl.pack(anchor='w')
        self.self_tag_var = tk.StringVar(self.bottom_win, value='点此改头像/昵称')
        self.self_tag_lbl = tk.Label(self.self_col, textvariable=self.self_tag_var,
                                     font=(FONT, 7), fg=MUTED, bg=BG, anchor='w', cursor='hand2')
        self.self_tag_lbl.pack(anchor='w')
        self._self_photo = None
        self._self_av_key = None

        for w in (self.self_block, self.self_av_lbl, self.self_col, self.self_name_lbl, self.self_tag_lbl):
            w.bind('<ButtonRelease-1>', self._handle_edit_profile)
            w.bind('<Enter>', lambda e: self.self_tag_lbl.configure(fg=ACCENT))
            w.bind('<Leave>', lambda e: self.self_tag_lbl.configure(fg=MUTED))

        # Inline Chat / Danmaku Input + Sticker & History buttons
        chat_box = tk.Frame(self.bottom_card, bg=BG)
        chat_box.pack(side='left')
        self.chat_var = tk.StringVar(self.bottom_win, value='')
        self.chat_entry = tk.Entry(
            chat_box, textvariable=self.chat_var, font=(FONT, 9),
            bg=CARD, fg=TEXT, insertbackground=SELF_COLOR,
            relief='flat', bd=4, width=16,
        )
        self.chat_entry.pack(side='left')
        self.chat_entry.bind('<Return>', self._submit_chat)
        self.chat_entry.bind('<Escape>', lambda e: self.bottom_win.focus_set())
        self.send_btn = Pill(chat_box, '发送', self._submit_chat, 'on', padx=7, pady=3, font_size=8)
        self.send_btn.pack(side='left', padx=(4, 0))
        self.sticker_btn = Pill(chat_box, '😊表情', self._handle_open_stickers, 'soft', padx=6, pady=3, font_size=8)
        self.sticker_btn.pack(side='left', padx=(4, 0))
        self.history_btn = Pill(chat_box, '📜记录', self._handle_open_history, 'ghost', padx=6, pady=3, font_size=8)
        self.history_btn.pack(side='left', padx=(3, 0))

        # 3) Right Standalone Spectator Badge Window
        self.spec_win = self._make_floating()
        self.spec_card = tk.Frame(self.spec_win, bg=BG, padx=10, pady=8, cursor='hand2',
                                  highlightthickness=1, highlightbackground='#2b4c42')
        self.spec_card.pack()
        self.spec_title_lbl = tk.Label(self.spec_card, text='👁 观战席', font=(FONT, 9, 'bold'),
                                       fg=ACCENT, bg=BG, cursor='hand2')
        self.spec_title_lbl.pack()
        self.spec_count_var = tk.StringVar(self.spec_win, value='0 人')
        self.spec_count_lbl = tk.Label(self.spec_card, textvariable=self.spec_count_var,
                                       font=(FONT, 8), fg=MUTED, bg=BG, cursor='hand2')
        self.spec_count_lbl.pack(pady=(2, 0))
        self.spec_preview_row = tk.Frame(self.spec_card, bg=BG, cursor='hand2')
        self.spec_preview_row.pack(pady=(4, 0))

        for w in (self.spec_win, self.spec_card, self.spec_title_lbl, self.spec_count_lbl, self.spec_preview_row):
            w.bind('<Enter>', self._on_spec_enter)
            w.bind('<Leave>', self._on_spec_leave)

        # 4) Spectator Hover Popup Window
        self.spec_popup = self._make_floating()
        self.spec_popup_card = tk.Frame(self.spec_popup, bg=BG, padx=12, pady=10,
                                        highlightthickness=1, highlightbackground=ACCENT)
        self.spec_popup_card.pack()
        self.spec_popup_visible = False
        self.spec_popup.bind('<Enter>', self._on_spec_enter)
        self.spec_popup.bind('<Leave>', self._on_spec_leave)
        self.spec_popup_card.bind('<Enter>', self._on_spec_enter)
        self.spec_popup_card.bind('<Leave>', self._on_spec_leave)

    def _make_floating(self):
        win = tk.Toplevel(self.root)
        win.withdraw()
        win.overrideredirect(True)
        win.configure(bg=BG)
        win.attributes('-topmost', True)
        return win

    @property
    def managed_windows(self) -> tuple:
        return (self.left_win, self.bottom_win, self.spec_win, self.spec_popup)

    def _handle_edit_profile(self, event=None):
        self._hide_spec_popup()
        if self.on_edit_profile:
            self.on_edit_profile()

    def _handle_open_stickers(self):
        if self.on_open_stickers:
            self.on_open_stickers()

    def _handle_open_history(self):
        if self.on_open_history:
            self.on_open_history()

    def _send_gift_slot(self, slot: str, gift: str):
        seat = self._left_seat if slot == 'left' else self._bottom_seat
        if seat in (0, 1) and self.on_send_gift:
            self.on_send_gift(seat, gift)

    def _submit_chat(self, event=None):
        text = self.chat_var.get().strip()
        if not text:
            return
        if self.on_send_chat and self.on_send_chat(text):
            self.chat_var.set('')

    def _on_spec_enter(self, event=None):
        if self._hover_hide_job is not None:
            try:
                self.root.after_cancel(self._hover_hide_job)
            except tk.TclError:
                pass
            self._hover_hide_job = None
        if self.visible and not self._closed:
            self._show_spec_popup()

    def _on_spec_leave(self, event=None):
        if self._hover_hide_job is not None:
            try:
                self.root.after_cancel(self._hover_hide_job)
            except tk.TclError:
                pass
        if not self._closed:
            self._hover_hide_job = self.root.after(260, self._maybe_hide_spec_popup)

    def _maybe_hide_spec_popup(self):
        self._hover_hide_job = None
        if self._closed or not self.spec_popup_visible:
            return
        # Double-check pointer coordinates so moving across child widgets never flickers closed.
        try:
            px, py = self.root.winfo_pointerxy()
            for win in (self.spec_win, self.spec_popup):
                if win.winfo_viewable():
                    x0, y0 = win.winfo_rootx(), win.winfo_rooty()
                    x1, y1 = x0 + win.winfo_width(), y0 + win.winfo_height()
                    if x0 - 10 <= px <= x1 + 10 and y0 - 6 <= py <= y1 + 6:
                        return
        except tk.TclError:
            pass
        self._hide_spec_popup()

    def _rebuild_spec_popup(self):
        for child in self.spec_popup_card.winfo_children():
            child.destroy()
        self._popup_photos = []

        hdr = tk.Label(self.spec_popup_card, text=f'观战席成员（{len(self._spec_list)} 人）',
                       font=(FONT, 9, 'bold'), fg=TEXT, bg=BG, anchor='w')
        hdr.pack(fill='x', pady=(0, 6))
        hdr.bind('<Enter>', self._on_spec_enter)
        hdr.bind('<Leave>', self._on_spec_leave)

        if not self._spec_list:
            hint = '暂无观战成员\n（局域网房间内未上座的好友会显示在这里）'
            lbl = tk.Label(self.spec_popup_card, text=hint, font=(FONT, 8), fg=MUTED, bg=BG,
                           justify='left', anchor='w')
            lbl.pack(fill='x')
            lbl.bind('<Enter>', self._on_spec_enter)
            lbl.bind('<Leave>', self._on_spec_leave)
            return

        for m in self._spec_list:
            is_me = bool(self._spec_my_id and m.get('id') == self._spec_my_id)
            row_bg = '#1b3830' if is_me else CARD
            row = tk.Frame(self.spec_popup_card, bg=row_bg, padx=8, pady=5,
                           highlightthickness=1, highlightbackground=SELF_COLOR if is_me else '#263d36',
                           cursor='hand2' if is_me else 'arrow')
            row.pack(fill='x', pady=(0, 4))
            photo = avatar_photo(sanitize_avatar(m.get('avatar')), 28, self.spec_popup,
                                 border_color=SELF_COLOR if is_me else MUTED, border_width=1, bg_hex=row_bg)
            self._popup_photos.append(photo)
            av = tk.Label(row, image=photo, bg=row_bg, bd=0, cursor='hand2' if is_me else 'arrow')
            av.pack(side='left', padx=(0, 7))
            col = tk.Frame(row, bg=row_bg, cursor='hand2' if is_me else 'arrow')
            col.pack(side='left', fill='x', expand=True)
            nm = tk.Label(col, text=f'{m.get("name", "观战")} (你)' if is_me else str(m.get('name', '观战')),
                          font=(FONT, 9, 'bold' if is_me else 'normal'),
                          fg=SELF_COLOR if is_me else TEXT, bg=row_bg, anchor='w',
                          cursor='hand2' if is_me else 'arrow')
            nm.pack(anchor='w')
            if is_me:
                sub = tk.Label(col, text='点击更换头像 / 修改昵称', font=(FONT, 7),
                               fg=ACCENT, bg=row_bg, anchor='w', cursor='hand2')
                sub.pack(anchor='w')
                widgets = (row, av, col, nm, sub)
                for w in widgets:
                    w.bind('<ButtonRelease-1>', self._handle_edit_profile)
            else:
                widgets = (row, av, col, nm)
            for w in widgets:
                w.bind('<Enter>', self._on_spec_enter)
                w.bind('<Leave>', self._on_spec_leave)

    def _show_spec_popup(self):
        self._rebuild_spec_popup()
        self.spec_popup.update_idletasks()
        monitor = win32api.MonitorFromPoint((0, 0), win32con.MONITOR_DEFAULTTOPRIMARY)
        left, top, right, bottom = win32api.GetMonitorInfo(monitor)['Work']
        pw = self.spec_popup.winfo_reqwidth()
        ph = self.spec_popup.winfo_reqheight()
        bx = self.spec_win.winfo_rootx()
        by = self.spec_win.winfo_rooty()
        bh = self.spec_win.winfo_height()
        x = max(left + 8, bx - pw - 8)
        y = max(top + 8, min(bottom - ph - 8, by + (bh - ph) // 2))
        self.spec_popup.geometry(f'+{x}+{y}')
        self.spec_popup.deiconify()
        self.spec_popup.lift()
        self.spec_popup_visible = True

    def _hide_spec_popup(self):
        if self.spec_popup_visible:
            try:
                self.spec_popup.withdraw()
            except tk.TclError:
                pass
            self.spec_popup_visible = False

    def set_visible(self, show: bool):
        if self._closed:
            return
        if show == self.visible:
            return
        self.visible = show
        if show:
            self._place_windows()
            for win in (self.left_win, self.bottom_win, self.spec_win):
                win.deiconify()
                win.lift()
        else:
            self._hide_spec_popup()
            for win in (self.left_win, self.bottom_win, self.spec_win):
                try:
                    win.withdraw()
                except tk.TclError:
                    pass

    def _place_windows(self):
        monitor = win32api.MonitorFromPoint((0, 0), win32con.MONITOR_DEFAULTTOPRIMARY)
        left, top, right, bottom = win32api.GetMonitorInfo(monitor)['Work']
        work_w = right - left
        work_h = bottom - top

        for win in (self.left_win, self.bottom_win, self.spec_win):
            win.update_idletasks()

        # Left Opponent Card: vertically centered on left edge, clear of corner pockets.
        lw, lh = self.left_win.winfo_reqwidth(), self.left_win.winfo_reqheight()
        lx = left + 8
        ly = top + max(90, (work_h - lh) // 2)
        if getattr(self, '_last_left_pos', None) != (lx, ly):
            self.left_win.geometry(f'+{lx}+{ly}')
            self._last_left_pos = (lx, ly)

        # Bottom Self + Chat Bar: tucked cleanly in the bottom-left span (between bottom-left & bottom-middle pockets).
        bw, bh = self.bottom_win.winfo_reqwidth(), self.bottom_win.winfo_reqheight()
        span_center = left + int(work_w * 0.27)
        bx = max(left + 110, min(left + work_w // 2 - bw - 56, span_center - bw // 2))
        if bx < left + 12:
            bx = left + max(12, (work_w - bw) // 2)
        by = bottom - bh - 4
        if getattr(self, '_last_bottom_pos', None) != (bx, by):
            self.bottom_win.geometry(f'+{bx}+{by}')
            self._last_bottom_pos = (bx, by)

        # Right Spectator Badge: vertically centered on right edge, clear of corner pockets.
        sw, sh = self.spec_win.winfo_reqwidth(), self.spec_win.winfo_reqheight()
        sx = right - sw - 8
        sy = top + max(90, (work_h - sh) // 2)
        if getattr(self, '_last_spec_pos', None) != (sx, sy):
            self.spec_win.geometry(f'+{sx}+{sy}')
            self._last_spec_pos = (sx, sy)

        # Record exact bubble anchors in screen coords:
        # 'left' bubble expands rightward from right edge of left opponent card;
        # 'bottom' bubble expands upward from above the bottom avatar.
        self._last_anchors = {
            'left': (lx + lw + 6, ly + lh // 2),
            'bottom': (bx + 36, by - 4),
        }

    def bubble_anchors(self) -> dict:
        if self._last_anchors is None:
            self._place_windows()
        return dict(self._last_anchors)

    def avatar_centers(self) -> dict[str, tuple[int, int]]:
        """Return exact screen coordinates of the Left and Bottom seated-player avatars for gift FX."""
        if self._last_anchors is None:
            self._place_windows()
        centers = {}
        try:
            self.left_win.update_idletasks()
            lx = self.left_av_lbl.winfo_rootx() + max(23, self.left_av_lbl.winfo_width() // 2)
            ly = self.left_av_lbl.winfo_rooty() + max(23, self.left_av_lbl.winfo_height() // 2)
            centers['left'] = (lx, ly)
        except tk.TclError:
            centers['left'] = (54, 420)
        try:
            self.bottom_win.update_idletasks()
            target_lbl = self.p2_av_lbl if (self._spectating and self.p2_block.winfo_ismapped()) else self.self_av_lbl
            bx = target_lbl.winfo_rootx() + max(20, target_lbl.winfo_width() // 2)
            by = target_lbl.winfo_rooty() + max(20, target_lbl.winfo_height() // 2)
            centers['bottom'] = (bx, by)
        except tk.TclError:
            centers['bottom'] = (300, 960)
        return centers

    def update_state(
        self,
        *,
        left_name: str,
        left_avatar: str,
        left_tag: str,
        left_active: bool,
        self_name: str,
        self_avatar: str,
        self_tag: str,
        self_active: bool,
        spectating: bool = False,
        p2_name: str = '',
        p2_avatar: str = EMPTY_AVATAR,
        p2_tag: str = '',
        p2_active: bool = False,
        spectators: list[dict] | None = None,
        my_id: str = '',
        is_lan: bool = False,
        left_seat: int | None = 1,
        bottom_seat: int | None = 0,
        flowers: int = 0,
        eggs: int = 0,
    ):
        if self._closed:
            return
        spectators = spectators or []
        spec_sig = tuple((m.get('id', ''), m.get('name', ''), sanitize_avatar(m.get('avatar'))) for m in spectators)
        sig = (
            left_name, sanitize_avatar(left_avatar), left_tag, left_active,
            self_name, sanitize_avatar(self_avatar), self_tag, self_active,
            spectating, p2_name, sanitize_avatar(p2_avatar), p2_tag, p2_active,
            spec_sig, my_id, is_lan, left_seat, bottom_seat, int(flowers), int(eggs),
        )
        if sig == self._state_sig:
            return
        self._state_sig = sig
        self._spec_list = list(spectators)
        self._spec_my_id = my_id
        self._spec_mode_is_lan = is_lan
        self._left_seat = left_seat
        self._bottom_seat = bottom_seat
        self._spectating = bool(spectating)

        # Update Sanguosha gift button counts & availability (only seated players can be gifted!)
        left_can_gift = left_seat in (0, 1) and left_name != '空位'
        self.left_flower_btn.set(f'🌸{flowers}', 'soft' if left_can_gift else 'off', enabled=left_can_gift)
        self.left_egg_btn.set(f'🥚{eggs}', 'soft' if left_can_gift else 'off', enabled=left_can_gift)
        p2_can_gift = bottom_seat in (0, 1) and p2_name != '空位'
        self.p2_flower_btn.set(f'🌸{flowers}', 'soft' if p2_can_gift else 'off', enabled=p2_can_gift)
        self.p2_egg_btn.set(f'🥚{eggs}', 'soft' if p2_can_gift else 'off', enabled=p2_can_gift)

        # --- Left opponent card ---
        left_border = OPP_COLOR if left_active else '#39554d'
        left_av_key = (sanitize_avatar(left_avatar), left_border)
        if self._left_av_key != left_av_key:
            self._left_av_key = left_av_key
            self._left_photo = avatar_photo(left_av_key[0], 46, self.left_win,
                                            border_color=left_border, border_width=3 if left_active else 2, bg_hex=BG)
            self.left_av_lbl.configure(image=self._left_photo)
        self.left_name_var.set(left_name or '对手')
        self.left_tag_var.set(left_tag or '等待中')
        self.left_card.configure(highlightbackground=OPP_COLOR if left_active else '#263d36')
        self.left_tag_lbl.configure(fg=OPP_COLOR if left_active else MUTED)

        # --- Bottom bar ---
        if spectating:
            if not self.p2_block.winfo_ismapped():
                self.p2_block.pack(side='left', before=self.self_block)
            p2_border = OPP_COLOR if p2_active else '#39554d'
            p2_key = (sanitize_avatar(p2_avatar), p2_border)
            if self._p2_av_key != p2_key:
                self._p2_av_key = p2_key
                self._p2_photo = avatar_photo(p2_key[0], 38, self.bottom_win,
                                              border_color=p2_border, border_width=2, bg_hex=BG)
                self.p2_av_lbl.configure(image=self._p2_photo)
            self.p2_name_var.set(p2_name or '空位')
            self.p2_tag_var.set(p2_tag or '2号位')
            self.send_btn.set('发弹幕', 'on')
        else:
            if self.p2_block.winfo_ismapped():
                self.p2_block.pack_forget()
            self.send_btn.set('发送', 'on')

        self_border = SELF_COLOR if (self_active or not spectating) else ACCENT
        self_av_key = (sanitize_avatar(self_avatar), self_border, self_active)
        if self._self_av_key != self_av_key:
            self._self_av_key = self_av_key
            self._self_photo = avatar_photo(self_av_key[0], 40, self.bottom_win,
                                            border_color=self_border, border_width=3 if self_active else 2, bg_hex=BG)
            self.self_av_lbl.configure(image=self._self_photo)
        self.self_name_var.set(self_name or '我')
        self.self_tag_var.set(self_tag or '点此改头像/昵称')
        self.bottom_card.configure(highlightbackground=SELF_COLOR if self_active else '#263d36')

        # --- Right Spectator Badge (only rebuild when spectator list actually changes!) ---
        if getattr(self, '_last_spec_badge_sig', None) != (spec_sig, my_id):
            self._last_spec_badge_sig = (spec_sig, my_id)
            self.spec_count_var.set(f'{len(spectators)} 人')
            for child in self.spec_preview_row.winfo_children():
                child.destroy()
            self._badge_photos = []
            if spectators:
                for m in spectators[:3]:
                    is_me = bool(my_id and m.get('id') == my_id)
                    ph = avatar_photo(sanitize_avatar(m.get('avatar')), 22, self.spec_win,
                                      border_color=SELF_COLOR if is_me else ACCENT, border_width=1, bg_hex=BG)
                    self._badge_photos.append(ph)
                    lbl = tk.Label(self.spec_preview_row, image=ph, bg=BG, bd=0, cursor='hand2')
                    lbl.pack(side='left', padx=1)
                    lbl.bind('<Enter>', self._on_spec_enter)
                    lbl.bind('<Leave>', self._on_spec_leave)
                self.spec_preview_row.pack(pady=(4, 0))
            else:
                self.spec_preview_row.pack_forget()

        if self.visible:
            self._place_windows()
            if self.spec_popup_visible:
                self._show_spec_popup()

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._hover_hide_job is not None:
            try:
                self.root.after_cancel(self._hover_hide_job)
            except tk.TclError:
                pass
            self._hover_hide_job = None
        for win in self.managed_windows:
            try:
                if win.winfo_exists():
                    win.destroy()
            except tk.TclError:
                pass
