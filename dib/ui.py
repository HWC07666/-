"""Tk window, game lifecycle, and single-instance handling."""
from __future__ import annotations

import ctypes
import json
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import webbrowser

import tkinter as tk
import win32api
import win32con
from PIL import Image, ImageTk
from tkinter import messagebox, ttk

from . import config, diag
from .autoupdate import (
    RELEASE_NOTES_CURRENT,
    LanUpdateServer,
    check_for_update,
    download_update_exe,
    spawn_replace_and_restart,
)
from .chat_ui import (
    ChatHistoryDialog,
    StickerPickerDialog,
    ask_app_settings,
    ask_boss_hotkey,
    show_welcome_guide,
    show_whats_new,
)
from .display import dpi_context
from .effects import TopmostGiftEffects
from .eight_ball import MODE_8BALL_AI, MODE_8BALL_LAN, MODE_8BALL_PVP, MODE_CLASSIC, MODE_LABELS, MODES, group_label
from .hotkeys import Hotkeys, normalize_boss_key
from .hud import Black8GameHud
from .instance import acquire_instance, claim_instance_mutex, publish_version
from .lan import LanSession
from .moyu_game import MoyuDialog
from .online import OnlineSession
from .overlay import BilliardsOverlay
from .panel import (
    ACCENT,
    GOLD,
    OPP_COLOR,
    SELF_COLOR,
    TEXT,
    AutoUpdateDialog,
    LanDialog,
    MainPanel,
    ResultDialog,
    ask_profile,
    ask_startup_mode,
    format_duration,
    show_update_dialog,
)
from .paths import runtime_directory
from .profile import AI_AVATAR, DEFAULT_AVATAR, EMPTY_AVATAR, random_positive_nickname, sanitize_avatar
from .leaderboard import LeaderboardDialog
from .rank import RankApi, RankController, RankSettings, average_seconds, data_directory
from .runner import BilliardsRunner
from .shell import LayoutSession, ShellDesktop
from .stickers import StickerStore
from .update import fetch_update, release_entries
from .white_ball import WhiteBallDialog, read_texture


RANK_CONSENT = (
    '开启后，每局清台时会向排名服务器提交：\n'
    '  • 本局用时、图标数量、击球次数\n'
    '  • 一个匿名设备标识（由本机系统 ID 加盐哈希得到，无法还原）\n\n'
    '不会上传图标名称、桌面截图或任何个人文件信息。可随时在主窗口关闭。\n\n'
    '是否开启全球排名？'
)
RANK_INTRO = '现在可以和全球玩家比谁清台更快了。\n\n' + RANK_CONSENT


_last_log = {}


def _write_log(name, text):
    text = text.encode('utf-8')[:diag.MAX_BYTES].decode('utf-8', errors='ignore')
    now = time.monotonic()
    previous = _last_log.get(name)
    if previous is not None and previous[0] == text and now - previous[1] < 60:
        return
    try:
        (runtime_directory() / name).write_text(text, encoding='utf-8')
        _last_log[name] = (text, now)
    except OSError:
        pass


def describe_error(error):
    """The error text plus where it was raised (``file.py:line in function``).

    A bare message such as "'NoneType' object is not iterable" says nothing on its own; the
    location lets a player's screenshot pin the bug down. The last frame inside this package wins.
    """
    frames = traceback.extract_tb(error.__traceback__)
    frame = next((f for f in reversed(frames) if 'dib' in f.filename.replace('\\', '/').split('/')), None)
    frame = frame or (frames[-1] if frames else None)
    where = f'{os.path.basename(frame.filename)}:{frame.lineno} in {frame.name}' if frame else ''
    text = f'{error}\n\n出错位置：{where}' if where else str(error)
    return f'{text}\n\n详细信息见 %TEMP%\\DesktopIconBilliards\\error.log'


class DesktopBilliardsApp:
    """Own the Tk window, the layout journal and the animation runner."""

    def __init__(self, root, instance_handle):
        self.root = root
        self.instance_handle = instance_handle
        self.runner = None
        self.session = None
        self.watchdog = None
        self.donation = None
        self.closing = False
        self.deadline = 0.0
        self.journal = runtime_directory() / 'layout.json'
        root.title(config.WINDOW_TITLE)
        root.resizable(False, False)
        try:
            root.iconbitmap(str(config.ICON_PATH))
        except tk.TclError:
            pass
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-2))
        self.rank = self.make_rank()
        self.rank_offered = False
        self.guide_enabled = True
        self.leaderboard_dialog = None
        self.result_dialog = None
        self.result_serial = None
        self.result_attempt_serial = None
        self.result_attempts = 0
        self.result_retry_at = 0.
        self.restart_after_serial = None
        self.round_snapshot = None
        self.result_observation = None
        self.update_results = queue.SimpleQueue()
        self.update_progress_queue = queue.SimpleQueue()
        self.available_update = None
        self.update_dialog = None
        self.update_cancel = threading.Event()
        self.update_checking = False
        self.settings = self.make_settings()
        self.custom_update_url = str(self.settings.get('update_url', '') or config.UPDATE_URL or '').strip()
        self.lan_update_server = LanUpdateServer()
        self.lan_update_server.start()
        self.white_ball_dialog = None
        self.white_texture = None
        self.white_texture_path = self.settings.path.parent / 'white-ball.png'
        if self.white_texture_path.exists():
            try:
                self.white_texture = read_texture(self.white_texture_path)
            except (OSError, ValueError, Image.DecompressionBombError):
                _write_log('white-ball.log', traceback.format_exc())
        self.felt_enabled = bool(self.settings.get('felt', True))
        saved_mode = self.settings.get('mode', MODE_8BALL_AI)
        self.mode = saved_mode if saved_mode in MODES else MODE_8BALL_AI
        saved_nick = str(self.settings.get('nickname', '') or '').strip()[:16]
        self.nickname = saved_nick or random_positive_nickname()
        self.avatar = sanitize_avatar(self.settings.get('avatar', DEFAULT_AVATAR))
        self.profile_initialized = bool(self.settings.get('profile_initialized', False))
        self.intro_shown = bool(self.settings.get('intro_shown', False))
        self.seen_version = str(self.settings.get('seen_version', '') or '').strip()
        self.boss_key = normalize_boss_key(self.settings.get('boss_key'))
        self.toolbar_mode = 'autohide' if self.settings.get('toolbar_mode') == 'autohide' else 'fixed'
        self.in_game = False
        self._poll_active = False
        self._hotkey_poll_active = False
        self._autohide_y = None
        self._autohide_leave_since = None
        self._autohide_tucked = False
        self.boss_hidden = False
        self._boss_saved_windows = []
        self.fish_count = max(0, int(self.settings.get('fish_count', 0) or 0))
        self.flower_count = max(0, int(self.settings.get('flower_count', 0) or 0))
        self.egg_count = max(0, int(self.settings.get('egg_count', 0) or 0))
        self.sticker_store = StickerStore(self.settings.path.parent / 'stickers')
        self.chat_history: list[dict] = []
        self.sticker_dialog = None
        self.chat_dialog = None
        self.moyu_dialog = None
        self.gift_fx = TopmostGiftEffects(root)
        self.lan_session = None
        self._pending_lan_session = None
        self.lan_dialog = None
        self.lan_guide_allowed = True
        self.last_lan_button_state = None
        self.stealth_announced = False
        self.toolbar_hidden = False
        self.toolbar_eye = None
        self.toolbar_region = None
        self.toolbar_hover_since = None
        self.toolbar_leave_since = None
        self.panel = panel = MainPanel(root, config.VERSION, {
            'cycle_mode': self.open_mode_menu,
            'leave_or_switch': self.leave_or_switch_mode,
            'open_moyu': self.open_moyu,
            'open_settings': self.open_settings,
            'toggle_boss_hide': self.toggle_boss_hide,
            'config_boss_key': self.open_settings,
            'set_spin': self.set_spin,
            'restart': self.restart, 'toggle_guide': self.toggle_guide, 'toggle_rank': self.toggle_rank,
            'check_updates': lambda: self.check_updates(manual=True),
            'quit': self.close, 'toggle_felt': self.toggle_felt,
            'leaderboard': self.show_leaderboard,
            'white_ball': self.show_white_ball,
        }, config.CREDIT)
        self.game_hud = Black8GameHud(
            root,
            on_edit_profile=self.edit_profile,
            on_send_chat=self.send_chat_message,
            on_open_room=self.open_lan,
            on_open_stickers=self.open_stickers,
            on_open_history=self.open_history,
            on_send_gift=self.send_gift,
        )
        publish_version(root, config.VERSION)
        self.time_title, self.time_value = panel.time_title, panel.time_value
        self.count_title, self.count_value = panel.count_title, panel.count_value
        self.remaining_title, self.remaining_value = panel.remaining_title, panel.remaining_value
        self.refresh_buttons()
        root.protocol('WM_DELETE_WINDOW', self.close)
        self.place_window()
        self.hotkeys = Hotkeys(self.boss_key['vk'], self.boss_key['mods'])
        self._startup_flow_started = False
        self.root.withdraw()
        root.after(20, self.startup_update_gate)
        root.after(28000, self._periodic_update_check)

    def startup_update_gate(self):
        """Check for newer releases FIRST on launch, before showing profile/mode/game windows."""
        if self.closing:
            return
        self.root.withdraw()
        online_url = self.custom_update_url or config.UPDATE_URL
        result_q: queue.SimpleQueue = queue.SimpleQueue()

        def worker():
            try:
                info = check_for_update(
                    config.VERSION,
                    online_url=online_url,
                    lan_timeout=0.65,
                    scan_subnet=False,
                )
                result_q.put(info)
            except Exception:
                _write_log('update.log', traceback.format_exc())
                result_q.put(None)

        threading.Thread(target=worker, name='Moyu-StartupUpdateCheck', daemon=True).start()
        deadline = time.monotonic() + 2.6

        def poll_gate():
            if self.closing or self._startup_flow_started:
                return
            try:
                info = result_q.get_nowait()
            except queue.Empty:
                if time.monotonic() < deadline:
                    self.root.after(50, poll_gate)
                    return
                # Timed out (e.g. offline); continue smoothly into startup_flow.
                self._launch_startup_flow()
                return

            if info:
                self.available_update = info
                self.refresh_buttons()
                self.open_update_dialog(on_dismiss=self._launch_startup_flow)
            else:
                self._launch_startup_flow()

        self.root.after(50, poll_gate)

    def _launch_startup_flow(self):
        if self.closing or self._startup_flow_started:
            return
        self._startup_flow_started = True
        self.startup_flow()

    def startup_flow(self):
        """Show first-time profile setup & welcome guide (or post-update changelog), then enter standby."""
        if self.closing:
            return
        self.root.withdraw()
        was_first_run = not self.profile_initialized
        if was_first_run:
            chosen = ask_profile(
                self.root,
                self.nickname,
                self.avatar,
                title='首次设置摸鱼台球头像与昵称',
                first_time=True,
            )
            if self.closing:
                return
            if chosen is not None:
                self.nickname, self.avatar = chosen
            self.profile_initialized = True
            self.settings.update(
                nickname=self.nickname,
                avatar=self.avatar,
                profile_initialized=True,
            )
            show_welcome_guide(self.root, config.VERSION)
            if self.closing:
                return
            self.intro_shown = True
            self.seen_version = config.VERSION
            self.settings.update(intro_shown=True, seen_version=config.VERSION)
        elif self.seen_version != config.VERSION:
            show_whats_new(
                self.root,
                config.VERSION,
                self.seen_version or '旧版本',
                RELEASE_NOTES_CURRENT,
            )
            if self.closing:
                return
            self.intro_shown = True
            self.seen_version = config.VERSION
            self.settings.update(intro_shown=True, seen_version=config.VERSION)

        self.in_game = False
        self._set_standby_labels()
        self.refresh_buttons()
        self.root.deiconify()
        self.place_window()
        self._ensure_poll()

    def _set_standby_labels(self):
        self.time_title.set('状态')
        self.time_value.set('待机中')
        self.count_title.set('鱼 / 花 / 蛋')
        self.count_value.set(f'{self.fish_count}/{self.flower_count}/{self.egg_count}')
        self.remaining_title.set('昵称')
        self.remaining_value.set(self.nickname)
        self.panel.set_turn_color(ACCENT)
        self.panel.set_notice('点「▶ 开始游戏」选择人机、局域网或跨网在线黑8，或直接点「🐟摸鱼」玩摸鱼小游戏！')

    def edit_profile(self):
        chosen = ask_profile(
            self.root,
            self.nickname,
            self.avatar,
            title='修改头像与昵称',
            first_time=False,
        )
        if chosen is None:
            return None
        new_name, new_avatar = chosen
        self.nickname = new_name
        self.avatar = sanitize_avatar(new_avatar)
        self.profile_initialized = True
        self.settings.update(
            nickname=self.nickname,
            avatar=self.avatar,
            profile_initialized=True,
        )
        self.refresh_buttons()
        if not self.in_game:
            self.remaining_value.set(self.nickname)
        if self.lan_session is not None:
            self.lan_session.set_profile(name=self.nickname, avatar=self.avatar)
        if self.runner and self.runner.shown.is_set():
            self.runner.overlay.request_profile(self.nickname, self.avatar)
        self._sync_hud(self.round_snapshot)
        return self.nickname, self.avatar

    def send_chat_message(self, text: str) -> bool:
        cleaned = ' '.join((text or '').splitlines()).strip()[:60]
        if not cleaned:
            return False
        if self.mode == MODE_8BALL_LAN and self.lan_session is not None:
            return self.lan_session.send_danmaku(cleaned)
        if self.runner and self.runner.shown.is_set():
            self.runner.overlay.request_speech_bubble('bottom', self.nickname, cleaned, is_self=True)
            self._record_chat_entry({
                'kind': 'text',
                'sender': self.nickname,
                'avatar': self.avatar,
                'text': cleaned,
                'is_self': True,
                'spectator': False,
                'ts': time.time(),
            })
            return True
        return False

    def send_sticker_item(self, item):
        if self.mode == MODE_8BALL_LAN and self.lan_session is not None:
            self.lan_session.send_sticker(item.sticker_id, item.fmt, item.b64)
            return
        if self.runner and self.runner.shown.is_set():
            self.runner.overlay.request_sticker_bubble('bottom', self.nickname, item.b64, is_self=True)
            self._record_chat_entry({
                'kind': 'sticker',
                'sender': self.nickname,
                'avatar': self.avatar,
                'sticker_id': item.sticker_id,
                'fmt': item.fmt,
                'b64': item.b64,
                'is_self': True,
                'spectator': False,
                'ts': time.time(),
            })

    def open_stickers(self):
        if self.sticker_dialog is not None and self.sticker_dialog.alive():
            self.sticker_dialog.refresh()
            self.sticker_dialog.top.lift()
            self.sticker_dialog.top.focus_set()
            return
        self.sticker_dialog = StickerPickerDialog(self.root, self.sticker_store, self.send_sticker_item)

    def open_history(self):
        if self.chat_dialog is not None and self.chat_dialog.alive():
            self.chat_dialog.sync(self.chat_history)
            self.chat_dialog.top.lift()
            self.chat_dialog.top.focus_set()
            return
        self.chat_dialog = ChatHistoryDialog(
            self.root,
            self.sticker_store,
            self.chat_history,
            on_collect_sticker=lambda: (self.sticker_dialog.refresh()
                                        if self.sticker_dialog is not None and self.sticker_dialog.alive() else None),
        )

    def _record_chat_entry(self, entry: dict):
        self.chat_history.append(entry)
        if len(self.chat_history) > 200:
            self.chat_history = self.chat_history[-200:]
        if self.chat_dialog is not None and self.chat_dialog.alive():
            self.chat_dialog.sync(self.chat_history)
        if self.lan_dialog is not None and self.lan_dialog.alive():
            self.lan_dialog.sync_chat(self.chat_history)

    # -- Moyu fishing game, currency & Sanguosha flower/egg gifts ----------
    def get_moyu_inventory(self) -> tuple[int, int, int]:
        return self.fish_count, self.flower_count, self.egg_count

    def _save_moyu_inventory(self):
        self.settings.update(
            fish_count=self.fish_count,
            flower_count=self.flower_count,
            egg_count=self.egg_count,
        )
        if not self.in_game:
            self.count_value.set(f'{self.fish_count}/{self.flower_count}/{self.egg_count}')
        self.refresh_buttons()
        self._sync_hud(self.round_snapshot)

    def award_moyu_fish(self, amount: int):
        if amount > 0:
            self.fish_count += int(amount)
            self._save_moyu_inventory()

    def exchange_moyu_item(self, kind: str, qty: int) -> tuple[bool, str]:
        qty = max(1, int(qty))
        if self.fish_count < qty:
            return False, f'鱼不够啦！当前只有 {self.fish_count} 条鱼，快继续摸鱼赚鱼吧~'
        self.fish_count -= qty
        if kind == 'flower':
            self.flower_count += qty
            label = f'{qty} 朵鲜花 🌸'
        else:
            self.egg_count += qty
            label = f'{qty} 枚鸡蛋 🥚'
        self._save_moyu_inventory()
        return True, f'兑换成功！获得 {label}（剩余 {self.fish_count} 条鱼）'

    def open_moyu(self):
        if self.moyu_dialog is not None and self.moyu_dialog.alive():
            self.moyu_dialog._refresh_inventory()
            self.moyu_dialog.top.lift()
            self.moyu_dialog.top.focus_set()
            return
        self.moyu_dialog = MoyuDialog(
            self.root,
            self.get_moyu_inventory,
            self.award_moyu_fish,
            self.exchange_moyu_item,
        )

    def send_gift(self, target_seat: int, gift: str):
        if target_seat not in (0, 1) or gift not in ('flower', 'egg'):
            return
        if gift == 'flower':
            if self.flower_count < 1:
                messagebox.showinfo('鲜花不足', '你还没有鲜花哦！先去「🐟 摸鱼」赚鱼兑换鲜花吧~', parent=self.root)
                self.open_moyu()
                return
            self.flower_count -= 1
        else:
            if self.egg_count < 1:
                messagebox.showinfo('鸡蛋不足', '你还没有鸡蛋哦！先去「🐟 摸鱼」赚鱼兑换鸡蛋吧~', parent=self.root)
                self.open_moyu()
                return
            self.egg_count -= 1
        self._save_moyu_inventory()
        if self.moyu_dialog is not None and self.moyu_dialog.alive():
            self.moyu_dialog._refresh_inventory()

        if self.mode == MODE_8BALL_LAN and self.lan_session is not None:
            self.lan_session.send_gift(target_seat, gift)
            return

        target_name = ('电脑 AI' if self.mode == MODE_8BALL_AI else '玩家2') if target_seat == 1 else self.nickname
        self._play_gift_fx(target_seat, gift, self.nickname)
        self._record_chat_entry({
            'kind': 'gift',
            'sender': self.nickname,
            'avatar': self.avatar,
            'target_seat': target_seat,
            'target_name': target_name,
            'gift': gift,
            'is_self': True,
            'spectator': False,
            'ts': time.time(),
        })

    def _play_gift_fx(self, target_seat: int, gift: str, sender_name: str):
        if self.boss_hidden or self.game_hud is None or not self.game_hud.visible:
            return
        if self.mode == MODE_8BALL_LAN and self.lan_session is not None:
            roster = self.lan_session.room_snapshot()
            seats = roster.get('seats') or [None, None]
            my_id = roster.get('my_id', '')
            local_seat = 0 if (my_id and my_id == seats[0]) else (1 if (my_id and my_id == seats[1]) else None)
            if local_seat in (0, 1):
                slot = 'bottom' if target_seat == local_seat else 'left'
            else:
                slot = 'left' if target_seat == 0 else 'bottom'
        else:
            slot = 'bottom' if target_seat == 0 else 'left'
        centers = self.game_hud.avatar_centers()
        center = centers.get(slot)
        if center is not None and self.gift_fx is not None:
            self.gift_fx.play(slot, gift, center, sender_name=sender_name)

    # -- Settings (toolbar fixed vs top auto-hide + customizable Boss Key) --
    def open_settings(self):
        res = ask_app_settings(
            self.root,
            self.toolbar_mode,
            self.boss_key['vk'],
            self.boss_key['mods'],
        )
        if res is None:
            return
        self.toolbar_mode = 'autohide' if res.get('toolbar_mode') == 'autohide' else 'fixed'
        self.boss_key = {'vk': res['vk'], 'mods': res['mods'], 'label': res['label']}
        self.settings.update(toolbar_mode=self.toolbar_mode, boss_key=self.boss_key)
        self.hotkeys.set_boss_key(res['vk'], res['mods'])
        self._apply_toolbar_mode()
        self.refresh_buttons()

    def _apply_toolbar_mode(self):
        use_autohide = bool(self.in_game and self.toolbar_mode == 'autohide')
        self.panel.set_drag_enabled(not use_autohide)
        self._autohide_leave_since = None
        if not use_autohide:
            self._autohide_tucked = False
            self._autohide_y = None
            if not self.boss_hidden and not self.toolbar_hidden:
                self.place_window()
        else:
            # Snap cleanly to top-center of primary monitor work area, ready to auto-hide.
            self.root.update_idletasks()
            monitor = win32api.MonitorFromPoint((0, 0), win32con.MONITOR_DEFAULTTOPRIMARY)
            left, top, right, _ = win32api.GetMonitorInfo(monitor)['Work']
            w = self.root.winfo_reqwidth()
            x = left + max(0, (right - left - w) // 2)
            self._autohide_y = float(top)
            self._autohide_tucked = False
            self.root.geometry(f'+{x}+{top}')

    def config_boss_key(self):
        self.open_settings()

    def toggle_boss_hide(self):
        if self.closing:
            return
        self.boss_hidden = not self.boss_hidden
        if self.runner is not None:
            self.runner.overlay.want_hidden = self.boss_hidden
        if self.gift_fx is not None:
            self.gift_fx.set_hidden(self.boss_hidden)
        if self.boss_hidden:
            if self.game_hud is not None:
                self.game_hud.set_visible(False)
            hud = getattr(self, 'game_hud', None)
            hud_wins = set(hud.managed_windows) if hud is not None else set()
            self._boss_saved_windows = []
            for child in list(self.root.winfo_children()):
                if isinstance(child, tk.Toplevel) and child not in hud_wins and child is not self.toolbar_eye:
                    try:
                        if child.winfo_exists() and child.state() != 'withdrawn':
                            self._boss_saved_windows.append(child)
                            child.withdraw()
                    except tk.TclError:
                        pass
            if self.toolbar_eye is not None:
                try:
                    self.toolbar_eye.withdraw()
                except tk.TclError:
                    pass
            try:
                self.root.withdraw()
            except tk.TclError:
                pass
        else:
            if not self.toolbar_hidden:
                try:
                    self.root.deiconify()
                    self.root.lift()
                except tk.TclError:
                    pass
            for child in self._boss_saved_windows:
                try:
                    if child.winfo_exists():
                        child.deiconify()
                        child.lift()
                except tk.TclError:
                    pass
            self._boss_saved_windows = []
            self._sync_hud(self.round_snapshot)

    @staticmethod
    def make_rank():
        """Ranking is optional: a missing or invalid server address just disables it."""
        if config.RANK_URL:
            try:
                api = RankApi(config.RANK_URL, config.VERSION)
                return RankController(api, RankSettings(data_directory() / 'rank.json'))
            except (ValueError, OSError):
                _write_log('rank.log', traceback.format_exc())
        return RankController(None, None)

    @staticmethod
    def make_settings():
        """Window layout and position, and the table-frame switch (kept across runs)."""
        try:
            return RankSettings(data_directory() / 'ui.json')
        except OSError:
            return RankSettings(runtime_directory() / 'ui.json')

    def refresh_rank_button(self):
        if self.mode != MODE_CLASSIC:
            self.panel.set_look('rank', '排名(仅经典)', 'off', enabled=False)
            return
        if not self.rank.available:
            self.panel.set_look('rank', '排名 —', 'off', enabled=False)
            return
        on = self.rank.enabled
        self.panel.set_look('rank', '排名 开' if on else '排名 关', 'on' if on else 'off', enabled=True)

    def refresh_buttons(self):
        if self.lan_session is not None and self.mode == MODE_8BALL_LAN:
            roster = self.lan_session.room_snapshot()
            count = len(roster.get('members') or [])
            room_tag = '在线房' if getattr(self.lan_session, 'is_online', False) else '房间'
            if roster.get('match_started'):
                self.panel.set_look('mode', f'{room_tag} ({count}人)', 'on')
            elif self.lan_session.role == 'host':
                self.panel.set_look('mode', f'选座中 ({count}人)', 'gold')
            elif self.lan_session.connected:
                self.panel.set_look('mode', f'选座中 ({count}人)', 'on')
            else:
                self.panel.set_look('mode', f'{room_tag}已断开', 'off')
            self.panel.set_leave_visible(True, '离开房间', 'soft')
        elif not self.in_game:
            self.panel.set_look('mode', '▶ 开始游戏', 'primary')
            self.panel.set_leave_visible(False)
        else:
            self.panel.set_look('mode', f'模式: {MODE_LABELS[self.mode]}',
                                'on' if self.mode != MODE_CLASSIC else 'soft')
            self.panel.set_leave_visible(True, '换模式', 'soft')
        self.refresh_rank_button()
        if self.mode == MODE_8BALL_LAN and not self.lan_guide_allowed:
            self.panel.set_look('guide', '辅助线 房禁', 'off', enabled=False)
        else:
            self.panel.set_look('guide', '辅助线 开' if self.guide_enabled else '辅助线 关',
                                'on' if self.guide_enabled else 'off', enabled=True)
        self.panel.set_look('moyu', f'🐟摸鱼({self.fish_count})', 'gold')
        bar_tag = '顶藏' if self.toolbar_mode == 'autohide' else '固定'
        self.panel.set_look('boss', f'🙈 老板键({self.boss_key["label"]})', 'soft')
        self.panel.set_look('settings', f'⚙ 设置({bar_tag})', 'ghost')
        self.panel.set_look('felt', '台面 开' if self.felt_enabled else '台面 关')
        self.panel.set_look('restart', '重开', 'primary' if self.in_game else 'off', enabled=self.in_game)
        if self.available_update:
            self.panel.set_look('update', f'有可用更新 v{self.available_update["version"]}', 'primary', enabled=True)
        elif not self.update_checking:
            self.panel.set_look('update', '更新', 'ghost', enabled=True)

    def set_spin(self, sx, sy):
        if self.runner and self.runner.shown.is_set():
            self.runner.overlay.request_spin(sx, sy)

    def open_lan(self, initial_tab: str = 'lan'):
        if self.lan_dialog is not None and self.lan_dialog.alive():
            if not self.get_lan_status().get('role'):
                self.lan_dialog.select_tab(initial_tab)
            self.lan_dialog.top.lift()
            self.lan_dialog.top.focus_set()
            return
        self.lan_dialog = LanDialog(
            self.root,
            {
                'host': self.start_lan_host,
                'join': self.join_lan_room,
                'host_online': self.start_online_host,
                'join_online': self.join_online_room,
                'leave': self.leave_lan,
                'sit': self.lan_sit,
                'stand': self.lan_stand,
                'start_match': self.lan_start_match,
                'return_lobby': self.lan_return_lobby,
                'send_danmaku': self.send_danmaku,
                'edit_profile': self.edit_profile,
                'open_stickers': self.open_stickers,
                'open_history': self.open_history,
                'on_collect_sticker': lambda: (self.sticker_dialog.refresh()
                                               if self.sticker_dialog is not None and self.sticker_dialog.alive() else None),
            },
            self.get_lan_status,
            sticker_store=self.sticker_store,
            get_chat_history=lambda: self.chat_history,
            initial_tab=initial_tab,
        )

    def lan_sit(self, seat_idx):
        if self.lan_session is not None:
            self.lan_session.request_sit(seat_idx)

    def lan_stand(self, target_id=None):
        if self.lan_session is not None:
            self.lan_session.request_stand(target_id)

    def lan_start_match(self):
        if self.lan_session is not None:
            return self.lan_session.request_start_match()
        return False

    def lan_return_lobby(self):
        if self.lan_session is not None:
            self.lan_session.request_return_lobby()

    def send_danmaku(self, text):
        if self.lan_session is not None:
            return self.lan_session.send_danmaku(text)
        return False

    def get_lan_status(self):
        if self.lan_session is None or self.mode != MODE_8BALL_LAN:
            return {'role': '', 'connected': False, 'address': '', 'guide_allowed': True,
                    'is_online': False, 'is_private': False, 'roster': {}}
        addr = self.lan_session.address_text
        if self.lan_session.role == 'guest' and self.lan_session.peer_address:
            addr = f'{self.lan_session.peer_address[0]}:{self.lan_session.peer_address[1]}'
        return {
            'role': self.lan_session.role,
            'connected': self.lan_session.connected,
            'address': addr,
            'guide_allowed': self.lan_guide_allowed,
            'is_online': bool(getattr(self.lan_session, 'is_online', False)),
            'is_private': bool(getattr(self.lan_session, 'is_private', False)),
            'roster': self.lan_session.room_snapshot(),
        }

    def _attach_room_session(self, session, guide_allowed: bool):
        if self.lan_session is not None and self.lan_session is not session:
            self.lan_session.close()
        self.lan_session = session
        self.mode = MODE_8BALL_LAN
        self.lan_guide_allowed = bool(guide_allowed)
        if self.result_dialog is not None:
            self.result_dialog.close()
            self.result_dialog = None
        if self.runner and self.runner.shown.is_set():
            self.runner.overlay.request_lan_session(session)
            self._pending_lan_session = None
        else:
            self._pending_lan_session = session
        self.refresh_buttons()
        self._sync_hud(self.round_snapshot)

    def start_lan_host(self, room, guide_allowed):
        session = LanSession('host', room=room, nickname=self.nickname, avatar=self.avatar,
                             guide_allowed=guide_allowed)
        try:
            session.start_host()
        except OSError as exc:
            session.close()
            return False, f'无法开启局域网监听端口：{exc}'
        self._attach_room_session(session, guide_allowed)
        return True, ''

    def join_lan_room(self, host, port):
        session = LanSession('guest', nickname=self.nickname, avatar=self.avatar)
        try:
            session.connect_guest(host, port)
        except OSError as exc:
            session.close()
            return False, f'无法连接到 {host}:{port}（{exc}）。请确认双方在同一局域网且房主已创建房间，必要时放行 Windows 防火墙。'
        self._attach_room_session(session, session.guide_allowed)
        return True, ''

    def start_online_host(self, room, guide_allowed, is_private=False):
        session = OnlineSession('host', room=room, nickname=self.nickname, avatar=self.avatar,
                                guide_allowed=guide_allowed, is_private=bool(is_private))
        try:
            session.start_host()
        except (OSError, ValueError, RuntimeError) as exc:
            session.close()
            return False, f'无法连接在线联机节点：{exc}\n请检查网络连接后重试。'
        self._attach_room_session(session, guide_allowed)
        return True, ''

    def join_online_room(self, room_code):
        session = OnlineSession('guest', nickname=self.nickname, avatar=self.avatar)
        try:
            session.connect_guest(room_code)
        except (OSError, ValueError, RuntimeError) as exc:
            session.close()
            return False, str(exc)
        self._attach_room_session(session, session.guide_allowed)
        return True, ''

    def leave_lan(self):
        self._pending_lan_session = None
        if self.lan_session is not None:
            self.lan_session.close()
            self.lan_session = None
        saved = self.settings.get('mode', MODE_8BALL_AI)
        self.mode = saved if saved in MODES else MODE_8BALL_AI
        self.lan_guide_allowed = True
        if self.in_game or self.runner is not None:
            self.stop_game_to_standby()
        else:
            self.refresh_buttons()
            self._sync_hud(self.round_snapshot)

    def leave_room_to_scan(self):
        """Leave the current LAN or Online room (mid-match or round-end) and return to the room browser."""
        was_online = bool(getattr(self.lan_session, 'is_online', False))
        self.leave_lan()
        self.open_lan(initial_tab='online' if was_online else 'lan')

    def leave_or_switch_mode(self):
        """Toolbar shortcut: leave room back to browser when in a room, or open mode switcher otherwise."""
        if self.lan_session is not None:
            self.leave_room_to_scan()
        else:
            self.open_mode_menu(force_picker=True)

    def open_mode_menu(self, *, force_picker: bool = False):
        if not force_picker and self.mode == MODE_8BALL_LAN and self.lan_session is not None:
            self.open_lan()
            return
        choice = ask_startup_mode(
            self.root,
            self.nickname,
            self.avatar,
            on_edit_profile=self.edit_profile,
            is_startup=False,
            in_game=self.in_game,
        )
        if choice is None or self.closing:
            return
        if choice == 'standby':
            self.stop_game_to_standby()
            return
        if choice in ('lan', 'online'):
            if self.lan_session is not None:
                self.leave_lan()
            self.open_lan(initial_tab=choice)
            return
        if self.lan_session is not None:
            self._pending_lan_session = None
            self.lan_session.close()
            self.lan_session = None
            self.lan_guide_allowed = True
            if self.runner and self.runner.shown.is_set():
                self.runner.overlay.request_lan_session(None)
        target = {'ai': MODE_8BALL_AI, 'pvp': MODE_8BALL_PVP, 'classic': MODE_CLASSIC}.get(choice, MODE_8BALL_AI)
        self.mode = target
        self.settings.update(mode=self.mode)
        self.refresh_buttons()
        if self.result_dialog is not None:
            self.result_dialog.close()
            self.result_dialog = None
        if not self.in_game or self.runner is None:
            self.start()
        elif self.runner.shown.is_set():
            if self.round_snapshot is not None:
                self.restart_after_serial = self.round_snapshot.round_serial
            self.runner.overlay.request_mode(self.mode)
        self._sync_hud(self.round_snapshot)

    def stop_game_to_standby(self):
        """Exit the desktop billiard overlay back to the lightweight standby toolbar without quitting."""
        self._pending_lan_session = None
        if self.lan_session is not None:
            self.lan_session.close()
            self.lan_session = None
        if self.result_dialog is not None:
            self.result_dialog.close()
            self.result_dialog = None
        if self.game_hud is not None:
            self.game_hud.set_visible(False)
        try:
            self.restore()
        except Exception as exc:
            self.fail(exc)
            return
        self.in_game = False
        self.round_snapshot = None
        self.show_toolbar()
        self._apply_toolbar_mode()
        self._set_standby_labels()
        self.refresh_buttons()

    # -- toolbar position --------------------------------------------------
    def place_window(self):
        root = self.root
        root.update_idletasks()
        width, height = root.winfo_reqwidth(), root.winfo_reqheight()
        monitor = win32api.MonitorFromPoint((0, 0), win32con.MONITOR_DEFAULTTOPRIMARY)
        left, top, right, bottom = win32api.GetMonitorInfo(monitor)['Work']
        x, y = self.settings.get('bar_x'), self.settings.get('bar_y')
        if not (isinstance(x, int) and isinstance(y, int)):
            x, y = left + max(0, (right - left - width) // 2), top + 2
        else:
            monitor = win32api.MonitorFromPoint((x, y), win32con.MONITOR_DEFAULTTONEAREST)
            left, top, right, bottom = win32api.GetMonitorInfo(monitor)['Work']
        x = max(left, min(x, right - width))
        y = max(top, min(y, bottom - height))
        root.geometry(f'+{x}+{y}')

    def remember_position(self):
        if self.root.state() == 'normal' and not (self.in_game and self.toolbar_mode == 'autohide'):
            self.settings.update(bar_x=self.root.winfo_x(), bar_y=self.root.winfo_y())

    def offer_rank(self):
        """Ask once, on the first run after the feature exists, whether to join the ranking."""
        if self.closing or not self.rank.needs_prompt:
            return
        self.rank.mark_prompted()
        if messagebox.askyesno('全球排名', RANK_INTRO, parent=self.root):
            self.rank.set_enabled(True)
        self.refresh_rank_button()

    def toggle_rank(self):
        if not self.rank.available:
            return
        if self.rank.enabled:
            self.rank.set_enabled(False)
        elif messagebox.askokcancel('全球排名', RANK_CONSENT, parent=self.root):
            self.rank.set_enabled(True)
        self.refresh_rank_button()

    def show_donation(self):
        if self.donation is not None and self.donation.winfo_exists():
            self.donation.lift()
            return
        try:
            with Image.open(config.ASSETS / 'donation.jpg') as source:
                image = source.convert('RGB')
            image.thumbnail((340, 340), Image.Resampling.LANCZOS)
        except OSError:
            messagebox.showwarning('打赏', '暂时无法打开赞赏图片。', parent=self.root)
            return
        self.donation = dialog = tk.Toplevel(self.root)
        dialog.title('打赏')
        dialog.transient(self.root)
        dialog.resizable(False, False)
        body = ttk.Frame(dialog, padding=14, style='Panel.TFrame')
        body.pack()
        ttk.Label(body, text='微信扫码赞赏，感谢支持！', style='Table.TLabel').pack(pady=(0, 10))
        photo = ImageTk.PhotoImage(image, master=dialog)
        label = ttk.Label(body, image=photo)
        label.image = photo
        label.pack()
        ttk.Label(body, text='赞赏是对这个项目的自愿支持，不包含额外功能或专属技术支持。',
                  style='Table.TLabel', wraplength=340, justify='center').pack(pady=(10, 0))
        ttk.Button(body, text='关闭', command=dialog.destroy, style='Table.TButton').pack(pady=(10, 0))
        dialog.bind('<Escape>', lambda event: dialog.destroy())

    def show_white_ball(self):
        if self.white_ball_dialog is not None and self.white_ball_dialog.window.winfo_exists():
            self.white_ball_dialog.window.lift()
            return
        self.white_ball_dialog = WhiteBallDialog(self.root, self.white_texture_path,
                                                self.white_texture, self.set_white_texture)

    def set_white_texture(self, texture):
        self.white_texture = texture
        if self.runner is not None:
            self.runner.overlay.request_white_texture(texture)

    def _periodic_update_check(self):
        if self.closing:
            return
        if not self.update_checking:
            self.check_updates(manual=False)
        self.root.after(30000, self._periodic_update_check)

    def _known_lan_peer_ips(self):
        ips = []
        if self.lan_session is not None and self.lan_session.peer_address:
            ips.append(self.lan_session.peer_address[0])
        return ips

    def check_updates(self, manual=False):
        if self.closing:
            return
        if manual and self.available_update is not None and (self.update_dialog is None or not self.update_dialog.alive()):
            self.open_update_dialog()
            return
        if manual and (self.update_dialog is None or not self.update_dialog.alive()):
            self.open_update_dialog()
        if self.update_checking:
            return
        self.update_checking = True
        if not self.available_update:
            self.panel.set_look('update', '检查中…', 'ghost', enabled=False)

        online_url = self.custom_update_url or config.UPDATE_URL
        peers = self._known_lan_peer_ips()

        def fetch():
            try:
                info = check_for_update(
                    config.VERSION,
                    online_url=online_url,
                    known_peers=peers,
                    scan_subnet=bool(manual),
                )
            except Exception:
                _write_log('update.log', traceback.format_exc())
                self.update_results.put((False, None, manual))
            else:
                self.update_results.put((True, info, manual))

        threading.Thread(target=fetch, name='Moyu-UpdateCheck', daemon=True).start()
        self.root.after(120, self.finish_update_check)

    def finish_update_check(self):
        if self.closing:
            return
        try:
            success, info, manual = self.update_results.get_nowait()
        except queue.Empty:
            self.root.after(120, self.finish_update_check)
            return
        self.update_checking = False
        if info:
            self.available_update = info
        self.refresh_buttons()
        if self.update_dialog is not None and self.update_dialog.alive():
            self.update_dialog.set_info(self.available_update)

    def open_update_dialog(self, *, on_dismiss=None):
        if self.update_dialog is not None and self.update_dialog.alive():
            self.update_dialog.set_info(self.available_update)
            self.update_dialog.top.lift()
            self.update_dialog.top.focus_set()
            return
        self.update_dialog = AutoUpdateDialog(
            self.root,
            config.VERSION,
            self.available_update,
            self.custom_update_url,
            {
                'install': self.start_auto_install,
                'recheck': lambda dlg: self.check_updates(manual=True),
                'save_url': self.save_update_url,
                'cancel': self.update_cancel.set,
            },
            on_dismiss=on_dismiss,
        )

    def save_update_url(self, url, dialog):
        self.custom_update_url = (url or '').strip()
        self.settings.update(update_url=self.custom_update_url)
        self.available_update = None
        self.refresh_buttons()
        self.check_updates(manual=True)

    def start_auto_install(self, info, dialog):
        if self.closing:
            return
        self.update_cancel.clear()
        dialog.set_busy(True, '正在下载更新…')
        dest = runtime_directory() / f'moyu-update-{info["version"]}.exe'

        def worker():
            try:
                def on_prog(done, total):
                    pct = (done * 100.0 / total) if total > 0 else 0.0
                    if total > 0:
                        txt = f'正在下载更新：{pct:.0f}%（{done / 1048576:.1f} / {total / 1048576:.1f} MB）'
                    else:
                        txt = f'正在下载更新：{done / 1048576:.1f} MB'
                    self.update_progress_queue.put(('progress', pct, txt))

                download_update_exe(info, dest, on_progress=on_prog, cancel_event=self.update_cancel)
                self.update_progress_queue.put(('done', dest, info))
            except Exception as exc:
                self.update_progress_queue.put(('error', str(exc), None))

        threading.Thread(target=worker, name='Moyu-UpdateDownload', daemon=True).start()
        self.root.after(80, self._poll_update_download, dialog)

    def _poll_update_download(self, dialog):
        if self.closing:
            return
        finished = False
        while True:
            try:
                kind, a, b = self.update_progress_queue.get_nowait()
            except queue.Empty:
                break
            if kind == 'progress':
                dialog.set_progress(a, b)
            elif kind == 'error':
                finished = True
                dialog.set_busy(False)
                if dialog.alive():
                    dialog.set_progress(0, f'更新失败：{a}')
                    messagebox.showerror('更新失败', f'无法完成自动更新：{a}', parent=dialog.top)
            elif kind == 'done':
                finished = True
                dest_path = a
                if not getattr(sys, 'frozen', False):
                    dialog.set_busy(False)
                    if dialog.alive():
                        dialog.set_progress(100, f'源码模式：已下载新版本到 {dest_path}')
                        messagebox.showinfo(
                            config.PRODUCT_NAME,
                            f'新版本已下载并校验完成：\n{dest_path}\n\n（当前为源码运行模式，不会覆盖 python.exe；使用打包的 摸鱼台球.exe 运行时会自动覆盖原文件并重启。）',
                            parent=dialog.top,
                        )
                    return
                dialog.on_dismiss = None
                dialog.set_progress(100, '校验通过！正在覆盖原文件并自动重启…')
                try:
                    spawn_replace_and_restart(dest_path)
                except Exception as exc:
                    dialog.set_busy(False)
                    if dialog.alive():
                        messagebox.showerror('安装失败', f'无法启动替换脚本：{exc}', parent=dialog.top)
                    return
                # Gracefully restore desktop icons and exit so the helper overwrites our EXE and restarts it!
                self.root.after(150, self.close)
                return
        if not finished:
            self.root.after(80, self._poll_update_download, dialog)

    def show_update(self, info):
        self.available_update = info
        self.refresh_buttons()
        self.open_update_dialog()

    # -- game lifecycle ----------------------------------------------------
    def start(self, attach_lan=None):
        if self.closing:
            return
        if attach_lan is not None:
            self._pending_lan_session = attach_lan
        if self.runner is not None:
            self.in_game = True
            self._apply_toolbar_mode()
            self.refresh_buttons()
            return
        diag.start_session(config.VERSION)
        try:
            desktop = ShellDesktop()
            # Recover a journal left behind by an earlier crash before starting.
            self.session = LayoutSession(desktop, self.journal)
            self.session.restore()
            self.session = LayoutSession(desktop, self.journal)
            items = self.session.begin(overlay_only=True)
            for item in items:
                item['name'] = desktop.display_name(item['id'])
            with dpi_context(-4):
                overlay = BilliardsOverlay(desktop, items, mode=self.mode, nickname=self.nickname)
                overlay.guide_enabled = self.guide_enabled
                overlay.want_felt = self.felt_enabled
                overlay.request_white_texture(self.white_texture)
            self.watchdog = self.spawn_watchdog()
            self.runner = BilliardsRunner(overlay)
            self.runner.start()
            self.in_game = True
            self.deadline = time.monotonic() + 30
            self._apply_toolbar_mode()
            self.refresh_buttons()
            self._ensure_poll()
        except Exception as exc:
            self.fail(exc)

    def _ensure_poll(self):
        if not self._hotkey_poll_active and not self.closing:
            self._hotkey_poll_active = True
            self._poll_hotkeys()
        if not self._poll_active and not self.closing:
            self._poll_active = True
            self.poll()

    def _poll_hotkeys(self):
        """High-frequency 20ms hotkey check so F12 / custom boss key reacts instantly in ALL modes."""
        if self.closing:
            self._hotkey_poll_active = False
            return
        try:
            self.hotkeys.poll_fallback()
            while True:
                try:
                    identifier = self.hotkeys.pending.get_nowait()
                except queue.Empty:
                    break
                if identifier == config.HOTKEY_ID:
                    self.close()
                    return
                if identifier == config.HIDE_HOTKEY_ID:
                    self.toggle_boss_hide()
        except Exception:
            pass
        if not self.closing:
            self.root.after(20, self._poll_hotkeys)

    def _pump_standby_lan(self):
        """Process room chat, stickers, roster updates, and match-start while in standby LAN lobby."""
        session = self.lan_session
        if session is None or self.runner is not None:
            return
        start_requested = False
        for msg in session.drain():
            kind = msg.get('type')
            if kind == 'danmaku':
                text = str(msg.get('text') or '').strip()
                if text:
                    self._record_chat_entry({
                        'kind': 'text',
                        'sender': str(msg.get('sender') or '玩家'),
                        'avatar': msg.get('avatar') or '',
                        'text': text,
                        'is_self': (msg.get('sender_id') == session.client_id),
                        'spectator': bool(msg.get('spectator', True)),
                        'seat': msg.get('seat'),
                        'ts': time.time(),
                    })
            elif kind == 'sticker':
                b64 = str(msg.get('b64') or '')
                sid = str(msg.get('sticker_id') or '')
                if b64 and sid:
                    self._record_chat_entry({
                        'kind': 'sticker',
                        'sender': str(msg.get('sender') or '玩家'),
                        'avatar': msg.get('avatar') or '',
                        'sticker_id': sid,
                        'fmt': str(msg.get('fmt') or 'png'),
                        'b64': b64,
                        'is_self': (msg.get('sender_id') == session.client_id),
                        'spectator': bool(msg.get('spectator', True)),
                        'seat': msg.get('seat'),
                        'ts': time.time(),
                    })
            elif kind == 'gift':
                gift = str(msg.get('gift') or '')
                if gift in ('flower', 'egg'):
                    self._record_chat_entry({
                        'kind': 'gift',
                        'sender': str(msg.get('sender') or '玩家'),
                        'avatar': msg.get('avatar') or '',
                        'target_seat': int(msg.get('target_seat', 0)),
                        'target_name': str(msg.get('target_name') or '玩家'),
                        'gift': gift,
                        'is_self': (msg.get('sender_id') == session.client_id),
                        'spectator': False,
                        'ts': time.time(),
                    })
            elif kind == '_start_match':
                start_requested = True
            elif kind == 'room_update':
                self.lan_guide_allowed = bool(msg.get('guide_allowed', self.lan_guide_allowed))
                if msg.get('match_started'):
                    start_requested = True
                self.refresh_buttons()
            elif kind in ('_connected', '_peer_left', 'welcome'):
                self.refresh_buttons()
            elif kind in ('_disconnected', 'bye', 'busy'):
                self.refresh_buttons()

        if start_requested and self.lan_session is session:
            self.mode = MODE_8BALL_LAN
            self.start(attach_lan=session)

    def spawn_watchdog(self):
        frozen = bool(getattr(sys, 'frozen', False))
        command = [sys.executable]
        if not frozen:
            command.append(str(config.BASE / 'app.pyw'))
        command.extend(['--watchdog', str(self.journal), self.session.snapshot['session_id'], str(os.getpid())])
        environment = {**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'}
        return subprocess.Popen(command, env=environment,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                                cwd=str(runtime_directory()))

    def poll(self):
        if self.closing:
            self._poll_active = False
            return
        try:
            self.hotkeys.poll_fallback()
            while True:
                try:
                    identifier = self.hotkeys.pending.get_nowait()
                except queue.Empty:
                    break
                if identifier == config.HOTKEY_ID:
                    self.close()
                    return
                if identifier == config.HIDE_HOTKEY_ID:
                    self.toggle_boss_hide()

            if self.runner is None:
                self._pump_standby_lan()
                self.root.after(50, self.poll)
                return

            if self.runner.error:
                raise self.runner.error
            if not self.runner.shown.is_set():
                if time.monotonic() > self.deadline:
                    raise RuntimeError('等待桌面恢复守护就绪超时。')
                ready = self.journal.with_name(self.journal.stem + '.watchdog.json')
                if ready.exists():
                    data = json.loads(ready.read_text(encoding='utf-8'))
                    if data.get('session_id') == self.session.snapshot['session_id'] and self.runner.prepared.is_set():
                        if not data.get('ready'):
                            raise RuntimeError('无法启动桌面恢复守护。')
                        self.runner.request_show(self.session.snapshot, self.journal)
            else:
                if self._pending_lan_session is not None:
                    self.runner.overlay.request_lan_session(self._pending_lan_session)
                    self._pending_lan_session = None
                if not self.rank_offered and self.mode == MODE_CLASSIC:
                    self.rank_offered = True
                    self.root.after(800, self.offer_rank)
                if not self.boss_hidden and not self.runner.overlay.input_suspended:
                    self.update_toolbar()
                overlay = self.runner.overlay
                try:
                    focused = self.root.focus_get()
                    overlay.text_input_focused = isinstance(focused, (tk.Entry, tk.Text))
                except (KeyError, tk.TclError):
                    overlay.text_input_focused = False
                self._sync_hud(self.round_snapshot)
                while True:
                    try:
                        ev = overlay.chat_events.get_nowait()
                    except queue.Empty:
                        break
                    self._record_chat_entry(ev)
                    if ev.get('kind') == 'gift':
                        self._play_gift_fx(int(ev['target_seat']), ev['gift'], ev.get('sender', ''))
                try:
                    while True:
                        url = overlay.link_requests.get_nowait()
                        webbrowser.open(url)
                except queue.Empty:
                    pass
                except Exception:
                    _write_log('links.log', traceback.format_exc())
                snapshots = self.runner.take_snapshots()
                if snapshots:
                    self.observe_snapshots(overlay, snapshots)
                    if self.handle_round_actions(overlay, snapshots[-1]):
                        return
            self.root.after(50, self.poll)
        except Exception as exc:
            self.fail(exc)

    def handle_round_actions(self, overlay, snapshot):
        while True:
            try:
                serial, action = overlay.round_actions.get_nowait()
            except queue.Empty:
                return False
            if snapshot.state != 'finished' or serial != snapshot.round_serial:
                continue
            if self.restart_after_serial is not None and serial <= self.restart_after_serial:
                continue
            if action == 'again':
                self.play_again()
                return False
            if action == 'leave_room':
                self.leave_room_to_scan()
                return False
            if action == 'change_mode':
                self.open_mode_menu(force_picker=True)
                return False
            if action == 'standby':
                self.stop_game_to_standby()
                return False
            if action == 'quit':
                self.close()
                return self.closing

    def observe_snapshots(self, overlay, snapshots):
        """Use one batch for ranking and its latest immutable state for the UI."""
        table = snapshots[-1]
        self.round_snapshot = table
        self.panel.set_spin_display(*table.spin)
        if table.mode != MODE_CLASSIC:
            self._observe_eight_ball(table)
            return
        # Enabling ranking mid-round must not replay pre-consent start events.
        ranked = snapshots if self.rank.serial is not None else [table]
        rank_failed = False
        for snapshot in ranked:
            rank_failed = False
            try:
                self.rank.observe(snapshot)
            except Exception:
                rank_failed = True
                _write_log('rank.log', traceback.format_exc())
        minutes, seconds = divmod(table.round_seconds, 60)
        self.time_value.set(f'{minutes:02d}:{seconds:02d}')
        total, pocketed = table.icon_count, table.pocketed_icons
        finished = table.state == 'finished'
        observation = (table.round_serial, finished)
        if observation != self.result_observation:
            self.result_observation = observation
            diag.log(f'round observed: serial={table.round_serial} finished={finished} '
                     f'pocketed={pocketed}/{total} toolbar_hidden={self.toolbar_hidden}')
        self.time_title.set('总用时' if finished else '本局用时')
        self.count_title.set('图标总数' if finished else '图标入袋')
        self.count_value.set(str(total) if finished else f'{pocketed}/{total}')
        self.remaining_title.set('剩余')
        self.remaining_value.set(str(total - pocketed))
        self.panel.set_turn_color(TEXT)
        self.panel.set_notice('')
        try:
            self.update_result_dialog(overlay, table, rank_failed=rank_failed)
        except Exception:
            _write_log('result.log', traceback.format_exc())

    def _observe_eight_ball(self, table):
        if self.result_dialog is not None:
            self.result_dialog.close()
            self.result_dialog = None
        if self.restart_after_serial is not None and table.round_serial > self.restart_after_serial:
            self.restart_after_serial = None
        if table.mode == MODE_8BALL_LAN:
            lan_state = (table.lan_role, table.lan_connected, table.lan_match_started,
                         table.lan_member_count, table.guide_allowed)
            if lan_state != self.last_lan_button_state:
                self.last_lan_button_state = lan_state
                self.lan_guide_allowed = table.guide_allowed
                self.refresh_buttons()
        finished = table.state == 'finished'
        group = table.p1_group if table.current_player == 0 else table.p2_group
        is_lan = table.mode == MODE_8BALL_LAN
        spectating = is_lan and table.local_player is None
        local_idx = (table.local_player if table.local_player is not None else 0) if is_lan else 0

        def who_label(player_idx):
            names = table.player_names
            if names and 0 <= player_idx < len(names) and names[player_idx]:
                return names[player_idx]
            if table.mode == MODE_8BALL_AI:
                return self.nickname if player_idx == 0 else '电脑'
            if is_lan:
                return '房主' if player_idx == 0 else '客队'
            return self.nickname if player_idx == 0 else '玩家2'

        if finished:
            self.time_title.set('胜负')
            self.time_value.set(f'{who_label(table.winner)} 获胜')
            self.panel.set_turn_color(SELF_COLOR if table.winner == local_idx else OPP_COLOR)
        elif is_lan and not table.lan_connected:
            self.time_title.set('联机状态')
            self.time_value.set('连接已断开')
            self.panel.set_turn_color(OPP_COLOR)
        elif is_lan and not table.lan_match_started:
            self.time_title.set('房间选座')
            role_txt = f'{table.local_player + 1}号位' if table.local_player is not None else '观战席'
            self.time_value.set(f'{role_txt} · {table.lan_member_count}人在线')
            self.panel.set_turn_color(SELF_COLOR if table.local_player is not None else OPP_COLOR)
        else:
            self.time_title.set('观战回合' if spectating else '当前回合')
            if group == 'solid' and table.solids_left == 0:
                tag = '攻打黑8'
            elif group == 'stripe' and table.stripes_left == 0:
                tag = '攻打黑8'
            else:
                tag = group_label(group)
            self.time_value.set(f'{who_label(table.current_player)} · {tag}')
            self.panel.set_turn_color(SELF_COLOR if table.current_player == local_idx else OPP_COLOR)
        p1_tag = f' ({who_label(0)})'
        p2_tag = f' ({who_label(1)})'
        solid_owner = p1_tag if table.p1_group == 'solid' else (p2_tag if table.p2_group == 'solid' else '')
        stripe_owner = p1_tag if table.p1_group == 'stripe' else (p2_tag if table.p2_group == 'stripe' else '')
        self.count_title.set(f'全色 1-7{solid_owner}')
        self.count_value.set('已清' if table.solids_left == 0 else f'剩 {table.solids_left}')
        self.remaining_title.set(f'花色 9-15{stripe_owner}')
        self.remaining_value.set('已清' if table.stripes_left == 0 else f'剩 {table.stripes_left}')
        if finished:
            notice = table.win_reason
        elif is_lan and not table.lan_connected:
            notice = table.notice
        elif is_lan and not table.lan_match_started:
            notice = table.notice
        elif table.state == 'ball_in_hand':
            my_turn = (not table.ai_turn) if not is_lan else (table.local_player is not None and table.current_player == table.local_player)
            notice = f'{table.notice} — {"点击台面任意空位放置白球" if my_turn else "等待对方摆球…"}'
        elif table.ai_turn and table.state == 'ready':
            notice = f'{table.notice}（电脑瞄准击球中…）'
        elif is_lan and spectating:
            notice = f'观战中（底部可直接发弹幕）· {table.notice}'
        elif is_lan and table.current_player != local_idx and table.state == 'ready':
            notice = f'{table.notice}（等待对手出杆…）'
        else:
            notice = table.notice
        self.panel.set_notice(notice, foul=table.foul and not finished)
        self._sync_hud(table)

    def _sync_hud(self, table=None):
        if self.closing or self.game_hud is None:
            return
        overlay = self.runner.overlay if (self.runner is not None and self.runner.shown.is_set()) else None
        show = bool(
            overlay is not None
            and self.felt_enabled
            and not self.boss_hidden
            and not overlay.hidden
            and self.mode != MODE_CLASSIC
        )
        self.game_hud.set_visible(show)
        if not show:
            return

        def group_tag(g, solids_left, stripes_left, is_turn, finished):
            if finished:
                return '本局结束'
            if g == 'solid':
                txt = '攻打黑8' if solids_left == 0 else '全色 1-7'
            elif g == 'stripe':
                txt = '攻打黑8' if stripes_left == 0 else '花色 9-15'
            else:
                txt = '未分球'
            return f'回合中 · {txt}' if is_turn else txt

        cur_p = table.current_player if table is not None else 0
        p1_g = table.p1_group if table is not None else None
        p2_g = table.p2_group if table is not None else None
        solids = table.solids_left if table is not None else 7
        stripes = table.stripes_left if table is not None else 7
        finished = bool(table is not None and table.state == 'finished')

        if self.mode == MODE_8BALL_LAN and self.lan_session is not None:
            roster = self.lan_session.room_snapshot()
            members = roster.get('members') or []
            members_map = {m['id']: m for m in members}
            seats = roster.get('seats') or [None, None]
            my_id = roster.get('my_id', '')
            started = bool(roster.get('match_started', False))
            seated_ids = {cid for cid in seats if cid}
            spectators = [m for m in members if m['id'] not in seated_ids]

            def seat_info(idx):
                cid = seats[idx]
                if cid and cid in members_map:
                    m = members_map[cid]
                    return m['name'], sanitize_avatar(m.get('avatar'))
                return '空位', EMPTY_AVATAR

            if my_id and my_id == seats[0]:
                local_seat = 0
            elif my_id and my_id == seats[1]:
                local_seat = 1
            else:
                local_seat = None

            if local_seat is not None:
                opp_seat = 1 - local_seat
                opp_name, opp_av = seat_info(opp_seat)
                self_g = p1_g if local_seat == 0 else p2_g
                opp_g = p1_g if opp_seat == 0 else p2_g
                self_turn = started and not finished and cur_p == local_seat
                opp_turn = started and not finished and cur_p == opp_seat
                self_tag = group_tag(self_g, solids, stripes, self_turn, finished) if started else f'{local_seat + 1}号位 · 点此改资料'
                opp_tag = group_tag(opp_g, solids, stripes, opp_turn, finished) if started else f'{opp_seat + 1}号位'
                self.game_hud.update_state(
                    left_name=opp_name, left_avatar=opp_av, left_tag=opp_tag, left_active=opp_turn,
                    self_name=self.nickname, self_avatar=self.avatar, self_tag=self_tag, self_active=self_turn,
                    spectating=False, spectators=spectators, my_id=my_id, is_lan=True,
                    left_seat=opp_seat, bottom_seat=local_seat,
                    flowers=self.flower_count, eggs=self.egg_count,
                )
            else:
                p0_name, p0_av = seat_info(0)
                p1_name, p1_av = seat_info(1)
                p0_turn = started and not finished and cur_p == 0
                p1_turn = started and not finished and cur_p == 1
                p0_tag = group_tag(p1_g, solids, stripes, p0_turn, finished) if started else '1号位'
                p1_tag = group_tag(p2_g, solids, stripes, p1_turn, finished) if started else '2号位'
                self.game_hud.update_state(
                    left_name=p0_name, left_avatar=p0_av, left_tag=p0_tag, left_active=p0_turn,
                    self_name=self.nickname, self_avatar=self.avatar, self_tag='观战中 · 点此改资料', self_active=False,
                    spectating=True, p2_name=p1_name, p2_avatar=p1_av, p2_tag=p1_tag, p2_active=p1_turn,
                    spectators=spectators, my_id=my_id, is_lan=True,
                    left_seat=0, bottom_seat=1,
                    flowers=self.flower_count, eggs=self.egg_count,
                )
        else:
            is_ai = (self.mode == MODE_8BALL_AI)
            opp_name = '电脑 AI' if is_ai else '玩家2'
            opp_av = AI_AVATAR if is_ai else 'preset:fox'
            self_turn = not finished and cur_p == 0
            opp_turn = not finished and cur_p == 1
            self_tag = group_tag(p1_g, solids, stripes, self_turn, finished)
            opp_tag = group_tag(p2_g, solids, stripes, opp_turn, finished)
            self.game_hud.update_state(
                left_name=opp_name, left_avatar=opp_av, left_tag=opp_tag, left_active=opp_turn,
                self_name=self.nickname, self_avatar=self.avatar, self_tag=self_tag, self_active=self_turn,
                spectating=False, spectators=[], my_id='', is_lan=False,
                left_seat=1, bottom_seat=0,
                flowers=self.flower_count, eggs=self.egg_count,
            )

        overlay.set_bubble_anchors(self.game_hud.bubble_anchors())

    def restart(self):
        if self.result_dialog is not None:
            self.result_dialog.close()
            self.result_dialog = None
        if self.runner and self.runner.shown.is_set():
            if self.round_snapshot is not None:
                self.restart_after_serial = self.round_snapshot.round_serial
            self.runner.overlay.request_restart()

    def toggle_guide(self):
        if self.mode == MODE_8BALL_LAN and not self.lan_guide_allowed:
            return
        self.guide_enabled = not self.guide_enabled
        self.refresh_buttons()
        if self.runner:
            self.runner.overlay.guide_enabled = self.guide_enabled

    def toggle_felt(self):
        """Show or hide the table frame and wallpaper panel, keeping the wastebaskets."""
        self.felt_enabled = not self.felt_enabled
        self.stealth_announced = False
        self.settings.update(felt=self.felt_enabled)
        self.refresh_buttons()
        if self.runner:
            self.runner.overlay.want_felt = self.felt_enabled
        self._sync_hud(self.round_snapshot)

    def reveal_toolbar(self, event=None):
        button = win32con.VK_RBUTTON if win32api.GetSystemMetrics(23) else win32con.VK_LBUTTON
        if not win32api.GetAsyncKeyState(button) & 0x8000:
            self.show_toolbar()

    def show_toolbar_eye(self):
        if self.toolbar_eye is None:
            eye = self.toolbar_eye = tk.Toplevel(self.root)
            eye.withdraw()
            eye.overrideredirect(True)
            eye.attributes('-topmost', True)
            eye.attributes('-transparentcolor', '#010203')
            eye.attributes('-alpha', .75)
            canvas = tk.Canvas(eye, width=36, height=28, bg='#010203',
                               highlightthickness=0, bd=0)
            canvas.pack()
            # Outlined eye with a pupil, readable on both light and dark wallpapers.
            shape = (5, 14, 11, 7, 18, 5, 25, 7, 31, 14, 25, 21, 18, 23, 11, 21)
            canvas.create_polygon(*shape, smooth=True, fill='#263d45', outline='#e1e9eb', width=2)
            canvas.create_oval(14, 10, 22, 18, fill='#e1e9eb', outline='')
            canvas.bind('<Enter>', self.reveal_toolbar)
        left, top, _, bottom = self.toolbar_region
        self.toolbar_eye.geometry(f'36x28+{left}+{top + max(0, (bottom - top - 28) // 2)}')
        self.toolbar_eye.deiconify()

    def show_toolbar(self):
        if self.toolbar_eye is not None:
            self.toolbar_eye.withdraw()
        if self.toolbar_hidden:
            self.root.deiconify()
            self.toolbar_hidden = False
        self.toolbar_hover_since = self.toolbar_leave_since = None

    def update_toolbar(self):
        """Manage top-edge auto-hide (when configured) or stealth-mode eye hiding."""
        if self.felt_enabled:
            self.show_toolbar()
            if getattr(self, 'in_game', False) and getattr(self, 'toolbar_mode', 'fixed') == 'autohide':
                self._update_autohide_toolbar()
            return
        if not self.stealth_announced:
            self.stealth_announced = True
            self.show_toolbar()
            messagebox.showinfo('隐藏台面模式',
                                '按住 Shift：显示球杆和辅助线\n'
                                '鼠标移到小眼睛上：恢复工具条\n'
                                'Ctrl+Alt+X：退出游戏',  parent=self.root)
            self.toolbar_leave_since = time.monotonic()
        # Keep dialogs and toolbar button interactions accessible.
        hud = getattr(self, 'game_hud', None)
        hud_wins = set(hud.managed_windows) if hud is not None else set()
        if self.root.grab_current() is not None or any(
                isinstance(child, tk.Toplevel) and child is not self.toolbar_eye
                and child not in hud_wins and child.winfo_viewable()
                for child in self.root.winfo_children()):
            self.show_toolbar()
            return
        now = time.monotonic()
        if not self.toolbar_hidden:
            x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
            self.toolbar_region = (x, y, x + self.root.winfo_width(), y + self.root.winfo_height())
        if self.toolbar_region is None:
            return
        x, y = self.root.winfo_pointerxy()
        left, top, right, bottom = self.toolbar_region
        inside = left <= x < right and top <= y < bottom
        button = win32con.VK_RBUTTON if win32api.GetSystemMetrics(23) else win32con.VK_LBUTTON
        if win32api.GetAsyncKeyState(button) & 0x8000:
            self.toolbar_hover_since = self.toolbar_leave_since = None
            return
        if inside:
            self.toolbar_leave_since = None
            if self.toolbar_hidden:
                if self.toolbar_hover_since is None:
                    self.toolbar_hover_since = now
                elif now - self.toolbar_hover_since >= .3:
                    self.show_toolbar()
        else:
            self.toolbar_hover_since = None
            if not self.toolbar_hidden:
                if self.toolbar_leave_since is None:
                    self.toolbar_leave_since = now
                elif now - self.toolbar_leave_since >= 1:
                    self.remember_position()
                    self.root.withdraw()
                    self.toolbar_hidden = True
                    self.show_toolbar_eye()

    def _update_autohide_toolbar(self):
        """Smoothly tuck the toolbar into the top edge of the screen until the pointer nears the top."""
        monitor = win32api.MonitorFromPoint((0, 0), win32con.MONITOR_DEFAULTTOPRIMARY)
        left, top, right, _ = win32api.GetMonitorInfo(monitor)['Work']
        self.root.update_idletasks()
        w = max(1, self.root.winfo_width() or self.root.winfo_reqwidth())
        h = max(1, self.root.winfo_height() or self.root.winfo_reqheight())
        tx = left + max(0, (right - left - w) // 2)
        shown_y = float(top)
        hidden_y = float(top - h + 4)

        hud = getattr(self, 'game_hud', None)
        hud_wins = set(hud.managed_windows) if hud is not None else set()
        modal_open = self.root.grab_current() is not None or any(
            isinstance(child, tk.Toplevel) and child is not self.toolbar_eye
            and child not in hud_wins and child.winfo_viewable()
            for child in self.root.winfo_children()
        )

        px, py = self.root.winfo_pointerxy()
        near_top_edge = (left <= px <= right and py <= top + 10)
        over_bar = (tx - 10 <= px <= tx + w + 10 and top <= py <= top + h + 10 and not self._autohide_tucked)
        button = win32con.VK_RBUTTON if win32api.GetSystemMetrics(23) else win32con.VK_LBUTTON
        dragging_shot = bool(win32api.GetAsyncKeyState(button) & 0x8000)

        now = time.monotonic()
        if modal_open or near_top_edge or over_bar:
            self._autohide_leave_since = None
            want_shown = True
        elif dragging_shot and self._autohide_tucked:
            want_shown = False
        else:
            if self._autohide_leave_since is None:
                self._autohide_leave_since = now
            want_shown = (now - self._autohide_leave_since) < 0.35

        target_y = shown_y if want_shown else hidden_y
        if self._autohide_y is None:
            self._autohide_y = float(self.root.winfo_y())

        diff = target_y - self._autohide_y
        if abs(diff) <= 1.5:
            self._autohide_y = target_y
        else:
            self._autohide_y += diff * 0.42
        self._autohide_tucked = (not want_shown and abs(self._autohide_y - hidden_y) <= 4.0)
        cur_x, cur_y = self.root.winfo_x(), self.root.winfo_y()
        new_y = round(self._autohide_y)
        if cur_x != tx or cur_y != new_y:
            self.root.geometry(f'+{tx}+{new_y}')

    # -- round result ------------------------------------------------------
    def update_result_dialog(self, overlay, table, *, rank_failed=False):
        """Acknowledge a round only after its result window renders successfully."""
        serial = table.round_serial
        finished = table.state == 'finished'
        restarting = self.restart_after_serial is not None and serial <= self.restart_after_serial
        if self.restart_after_serial is not None and serial > self.restart_after_serial:
            self.restart_after_serial = None
        dialog = self.result_dialog
        if dialog is not None:
            if not dialog.alive():
                self.result_dialog = None  # User dismissal stays acknowledged for this round.
            elif restarting or not finished or serial != self.result_serial:
                diag.log(f'result closing for round change: serial={serial} result_serial={self.result_serial}')
                dialog.close()
                self.result_dialog = None
        if restarting or not finished:
            return
        if self.result_attempt_serial != serial:
            self.result_attempt_serial = serial
            self.result_attempts = 0
            self.result_retry_at = 0.
        creating = self.result_serial != serial
        if not creating and self.result_dialog is None:
            return  # An explicitly closed window must not reopen on the next poll.
        now = time.monotonic()
        if self.result_attempts >= 2 or now < self.result_retry_at:
            return
        try:
            rank_view = ({'phase': 'error', 'message': '排名暂时无法查询，本局成绩已显示。'}
                         if rank_failed else self.rank.view(table))
        except Exception:
            _write_log('rank.log', traceback.format_exc())
            rank_view = {'phase': 'error', 'message': '排名暂时无法查询，本局成绩已显示。'}
        view = {
            'time': format_duration(table.play_ms),
            'average': f'{average_seconds(table.play_ms, table.icon_count):.2f}',
            'balls': str(table.icon_count), 'shots': str(table.shots),
            'note': overlay.ball_info, 'rank': rank_view,
        }
        dialog = self.result_dialog
        try:
            if creating:
                diag.log(f'result opening: serial={serial} root_state={self.root.state()}')
                dialog = ResultDialog(self.root, {'again': self.play_again,
                                                 'enable_rank': self.enable_rank_from_dialog,
                                                 'leaderboard': self.show_leaderboard,
                                                 'open_credit': self.open_credit},
                                      config.CREDIT, config.SITE_TEXT)
            dialog.update(view)
        except Exception:
            self.result_attempts += 1
            self.result_retry_at = now + 1.
            if creating and dialog is not None:
                dialog.close()
            raise
        else:
            if creating:
                self.result_dialog = dialog
                self.result_serial = serial
                diag.log(f'result created and rendered: serial={serial}')
            self.result_attempts = 0

    @staticmethod
    def open_credit():
        if config.CREDIT_URL:
            webbrowser.open(config.CREDIT_URL)

    def play_again(self):
        if self.result_dialog is not None:
            self.result_dialog.close()
            self.result_dialog = None
        self.restart()

    def show_leaderboard(self):
        if self.leaderboard_dialog is not None and self.leaderboard_dialog.alive():
            self.leaderboard_dialog.top.lift()
            self.leaderboard_dialog.top.focus_set()
            return
        self.leaderboard_dialog = LeaderboardDialog(self.root, self.rank.fetch_rankings)

    def enable_rank_from_dialog(self):
        if self.rank.available and not self.rank.enabled:
            self.toggle_rank()

    def fail(self, error):
        self.show_toolbar()
        try:
            self.restore()
        except Exception as exc:
            messagebox.showerror(config.PRODUCT_NAME, f'{describe_error(error)}\n\n{exc}', parent=self.root)
            return
        _write_log('error.log', traceback.format_exc())
        messagebox.showerror(config.PRODUCT_NAME, describe_error(error), parent=self.root)
        self.close()

    def restore(self):
        if self.runner:
            self.runner.stop()
            self.runner = None
        if self.session:
            self.session.restore()
            self.session = None

    def close(self):
        if self.closing:
            return
        self.update_cancel.set()
        if self.update_dialog is not None:
            self.update_dialog.on_dismiss = None
            self.update_dialog.close()
            self.update_dialog = None
        if self.lan_update_server is not None:
            self.lan_update_server.close()
            self.lan_update_server = None
        if self.lan_dialog is not None:
            self.lan_dialog.close()
            self.lan_dialog = None
        if self.sticker_dialog is not None:
            self.sticker_dialog.close()
            self.sticker_dialog = None
        if self.chat_dialog is not None:
            self.chat_dialog.close()
            self.chat_dialog = None
        if self.moyu_dialog is not None:
            self.moyu_dialog.close()
            self.moyu_dialog = None
        if self.gift_fx is not None:
            self.gift_fx.close()
            self.gift_fx = None
        if self.lan_session is not None:
            self.lan_session.close()
            self.lan_session = None
        if self.game_hud is not None:
            self.game_hud.close()
            self.game_hud = None
        try:
            self.restore()
        except Exception as exc:
            messagebox.showwarning(config.PRODUCT_NAME, f'桌面恢复未完成：{exc}\n\n请重试退出。',
                                   parent=self.root)
            return
        self.closing = True
        self.rank.close()
        self.remember_position()
        self.hotkeys.close()
        ctypes.windll.kernel32.CloseHandle(self.instance_handle)
        self.root.destroy()


def main():
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    app = None
    desktop_guard = None
    try:
        handle = acquire_instance(config.VERSION)
        desktop_guard = claim_instance_mutex(config.DESKTOP_GUARD)
        if desktop_guard is None:
            ctypes.windll.kernel32.CloseHandle(handle)
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo(config.PRODUCT_NAME,
                                '检测到「桌面蹦迪」正在运行。\n请先退出它，再打开摸鱼台球。',
                                parent=root)
            root.destroy()
            return
        root = tk.Tk()
        def callback_error(kind, error, trace):
            text = ''.join(traceback.format_exception(kind, error, trace))
            _write_log('callback.log', text)
            diag.log('Tk callback failed:', text)
        root.report_callback_exception = callback_error
        app = DesktopBilliardsApp(root, handle)
        root.mainloop()
    except SystemExit:
        raise
    except Exception as error:
        _write_log('error.log', traceback.format_exc())
        if app is not None:
            try:
                app.close()
            except Exception:
                pass
        else:
            try:
                messagebox.showerror(config.PRODUCT_NAME, f'启动失败：{describe_error(error)}')
            except Exception:
                pass
        raise
    finally:
        if desktop_guard:
            ctypes.windll.kernel32.CloseHandle(desktop_guard)
