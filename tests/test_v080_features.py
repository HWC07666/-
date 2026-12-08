"""Tests for v0.8.0 features: standby toolbar Start Game button, room lobby embedded chat + sticker collect,
and unified Settings dialog (toolbar fixed vs top auto-hide + boss key).
"""
from __future__ import annotations

import gc
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path

from PIL import Image

from dib.chat_ui import ChatLogView, ask_app_settings
from dib.panel import LanDialog, MainPanel
from dib.stickers import StickerStore, encode_sticker_image


class V080FeaturesTests(unittest.TestCase):
    def test_main_panel_has_start_game_and_settings_and_drag_toggle(self):
        root = tk.Tk()
        root.withdraw()
        try:
            cbs = {k: (lambda *a: None) for k in (
                'cycle_mode', 'open_moyu', 'open_settings', 'set_spin', 'restart',
                'toggle_guide', 'toggle_rank', 'check_updates', 'quit', 'toggle_felt',
                'leaderboard', 'white_ball',
            )}
            panel = MainPanel(root, '0.8.0', cbs, '作者: 摸鱼大王')
            self.assertIn('mode', panel.pills)
            self.assertIn('moyu', panel.pills)
            self.assertIn('settings', panel.pills)
            self.assertNotIn('lan', panel.pills)
            self.assertTrue(panel.drag_enabled)
            panel.set_drag_enabled(False)
            self.assertFalse(panel.drag_enabled)
            panel.set_drag_enabled(True)
            self.assertTrue(panel.drag_enabled)
            del panel
        finally:
            root.destroy()
            gc.collect()

    def test_lan_lobby_embedded_chat_and_sticker_collect(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = tk.Tk()
            root.withdraw()
            try:
                store = StickerStore(Path(tmp) / 'stickers')
                sid, fmt, b64 = encode_sticker_image(Image.new('RGBA', (64, 64), (120, 210, 160, 255)))
                self.assertFalse(store.has_sticker(sid))

                history = [
                    {'kind': 'text', 'sender': '好友A', 'avatar': 'preset:cat', 'text': '准备开球啦', 'is_self': False, 'ts': time.time()},
                    {'kind': 'sticker', 'sender': '好友A', 'avatar': 'preset:cat', 'sticker_id': sid, 'fmt': fmt, 'b64': b64, 'is_self': False, 'ts': time.time()},
                ]
                status = {
                    'role': 'host',
                    'connected': True,
                    'address': '192.168.1.10:24888',
                    'guide_allowed': True,
                    'roster': {
                        'room': '摸鱼房',
                        'guide_allowed': True,
                        'match_started': False,
                        'seats': ['host', 'g1'],
                        'my_id': 'host',
                        'members': [
                            {'id': 'host', 'name': '摸鱼大王', 'avatar': 'preset:billiard8'},
                            {'id': 'g1', 'name': '好友A', 'avatar': 'preset:cat'},
                        ],
                    },
                }
                cbs = {k: (lambda *a: None) for k in (
                    'host', 'join', 'leave', 'sit', 'stand', 'start_match', 'return_lobby',
                    'send_danmaku', 'edit_profile', 'open_stickers', 'open_history', 'on_collect_sticker',
                )}
                dlg = LanDialog(root, cbs, lambda: status, sticker_store=store, get_chat_history=lambda: history)
                root.update()
                self.assertIsNotNone(dlg.lobby_chat_view)
                self.assertEqual(dlg.lobby_chat_view._rendered_count, 2)
                dlg.close()

                # Direct ChatLogView collect verification
                log_view = ChatLogView(root, store)
                log_view.sync(history)
                self.assertEqual(log_view._rendered_count, 2)
                _, added = store.add_encoded(sid, fmt, b64)
                self.assertTrue(added)
                self.assertTrue(store.has_sticker(sid))
                del dlg, log_view
            finally:
                root.destroy()
                gc.collect()

    def test_settings_dialog_smoke(self):
        root = tk.Tk()
        root.withdraw()
        try:
            root.after(90, lambda: [w.event_generate('<Escape>') for w in root.winfo_children() if isinstance(w, tk.Toplevel)])
            res = ask_app_settings(root, 'autohide', 0x7B, 0)
            self.assertIsNone(res)
        finally:
            root.destroy()
            gc.collect()


if __name__ == '__main__':
    unittest.main()
