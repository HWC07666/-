"""Tests for Moyu Stardew fishing game, stickers (static + GIF), chat history collect, gifts, and F12 boss key."""
from __future__ import annotations

import io
import random
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path

from PIL import Image

from dib import config
from dib.art import SELF_GREEN, gift_effect_art, sticker_bubble_art, sticker_danmaku_sprite
from dib.chat_ui import ChatHistoryDialog, StickerPickerDialog
from dib.effects import TopmostGiftEffects
from dib.hotkeys import MOD_CONTROL, MOD_SHIFT, format_hotkey, normalize_boss_key
from dib.lan import LanSession
from dib.moyu_game import DIFFICULTY_TIERS, MoyuDialog, MoyuFishingEngine
from dib.pixel_art import (
    fisherman_sprite,
    golden_cat_sprite,
    pixel_egg_sprite,
    pixel_fish_sprite,
    pixel_flower_sprite,
    pixel_pond_scene,
)
from dib.stickers import StickerStore, decode_sticker_frames, encode_sticker_image


def _wait_until(predicate, timeout=2.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def _make_animated_gif_image() -> Image.Image:
    frames = [
        Image.new('RGBA', (64, 64), (240, 80, 90, 255)),
        Image.new('RGBA', (64, 64), (80, 210, 140, 255)),
        Image.new('RGBA', (64, 64), (80, 150, 240, 255)),
    ]
    buf = io.BytesIO()
    frames[0].save(buf, format='GIF', save_all=True, append_images=frames[1:], duration=90, loop=0)
    buf.seek(0)
    return Image.open(buf)


class MoyuStickersAndFxTests(unittest.TestCase):
    def test_author_and_boss_hotkey_defaults(self):
        self.assertEqual(config.AUTHOR, '摸鱼大王')
        self.assertEqual(config.HIDE_HOTKEY_VK, 0x7B)  # F12
        self.assertEqual(format_hotkey(0x7B, 0), 'F12')
        self.assertEqual(format_hotkey(ord('H'), MOD_CONTROL | MOD_SHIFT), 'Ctrl+Shift+H')
        norm = normalize_boss_key(None)
        self.assertEqual(norm['label'], 'F12')
        custom = normalize_boss_key({'vk': 0x78, 'mods': 0})
        self.assertEqual(custom['label'], 'F9')

    def test_static_and_animated_gif_sticker_store_and_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StickerStore(Path(tmp) / 'stickers')
            self.assertGreaterEqual(len(store.all_stickers()), 6)  # Built-ins

            # Static PNG sticker
            static_img = Image.new('RGBA', (160, 140), (50, 190, 150, 220))
            sid, fmt, b64 = encode_sticker_image(static_img)
            item1, added1 = store.add_encoded(sid, fmt, b64, label='测试静图')
            self.assertTrue(added1)
            self.assertTrue(store.has_sticker(item1.sticker_id))
            # Duplicate collect returns False
            _, added_dup = store.add_encoded(sid, fmt, b64)
            self.assertFalse(added_dup)

            # Animated sticker preserves multiple frames (Animated WebP / GIF)!
            gif_img = _make_animated_gif_image()
            gsid, gfmt, gb64 = encode_sticker_image(gif_img)
            self.assertIn(gfmt, ('webp', 'gif'))
            frames, durs = decode_sticker_frames(gb64, max_size=80)
            self.assertGreaterEqual(len(frames), 2)
            self.assertEqual(len(frames), len(durs))

            gitem, gadded = store.add_encoded(gsid, gfmt, gb64, label='动图测试')
            self.assertTrue(gadded)

            # Reload from disk
            reloaded = StickerStore(Path(tmp) / 'stickers')
            self.assertTrue(reloaded.has_sticker(item1.sticker_id))
            self.assertTrue(reloaded.has_sticker(gitem.sticker_id))
            self.assertTrue(reloaded.remove(item1.sticker_id))
            self.assertFalse(reloaded.has_sticker(item1.sticker_id))

    def test_pixel_art_and_sanguosha_gift_and_sticker_art(self):
        for pose in ('away', 'warning', 'peeking'):
            sp = fisherman_sprite(pose, scale=3)
            self.assertEqual(sp.mode, 'RGBA')
            self.assertGreater(sp.width, 30)
        for pose in ('fishing', 'pretend', 'caught'):
            cp = golden_cat_sprite(pose, scale=3)
            self.assertEqual(cp.mode, 'RGBA')
        self.assertGreater(pixel_fish_sprite().width, 16)
        self.assertGreater(pixel_flower_sprite().width, 16)
        self.assertGreater(pixel_egg_sprite().width, 16)
        self.assertEqual(pixel_pond_scene(320, 160).size, (320, 160))

        # Sanguosha flower bloom & egg smash across animation phases
        for kind in ('flower', 'egg'):
            for p in (0.1, 0.35, 0.65, 0.92):
                fr = gift_effect_art(kind, p, sender_name='摸鱼大王')
                self.assertEqual(fr.mode, 'RGBA')
                self.assertEqual(fr.size, (196, 196))

        st = Image.new('RGBA', (80, 80), (90, 220, 170, 255))
        bub, tx, ty = sticker_bubble_art('小明', st, SELF_GREEN, direction='up', scale_progress=0.8)
        self.assertGreater(bub.width, 60)
        self.assertGreater(ty, 40)
        dm = sticker_danmaku_sprite('观众', st, SELF_GREEN)
        self.assertGreater(dm.width, 60)

    def test_moyu_fishing_hidden_difficulty_rewards_and_fisherman_peek(self):
        # Verify hidden difficulty only reveals on win and gives 1 / 3 / 5 fish
        for tier, expected_fish in (('easy', 1), ('medium', 3), ('hard', 5)):
            eng = MoyuFishingEngine(rng=random.Random(42))
            eng.start_round(forced_difficulty=tier)
            self.assertFalse(eng.difficulty_revealed)
            self.assertIn('???', eng.revealed_difficulty_label)
            # Keep fish aligned inside bar and overseer away until win
            for _ in range(400):
                eng.overseer_state = 'away'
                eng.overseer_timer = 5.0
                eng.fish_pos = eng.bar_pos + eng.bar_height * 0.5
                eng.step(0.03, mouse_down=False)
                if eng.state != 'playing':
                    break
            self.assertEqual(eng.state, 'won')
            self.assertTrue(eng.difficulty_revealed)
            self.assertEqual(eng.reward_fish, expected_fish)
            self.assertIn(DIFFICULTY_TIERS[tier]['label'], eng.revealed_difficulty_label)

        # Verify holding mouse while Fisherman is peeking -> CAUGHT!
        eng2 = MoyuFishingEngine(rng=random.Random(7))
        eng2.start_round(forced_difficulty='medium')
        eng2.overseer_state = 'peeking'
        eng2.overseer_timer = 1.5
        eng2.peek_elapsed = 0.25
        eng2.step(0.03, mouse_down=True)
        self.assertEqual(eng2.state, 'caught')
        self.assertEqual(eng2.cat_pose, 'caught')

        # Verify releasing mouse while Fisherman is peeking -> Golden Cat pretends safely!
        eng3 = MoyuFishingEngine(rng=random.Random(7))
        eng3.start_round(forced_difficulty='medium')
        eng3.overseer_state = 'peeking'
        eng3.overseer_timer = 0.1
        eng3.peek_elapsed = 0.3
        eng3.step(0.03, mouse_down=False)
        self.assertEqual(eng3.state, 'playing')
        self.assertEqual(eng3.cat_pose, 'pretend')

    def test_lan_sticker_and_gift_broadcast(self):
        host = LanSession('host', room='摸鱼大王房', nickname='摸鱼大王', port=0, discovery_port=0)
        guest = LanSession('guest', nickname='好友B')
        try:
            host.start_host()
            guest.connect_guest('127.0.0.1', host.port)
            self.assertTrue(_wait_until(lambda: len(guest.room_snapshot()['members']) == 2))
            host.drain()
            guest.drain()

            sid, fmt, b64 = encode_sticker_image(Image.new('RGBA', (64, 64), (100, 200, 150, 255)))
            self.assertTrue(host.send_sticker(sid, fmt, b64))
            gmsgs = []
            self.assertTrue(_wait_until(lambda: (gmsgs.extend(guest.drain()), any(m.get('type') == 'sticker' for m in gmsgs))[1]))
            smsg = next(m for m in gmsgs if m.get('type') == 'sticker')
            self.assertEqual(smsg['sticker_id'], sid)
            self.assertEqual(smsg['seat'], 0)

            # Valid seated gift -> broadcast; invalid non-seated target (2) rejected
            self.assertFalse(guest.send_gift(2, 'flower'))
            self.assertTrue(guest.send_gift(0, 'egg'))
            hmsgs = []
            self.assertTrue(_wait_until(lambda: (hmsgs.extend(host.drain()), any(m.get('type') == 'gift' for m in hmsgs))[1]))
            gmsg = next(m for m in hmsgs if m.get('type') == 'gift')
            self.assertEqual(gmsg['gift'], 'egg')
            self.assertEqual(gmsg['target_seat'], 0)
        finally:
            guest.close()
            host.close()

    def test_ui_dialogs_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = tk.Tk()
            root.withdraw()
            try:
                store = StickerStore(Path(tmp) / 'stickers')
                sid, fmt, b64 = encode_sticker_image(Image.new('RGBA', (64, 64), (240, 120, 150, 255)))
                sp = StickerPickerDialog(root, store, on_send_sticker=lambda it: None)
                root.update()
                sp.close()

                entries = [
                    {'kind': 'text', 'sender': '朋友', 'avatar': 'preset:cat', 'text': '好球！', 'is_self': False, 'ts': time.time()},
                    {'kind': 'sticker', 'sender': '朋友', 'avatar': 'preset:cat', 'sticker_id': sid, 'fmt': fmt, 'b64': b64, 'is_self': False, 'ts': time.time()},
                    {'kind': 'gift', 'sender': '朋友', 'avatar': 'preset:cat', 'target_name': '摸鱼大王', 'gift': 'flower', 'is_self': False, 'ts': time.time()},
                ]
                ch = ChatHistoryDialog(root, store, entries)
                root.update()
                ch.close()

                inv = [5, 1, 1]
                md = MoyuDialog(
                    root,
                    get_inventory=lambda: tuple(inv),
                    on_award_fish=lambda n: inv.__setitem__(0, inv[0] + n),
                    on_exchange=lambda k, q: (True, 'ok'),
                )
                root.update()
                md.close()

                fx = TopmostGiftEffects(root)
                fx.set_hidden(True)
                fx.close()
                del sp, ch, md, fx
            finally:
                root.destroy()
                import gc
                gc.collect()

    def test_wechat_extensionless_html_and_gif_smooth_rendering(self):
        from dib.art import compose_sticker_bubble, sticker_bubble_shell
        from dib.stickers import _extract_html_image_paths, _try_encode_path, encode_sticker_frames

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # 1) Extensionless WeChat-style GIF file must still decode and preserve animation
            noext = tmp_dir / 'a1b2c3d4e5f67890abcdef1234567890'
            f1 = Image.new('RGBA', (80, 80), (220, 60, 60, 255))
            f2 = Image.new('RGBA', (80, 80), (60, 220, 120, 255))
            f3 = Image.new('RGBA', (80, 80), (60, 120, 220, 255))
            f1.save(noext, format='GIF', save_all=True, append_images=[f2, f3], duration=70, loop=0)
            res = _try_encode_path(noext)
            self.assertIsNotNone(res)
            sid, fmt, b64 = res
            self.assertIn(fmt, ('webp', 'gif'))
            frames, durs = decode_sticker_frames(b64, max_size=110)
            self.assertEqual(len(frames), 3)
            self.assertTrue(all(16 <= d <= 260 for d in durs))

            # 2) HTML Format <img src="file:///..."> extraction
            uri_path = str(noext).replace('\\', '/')
            html = f'<html><body><img src="file:///{uri_path}"></body></html>'.encode('utf-8')
            extracted = _extract_html_image_paths(html)
            self.assertEqual(len(extracted), 1)
            self.assertEqual(extracted[0], noext)

            # 3) Screen-recorded 60-frame 60 FPS animation -> preserves 60 frames & 16-20ms timing!
            seq60 = [Image.new('RGBA', (80, 80), ((i * 7) % 255, (i * 13) % 255, 160, 255)) for i in range(60)]
            _, rec_fmt, rec_b64 = encode_sticker_frames(seq60, [17] * 60)
            self.assertIn(rec_fmt, ('webp', 'gif'))
            dec60, durs60 = decode_sticker_frames(rec_b64, max_size=110)
            self.assertEqual(len(dec60), 60)
            self.assertTrue(all(16 <= d <= 25 for d in durs60))
            _, still_fmt, still_b64 = encode_sticker_frames([f1, f1.copy(), f1.copy()], [33, 33, 33])
            still_dec, _ = decode_sticker_frames(still_b64, max_size=110)
            self.assertEqual(len(still_dec), 1)

            # 4) StickerStore add_image & add_frames + pre-rendered bubble shell fast composition
            store = StickerStore(tmp_dir / 'store')
            it_img, added1 = store.add_image(f1, label='微信静图')
            it_gif, added2 = store.add_frames([f1, f2, f3], [33, 33, 33], label='微信动图')
            self.assertTrue(added1 and added2)
            self.assertIn(it_gif.fmt, ('webp', 'gif'))

            shell = sticker_bubble_shell('摸鱼大王', frames[0].width, frames[0].height, (92, 214, 160), direction='up')
            composed0, tx0, ty0 = compose_sticker_bubble(shell, frames[0])
            composed1, tx1, ty1 = compose_sticker_bubble(shell, frames[1])
            self.assertEqual(composed0.size, composed1.size)
            self.assertEqual((tx0, ty0), (tx1, ty1))


if __name__ == '__main__':
    unittest.main()
