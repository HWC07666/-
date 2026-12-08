"""Tests for player avatars, LAN profile sync, seated speech bubbles vs spectator danmaku, and Black-8 HUD."""
from __future__ import annotations

import time
import tkinter as tk
import unittest

from PIL import Image

from dib.art import OPPONENT_YELLOW, SELF_GREEN, speech_bubble_art
from dib.hud import Black8GameHud
from dib.lan import LanSession
from dib.panel import MainPanel
from dib.profile import (
    AI_AVATAR,
    DEFAULT_AVATAR,
    EMPTY_AVATAR,
    PRESET_AVATARS,
    encode_avatar_image,
    random_positive_nickname,
    render_avatar,
    sanitize_avatar,
)


def _wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class ProfileAndHudTests(unittest.TestCase):
    def test_preset_and_custom_avatar_roundtrip(self):
        for key, _, _, _ in PRESET_AVATARS:
            tok = sanitize_avatar(f'preset:{key}')
            self.assertEqual(tok, f'preset:{key}')
            img = render_avatar(tok, 48, border_color='#4ade80', border_width=2)
            self.assertEqual(img.size, (48, 48))
            self.assertEqual(img.mode, 'RGBA')
        for special in (AI_AVATAR, EMPTY_AVATAR):
            img = render_avatar(special, 40)
            self.assertEqual(img.size, (40, 40))

        # Custom uploaded image -> compact b64 token -> circular render
        src = Image.new('RGB', (200, 120), (80, 170, 140))
        token = encode_avatar_image(src)
        self.assertTrue(token.startswith('b64:'))
        self.assertEqual(sanitize_avatar(token), token)
        rendered = render_avatar(token, 44, border_color='#facc15', bg_hex='#0e1a18')
        self.assertEqual(rendered.size, (44, 44))
        self.assertEqual(rendered.mode, 'RGB')
        self.assertEqual(sanitize_avatar('invalid:xyz'), DEFAULT_AVATAR)

        # Random positive nickname generator must never leak OS USERNAME
        import os
        os_user = os.environ.get('USERNAME', '')
        names = {random_positive_nickname() for _ in range(15)}
        self.assertGreaterEqual(len(names), 3)
        for nm in names:
            self.assertGreaterEqual(len(nm), 4)
            if os_user:
                self.assertNotEqual(nm, os_user)

    def test_speech_bubble_art_directions_and_animation(self):
        up_img, ux, uy = speech_bubble_art('小明', '漂亮的一杆！', SELF_GREEN, direction='up', scale_progress=1.0)
        self.assertGreater(up_img.width, 60)
        self.assertGreater(up_img.height, 40)
        self.assertGreater(uy, up_img.height // 2)

        right_img, rx, ry = speech_bubble_art(
            '对手', '这球我直接打中袋，看好了兄弟！', OPPONENT_YELLOW,
            direction='right', scale_progress=0.5, alpha_mul=0.6,
        )
        self.assertGreater(right_img.width, 30)
        self.assertLess(rx, right_img.width // 2)
        self.assertAlmostEqual(ry, right_img.height / 2, delta=2)

    def test_lan_avatar_sync_live_profile_edit_and_chat_seat_metadata(self):
        host = LanSession('host', room='摸鱼测试房', nickname='房主A', avatar='preset:cat', port=0, discovery_port=0)
        guest = LanSession('guest', nickname='玩家B', avatar='preset:fox')
        spec = LanSession('guest', nickname='观众C', avatar='preset:frog')
        try:
            host.start_host()
            guest.connect_guest('127.0.0.1', host.port)
            self.assertTrue(_wait_until(lambda: len(guest.room_snapshot()['members']) == 2))
            spec.connect_guest('127.0.0.1', host.port)
            self.assertTrue(_wait_until(lambda: len(spec.room_snapshot()['members']) == 3))

            snap = spec.room_snapshot()
            avatars_by_name = {m['name']: m['avatar'] for m in snap['members']}
            self.assertEqual(avatars_by_name.get('房主A'), 'preset:cat')
            self.assertEqual(avatars_by_name.get('玩家B'), 'preset:fox')
            self.assertEqual(avatars_by_name.get('观众C'), 'preset:frog')

            # Guest edits own nickname & avatar live -> propagates to host & spectator
            guest.set_profile(name='神杆B', avatar='preset:crown')
            self.assertTrue(_wait_until(
                lambda: any(m['name'] == '神杆B' and m['avatar'] == 'preset:crown'
                            for m in spec.room_snapshot()['members'])
            ))

            # Clear queued room updates before checking chat messages
            host.drain()
            guest.drain()
            spec.drain()

            # Seated player (host = seat 0) sends chat -> seat == 0, spectator == False
            self.assertTrue(host.send_danmaku('开球啦'))
            msgs = []
            self.assertTrue(_wait_until(lambda: (msgs.extend(guest.drain()), any(m.get('type') == 'danmaku' for m in msgs))[1]))
            chat = next(m for m in msgs if m.get('type') == 'danmaku')
            self.assertEqual(chat['seat'], 0)
            self.assertFalse(chat['spectator'])
            self.assertEqual(chat['text'], '开球啦')

            # Spectator sends danmaku -> seat is None, spectator == True
            guest.drain()
            self.assertTrue(spec.send_danmaku('666加油'))
            smsgs = []
            self.assertTrue(_wait_until(lambda: (smsgs.extend(guest.drain()), any(m.get('type') == 'danmaku' for m in smsgs))[1]))
            danmaku = next(m for m in smsgs if m.get('type') == 'danmaku')
            self.assertIsNone(danmaku['seat'])
            self.assertTrue(danmaku['spectator'])
            self.assertEqual(danmaku['sender'], '观众C')
        finally:
            spec.close()
            guest.close()
            host.close()

    def test_toolbar_has_no_lan_button_and_hud_updates(self):
        root = tk.Tk()
        root.withdraw()
        try:
            cbs = {k: (lambda *a: None) for k in (
                'cycle_mode', 'set_spin', 'restart', 'toggle_guide', 'toggle_rank',
                'check_updates', 'quit', 'toggle_felt', 'leaderboard', 'white_ball',
            )}
            panel = MainPanel(root, '0.6.0', cbs, '作者: HWC')
            self.assertNotIn('lan', panel.pills)
            self.assertIn('mode', panel.pills)
            self.assertIn('update', panel.pills)

            edited = []
            sent = []
            hud = Black8GameHud(root, on_edit_profile=lambda: edited.append(1), on_send_chat=lambda t: (sent.append(t), True)[1])
            hud.update_state(
                left_name='电脑 AI', left_avatar=AI_AVATAR, left_tag='花色 9-15', left_active=False,
                self_name='HWC', self_avatar='preset:billiard8', self_tag='回合中 · 全色 1-7', self_active=True,
                spectating=False,
                spectators=[{'id': 's1', 'name': '吃瓜群众', 'avatar': 'preset:frog'}],
                my_id='host', is_lan=True,
            )
            anchors = hud.bubble_anchors()
            self.assertIn('left', anchors)
            self.assertIn('bottom', anchors)
            hud._rebuild_spec_popup()
            hud.close()
            del panel, hud
        finally:
            root.destroy()
            import gc
            gc.collect()


if __name__ == '__main__':
    unittest.main()
