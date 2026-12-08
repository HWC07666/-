"""Stardew-Valley-style 'Moyu' fishing mini-game with a Straw-Hat Fisherman overseer,
Golden Shorthair cat, secret 3-tier difficulty (1/3/5 fish), and flower/egg exchange shop.
"""
from __future__ import annotations

import random
import time
import tkinter as tk

import win32api
import win32con
from PIL import ImageTk

from . import card
from .panel import ACCENT, BG, CARD, FONT, GOLD, MUTED, NUMBERS, OPP_COLOR, SELF_COLOR, TEXT, WARN, Pill
from .pixel_art import (
    fisherman_sprite,
    golden_cat_sprite,
    pixel_egg_sprite,
    pixel_fish_sprite,
    pixel_flower_sprite,
    pixel_pond_scene,
)

# (key, label, reward_fish, weight, fish_speed, dart_min, dart_max, peek_min, peek_max, fill_rate, drain_rate)
DIFFICULTY_TIERS = {
    'easy': {
        'label': '简单',
        'reward': 1,
        'weight': 0.45,
        'fish_speed': 0.42,
        'dart_range': (1.1, 2.0),
        'peek_interval': (3.4, 5.4),
        'fill_rate': 0.24,
        'drain_rate': 0.13,
        'bar_height': 0.29,
    },
    'medium': {
        'label': '中等',
        'reward': 3,
        'weight': 0.35,
        'fish_speed': 0.72,
        'dart_range': (0.65, 1.35),
        'peek_interval': (2.7, 4.5),
        'fill_rate': 0.21,
        'drain_rate': 0.16,
        'bar_height': 0.26,
    },
    'hard': {
        'label': '困难',
        'reward': 5,
        'weight': 0.20,
        'fish_speed': 1.08,
        'dart_range': (0.35, 0.85),
        'peek_interval': (2.1, 3.7),
        'fill_rate': 0.19,
        'drain_rate': 0.19,
        'bar_height': 0.23,
    },
}

WARNING_DURATION = 0.78
PEEK_GRACE = 0.16  # Fair human reaction buffer after warning ends


class MoyuFishingEngine:
    """Pure simulation of the Stardew catch bar + Fisherman overseer peek state machine."""

    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.state = 'idle'  # 'idle' | 'playing' | 'won' | 'escaped' | 'caught'
        self.difficulty = 'easy'
        self.difficulty_revealed = False
        self.reward_fish = 0

        # Track coordinates: 0.0 = bottom, 1.0 = top
        self.bar_height = 0.27
        self.bar_pos = 0.20
        self.bar_vel = 0.0
        self.fish_pos = 0.35
        self.fish_target = 0.40
        self.fish_timer = 0.8
        self.progress = 0.28
        self.overlapping = False

        # Fisherman overseer state: 'away' | 'warning' | 'peeking'
        self.overseer_state = 'away'
        self.overseer_timer = 3.2
        self.peek_elapsed = 0.0
        self.cat_pose = 'pretend'  # 'fishing' | 'pretend' | 'caught'
        self.mouse_down = False
        self.status_message = '点击「开始摸鱼」下杆，按住鼠标左键控制绿条套住小鱼！'

    def start_round(self, forced_difficulty: str | None = None):
        if forced_difficulty in DIFFICULTY_TIERS:
            tier_key = forced_difficulty
        else:
            keys = list(DIFFICULTY_TIERS.keys())
            weights = [DIFFICULTY_TIERS[k]['weight'] for k in keys]
            tier_key = self.rng.choices(keys, weights=weights, k=1)[0]
        cfg = DIFFICULTY_TIERS[tier_key]
        self.difficulty = tier_key
        self.difficulty_revealed = False
        self.reward_fish = 0
        self.state = 'playing'

        self.bar_height = cfg['bar_height']
        self.bar_pos = 0.18
        self.bar_vel = 0.0
        self.fish_pos = 0.30
        self.fish_target = self.rng.uniform(0.22, 0.78)
        self.fish_timer = self.rng.uniform(*cfg['dart_range'])
        self.progress = 0.28
        self.overlapping = True

        self.overseer_state = 'away'
        self.overseer_timer = self.rng.uniform(*cfg['peek_interval'])
        self.peek_elapsed = 0.0
        self.cat_pose = 'fishing'
        self.mouse_down = False
        self.status_message = '安全！按住鼠标左键让绿条套住小鱼，渔夫冒感叹号时赶紧松手！'

    def step(self, dt: float, mouse_down: bool):
        if self.state != 'playing':
            return
        dt = max(0.0, min(0.05, float(dt)))
        self.mouse_down = bool(mouse_down)
        cfg = DIFFICULTY_TIERS[self.difficulty]

        # 1) Overseer Fisherman peek cycle
        self.overseer_timer -= dt
        if self.overseer_state == 'away':
            if self.overseer_timer <= 0:
                self.overseer_state = 'warning'
                self.overseer_timer = WARNING_DURATION
                self.status_message = '⚠ 草帽渔夫要转头了！快松开鼠标装认真！'
        elif self.overseer_state == 'warning':
            if self.overseer_timer <= 0:
                self.overseer_state = 'peeking'
                self.peek_elapsed = 0.0
                self.overseer_timer = self.rng.uniform(1.25, 1.95)
                self.status_message = '👁 渔夫正在偷看！松开鼠标别动！'
        elif self.overseer_state == 'peeking':
            self.peek_elapsed += dt
            if self.peek_elapsed >= PEEK_GRACE and self.mouse_down:
                self.state = 'caught'
                self.cat_pose = 'caught'
                self.status_message = '被草帽渔夫抓包摸鱼啦！本次摸鱼失败！'
                return
            if self.overseer_timer <= 0:
                self.overseer_state = 'away'
                self.overseer_timer = self.rng.uniform(*cfg['peek_interval'])
                self.status_message = '呼~ 渔夫转回去了，继续按住鼠标摸鱼！'

        # Cat pose reacts immediately to mouse_down & overseer state
        if self.overseer_state == 'peeking' and not self.mouse_down:
            self.cat_pose = 'pretend'
        elif self.mouse_down:
            self.cat_pose = 'fishing'
        else:
            self.cat_pose = 'pretend' if self.overseer_state == 'warning' else 'fishing'

        # 2) Stardew green catch-bar physics
        if self.mouse_down:
            self.bar_vel += 2.35 * dt
        else:
            self.bar_vel -= 2.15 * dt
        self.bar_vel = max(-1.35, min(1.35, self.bar_vel))
        self.bar_pos += self.bar_vel * dt
        max_bar = 1.0 - self.bar_height
        if self.bar_pos <= 0.0:
            self.bar_pos = 0.0
            if self.bar_vel < -0.18:
                self.bar_vel = -self.bar_vel * 0.36  # Iconic Stardew gentle bottom bounce
            else:
                self.bar_vel = 0.0
        elif self.bar_pos >= max_bar:
            self.bar_pos = max_bar
            if self.bar_vel > 0:
                self.bar_vel = 0.0

        # 3) Fish AI movement
        if self.overseer_state == 'peeking' and not self.mouse_down:
            # Fair freeze: when cat obediently pretends during peek, fish hovers & progress pauses
            self.overlapping = (self.bar_pos - 0.04 <= self.fish_pos <= self.bar_pos + self.bar_height + 0.04)
            return

        self.fish_timer -= dt
        if self.fish_timer <= 0:
            self.fish_timer = self.rng.uniform(*cfg['dart_range'])
            span = 0.38 if self.difficulty == 'easy' else (0.58 if self.difficulty == 'medium' else 0.85)
            lo = max(0.06, self.fish_pos - span)
            hi = min(0.94, self.fish_pos + span)
            self.fish_target = self.rng.uniform(lo, hi)

        diff = self.fish_target - self.fish_pos
        max_step = cfg['fish_speed'] * dt
        if abs(diff) <= max_step:
            self.fish_pos = self.fish_target
        else:
            self.fish_pos += max_step if diff > 0 else -max_step
        self.fish_pos = max(0.05, min(0.95, self.fish_pos))

        # 4) Progress meter
        self.overlapping = (self.bar_pos - 0.035 <= self.fish_pos <= self.bar_pos + self.bar_height + 0.035)
        if self.overlapping:
            self.progress = min(1.0, self.progress + cfg['fill_rate'] * dt)
        else:
            self.progress = max(0.0, self.progress - cfg['drain_rate'] * dt)

        if self.progress >= 1.0:
            self.state = 'won'
            self.difficulty_revealed = True
            self.reward_fish = cfg['reward']
            self.cat_pose = 'fishing'
            self.overseer_state = 'away'
            self.status_message = f'🎉 摸鱼成功！揭晓难度：【{cfg["label"]}】，获得 +{cfg["reward"]} 条鱼！'
        elif self.progress <= 0.0:
            self.state = 'escaped'
            self.cat_pose = 'pretend'
            self.overseer_state = 'away'
            self.status_message = '小鱼溜走啦！点击「再摸一次」重新下杆~'

    @property
    def revealed_difficulty_label(self) -> str:
        if not self.difficulty_revealed:
            return '???（成功后揭晓）'
        cfg = DIFFICULTY_TIERS[self.difficulty]
        return f'{cfg["label"]}（+{cfg["reward"]} 条鱼）'


class MoyuDialog:
    """Interactive Stardew-Valley-style pixel fishing window + Flower/Egg exchange shop."""

    SCENE_W = 328
    SCENE_H = 168
    TRACK_W = 76
    TRACK_H = 264

    def __init__(self, root, get_inventory, on_award_fish, on_exchange):
        self.root = root
        self.get_inventory = get_inventory
        self.on_award_fish = on_award_fish
        self.on_exchange = on_exchange
        self.engine = MoyuFishingEngine()
        self._mouse_down = False
        self._last_tick = time.perf_counter()
        self._awarded_this_round = False
        self._tick_job = None

        self.top = tk.Toplevel(root)
        self.top.title('摸鱼池塘 · 星露谷风摸鱼 & 道具兑换')
        self.top.configure(bg=BG)
        self.top.transient(root)
        self.top.resizable(False, False)
        try:
            self.top.iconbitmap(str(card.LOGO.with_suffix('.ico')))
        except tk.TclError:
            pass

        self._load_photos()
        self._build()
        self.top.protocol('WM_DELETE_WINDOW', self.close)
        self.top.bind('<Escape>', lambda e: self.close())
        self._center()
        self._refresh_inventory()
        self._render()
        self._loop()

    def _load_photos(self):
        self.ph_pond = ImageTk.PhotoImage(pixel_pond_scene(self.SCENE_W, self.SCENE_H, 4), master=self.top)
        self.ph_fisherman = {
            pose: ImageTk.PhotoImage(fisherman_sprite(pose, scale=4), master=self.top)
            for pose in ('away', 'warning', 'peeking')
        }
        self.ph_cat = {
            pose: ImageTk.PhotoImage(golden_cat_sprite(pose, scale=4), master=self.top)
            for pose in ('fishing', 'pretend', 'caught')
        }
        self.ph_fish = ImageTk.PhotoImage(pixel_fish_sprite(scale=3), master=self.top)
        self.ph_flower = ImageTk.PhotoImage(pixel_flower_sprite(scale=2), master=self.top)
        self.ph_egg = ImageTk.PhotoImage(pixel_egg_sprite(scale=2), master=self.top)

    def _build(self):
        shell = tk.Frame(self.top, bg=BG, padx=16, pady=14)
        shell.pack(fill='both', expand=True)

        # Header + inventory strip
        hdr = tk.Frame(shell, bg=BG)
        hdr.pack(fill='x', pady=(0, 10))
        tk.Label(hdr, text='🐟 摸鱼池塘', font=(FONT, 13, 'bold'), fg=GOLD, bg=BG).pack(side='left')
        self.inv_var = tk.StringVar(self.top, value='')
        tk.Label(hdr, textvariable=self.inv_var, font=(NUMBERS, 10, 'bold'), fg=ACCENT, bg=CARD,
                 padx=10, pady=4).pack(side='right')

        # Main split: Left = Pixel scene + controls + shop, Right = Stardew vertical fishing bar
        body = tk.Frame(shell, bg=BG)
        body.pack(fill='both', expand=True)

        left_col = tk.Frame(body, bg=BG)
        left_col.pack(side='left', fill='both', expand=True, padx=(0, 12))

        # Pixel Scene Canvas (Straw-hat Fisherman on left pier, Golden Shorthair Cat on right pier)
        scene_wrap = tk.Frame(left_col, bg='#3a2818', padx=3, pady=3)
        scene_wrap.pack(fill='x', pady=(0, 8))
        self.scene_canvas = tk.Canvas(
            scene_wrap, width=self.SCENE_W, height=self.SCENE_H,
            bg='#2a7a9e', highlightthickness=0, bd=0, cursor='hand2',
        )
        self.scene_canvas.pack()
        self.scene_canvas.create_image(0, 0, anchor='nw', image=self.ph_pond)
        self.fisherman_item = self.scene_canvas.create_image(66, 98, anchor='center', image=self.ph_fisherman['away'])
        self.cat_item = self.scene_canvas.create_image(258, 108, anchor='center', image=self.ph_cat['pretend'])
        self.overseer_badge = self.scene_canvas.create_text(
            66, 26, text='背身中 · 安全', font=(FONT, 9, 'bold'), fill='#e8f5f0',
        )
        self.cat_badge = self.scene_canvas.create_text(
            258, 36, text='金渐层待命中', font=(FONT, 9, 'bold'), fill='#ffe49c',
        )

        # Mouse press/release anywhere on the scene or fishing bar controls the catch bar!
        for w in (self.scene_canvas,):
            w.bind('<ButtonPress-1>', self._on_press)
            w.bind('<ButtonRelease-1>', self._on_release)

        # Status & mystery difficulty bar
        info_card = tk.Frame(left_col, bg=CARD, padx=10, pady=8, highlightthickness=1, highlightbackground='#263d36')
        info_card.pack(fill='x', pady=(0, 8))
        row_d = tk.Frame(info_card, bg=CARD)
        row_d.pack(fill='x', pady=(0, 4))
        tk.Label(row_d, text='本轮难度：', font=(FONT, 9), fg=MUTED, bg=CARD).pack(side='left')
        self.diff_var = tk.StringVar(self.top, value='???（成功后揭晓）')
        self.diff_lbl = tk.Label(row_d, textvariable=self.diff_var, font=(FONT, 9, 'bold'), fg=GOLD, bg=CARD)
        self.diff_lbl.pack(side='left')
        tk.Label(row_d, text='简单1鱼 · 中等3鱼 · 困难5鱼', font=(FONT, 8), fg=MUTED, bg=CARD).pack(side='right')

        self.status_var = tk.StringVar(self.top, value=self.engine.status_message)
        self.status_lbl = tk.Label(info_card, textvariable=self.status_var, font=(FONT, 9),
                                   fg=TEXT, bg=CARD, wraplength=310, justify='left', anchor='w')
        self.status_lbl.pack(fill='x')

        btn_row = tk.Frame(left_col, bg=BG)
        btn_row.pack(fill='x', pady=(0, 10))
        self.cast_btn = Pill(btn_row, '🎣 开始摸鱼', self._start_round, 'primary', bold=True, padx=14, pady=6, font_size=9)
        self.cast_btn.pack(side='left')
        tk.Label(btn_row, text='按住池塘或右侧水条 = 抬起绿条，松手 = 装乖',
                 font=(FONT, 8), fg=MUTED, bg=BG).pack(side='left', padx=(8, 0))

        # Exchange Shop Card (Fish -> Sanguosha Flowers & Eggs)
        shop = tk.Frame(left_col, bg=CARD, padx=10, pady=9, highlightthickness=1, highlightbackground='#263d36')
        shop.pack(fill='x')
        tk.Label(shop, text='🎁 摸鱼兑换商店（对局中可点击双方头像送鲜花 / 砸鸡蛋）',
                 font=(FONT, 9, 'bold'), fg=TEXT, bg=CARD).pack(anchor='w', pady=(0, 7))

        for kind, icon_ph, title, rate_txt, fg_col in (
            ('flower', self.ph_flower, '鲜花（绽开特效）', '1条鱼 = 1朵', '#ff8aa6'),
            ('egg', self.ph_egg, '鸡蛋（砸坏流淌特效）', '1条鱼 = 1枚', GOLD),
        ):
            r = tk.Frame(shop, bg=BG, padx=8, pady=5)
            r.pack(fill='x', pady=(0, 5 if kind == 'flower' else 0))
            tk.Label(r, image=icon_ph, bg=BG, bd=0).pack(side='left', padx=(0, 6))
            tk.Label(r, text=title, font=(FONT, 9, 'bold'), fg=fg_col, bg=BG).pack(side='left')
            tk.Label(r, text=rate_txt, font=(FONT, 8), fg=MUTED, bg=BG).pack(side='left', padx=(6, 0))
            Pill(r, '换 5 个', lambda k=kind: self._do_exchange(k, 5), 'soft', padx=8, pady=3, font_size=8).pack(side='right', padx=(4, 0))
            Pill(r, '换 1 个', lambda k=kind: self._do_exchange(k, 1), 'on', padx=8, pady=3, font_size=8).pack(side='right')

        # Right side: Iconic Stardew vertical water track + green catch bar + progress meter
        right_col = tk.Frame(body, bg='#3a2818', padx=5, pady=5)
        right_col.pack(side='right', fill='y')
        self.bar_canvas = tk.Canvas(
            right_col, width=self.TRACK_W, height=self.TRACK_H,
            bg='#244b66', highlightthickness=0, bd=0, cursor='hand2',
        )
        self.bar_canvas.pack(fill='both', expand=True)
        self.bar_canvas.bind('<ButtonPress-1>', self._on_press)
        self.bar_canvas.bind('<ButtonRelease-1>', self._on_release)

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

    def _on_press(self, event=None):
        self._mouse_down = True
        if self.engine.state != 'playing':
            self._start_round()

    def _on_release(self, event=None):
        self._mouse_down = False

    def _start_round(self):
        self._awarded_this_round = False
        self.engine.start_round()
        self.cast_btn.set('🎣 摸鱼中…', 'off', enabled=False)
        self._last_tick = time.perf_counter()

    def _do_exchange(self, kind: str, qty: int):
        ok, msg = self.on_exchange(kind, qty)
        self._refresh_inventory()
        self.status_var.set(msg)
        self.status_lbl.configure(fg=SELF_COLOR if ok else WARN)

    def _refresh_inventory(self):
        fish, flowers, eggs = self.get_inventory()
        self.inv_var.set(f'🐟 鱼: {fish}   🌸 鲜花: {flowers}   🥚 鸡蛋: {eggs}')

    def _loop(self):
        if not self.alive():
            return
        now = time.perf_counter()
        dt = now - self._last_tick
        self._last_tick = now

        if self.engine.state == 'playing':
            self.engine.step(dt, self._mouse_down)
            if self.engine.state != 'playing':
                self._mouse_down = False
                self.cast_btn.set('🎣 再摸一次', 'primary', enabled=True)
                if self.engine.state == 'won' and not self._awarded_this_round:
                    self._awarded_this_round = True
                    self.on_award_fish(self.engine.reward_fish)
                    self._refresh_inventory()

        self._render()
        self._tick_job = self.top.after(16, self._loop)

    def _render(self):
        eng = self.engine
        self.scene_canvas.itemconfigure(self.fisherman_item, image=self.ph_fisherman[eng.overseer_state])
        self.scene_canvas.itemconfigure(self.cat_item, image=self.ph_cat[eng.cat_pose])

        over_txt, over_col = {
            'away': ('背身中 · 安全', '#b6fbe0'),
            'warning': ('! 准备回头 !', '#facc15'),
            'peeking': ('!! 正在偷看 !!', '#ff6b6b'),
        }[eng.overseer_state]
        self.scene_canvas.itemconfigure(self.overseer_badge, text=over_txt, fill=over_col)

        cat_txt, cat_col = {
            'fishing': ('金渐层摸鱼中…', '#ffe49c'),
            'pretend': ('乖巧工作中 ♪', '#b6fbe0'),
            'caught': ('被抓包啦 X_X', '#ff8080'),
        }[eng.cat_pose]
        self.scene_canvas.itemconfigure(self.cat_badge, text=cat_txt, fill=cat_col)

        self.diff_var.set(eng.revealed_difficulty_label)
        self.status_var.set(eng.status_message)
        if eng.state == 'won':
            self.status_lbl.configure(fg=SELF_COLOR)
        elif eng.state in ('caught', 'escaped') or eng.overseer_state == 'peeking':
            self.status_lbl.configure(fg='#ff8080')
        elif eng.overseer_state == 'warning':
            self.status_lbl.configure(fg=OPP_COLOR)
        else:
            self.status_lbl.configure(fg=TEXT)

        # Draw Stardew vertical fishing gauge
        c = self.bar_canvas
        c.delete('all')
        w, h = self.TRACK_W, self.TRACK_H
        pad = 6
        track_x0, track_x1 = pad, w - 22
        track_y0, track_y1 = pad, h - pad
        track_h = track_y1 - track_y0

        # Water background
        c.create_rectangle(track_x0, track_y0, track_x1, track_y1, fill='#2b6e94', outline='#162a38', width=2)
        for wy in range(track_y0 + 18, track_y1 - 8, 26):
            c.create_line(track_x0 + 6, wy, track_x1 - 6, wy, fill='#4c98bd', width=2)

        # Catch bar (green glow when overlapping fish, muted when not)
        by1 = track_y1 - eng.bar_pos * track_h
        by0 = by1 - eng.bar_height * track_h
        bar_fill = '#6be675' if eng.overlapping else '#449e52'
        bar_out = '#d7ffba' if eng.overlapping else '#255c2e'
        c.create_rectangle(track_x0 + 4, by0, track_x1 - 4, by1, fill=bar_fill, outline=bar_out, width=2)

        # Pixel fish inside track
        fy = track_y1 - eng.fish_pos * track_h
        c.create_image((track_x0 + track_x1) / 2, fy, anchor='center', image=self.ph_fish)

        # Right-side progress bar (red -> yellow -> bright green)
        px0, px1 = w - 16, w - pad
        c.create_rectangle(px0, track_y0, px1, track_y1, fill='#192826', outline='#101a18', width=1)
        fill_h = max(0.0, min(1.0, eng.progress)) * track_h
        if fill_h > 1:
            if eng.progress >= 0.65:
                pcol = '#4ade80'
            elif eng.progress >= 0.30:
                pcol = '#facc15'
            else:
                pcol = '#f87171'
            c.create_rectangle(px0 + 1, track_y1 - fill_h, px1 - 1, track_y1 - 1, fill=pcol, outline='')

        # Flashing red border when fisherman is peeking!
        if eng.overseer_state == 'peeking':
            c.create_rectangle(1, 1, w - 2, h - 2, outline='#ff4d4d', width=3)
        elif eng.overseer_state == 'warning':
            c.create_rectangle(1, 1, w - 2, h - 2, outline='#facc15', width=2)

    def alive(self) -> bool:
        return self.top is not None and self.top.winfo_exists()

    def close(self):
        if self._tick_job is not None:
            try:
                self.top.after_cancel(self._tick_job)
            except tk.TclError:
                pass
            self._tick_job = None
        if self.alive():
            self.top.destroy()
        self.top = None
