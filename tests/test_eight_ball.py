"""Tests for standard 8-ball rules, rack layout, physics integration, AI, and ball artwork."""
from __future__ import annotations

import random
import unittest

from PIL import Image, ImageDraw

from dib.art import ball_in_hand_art, eight_ball_art, guide_art, round_actions_art
from dib.eight_ball import (
    MODE_8BALL_AI,
    MODE_8BALL_PVP,
    MODE_CLASSIC,
    EightBallRules,
    ball_group,
    choose_ai_ball_in_hand,
    plan_ai_shot,
    standard_rack_numbers,
)
from dib.table import BilliardsMotion


def _sample_icon(color=(60, 170, 240, 255)):
    img = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((8, 8, 56, 56), radius=12, fill=color)
    return img


class RackLayoutTests(unittest.TestCase):
    def test_standard_rack_obeys_wpa_constraints(self):
        rng = random.Random(42)
        for _ in range(30):
            rack = standard_rack_numbers(rng)
            self.assertEqual(len(rack), 15)
            self.assertEqual(set(rack), set(range(1, 16)))
            self.assertEqual(rack[0], 1)
            self.assertEqual(rack[4], 8)
            corners = {ball_group(rack[10]), ball_group(rack[14])}
            self.assertEqual(corners, {'solid', 'stripe'})


class EightBallRulesTests(unittest.TestCase):
    def test_break_assigns_single_group_and_keeps_open_on_mixed(self):
        rules = EightBallRules(MODE_8BALL_PVP)
        alive_before = set(range(1, 16))
        outcome = rules.evaluate_shot(
            was_break=True, first_hit=1, pocketed=[3], scratch=False,
            alive_before=alive_before, alive_after=alive_before - {3},
        )
        self.assertEqual(outcome.next_player, 0)
        self.assertEqual(rules.groups, ['solid', 'stripe'])
        self.assertFalse(outcome.foul)

        rules_mixed = EightBallRules(MODE_8BALL_PVP)
        outcome_mixed = rules_mixed.evaluate_shot(
            was_break=True, first_hit=1, pocketed=[3, 11], scratch=False,
            alive_before=alive_before, alive_after=alive_before - {3, 11},
        )
        self.assertEqual(outcome_mixed.next_player, 0)
        self.assertEqual(rules_mixed.groups, [None, None])
        self.assertFalse(outcome_mixed.foul)

    def test_break_eight_ball_spots_without_ending_match(self):
        rules = EightBallRules(MODE_8BALL_PVP)
        alive_before = set(range(1, 16))
        outcome = rules.evaluate_shot(
            was_break=True, first_hit=1, pocketed=[8], scratch=False,
            alive_before=alive_before, alive_after=alive_before - {8},
        )
        self.assertTrue(outcome.spot_eight)
        self.assertIsNone(outcome.winner)

    def test_open_table_assigns_solids_and_stripes(self):
        rules = EightBallRules(MODE_8BALL_AI)
        alive_before = set(range(1, 16))
        outcome = rules.evaluate_shot(
            was_break=False, first_hit=2, pocketed=[2], scratch=False,
            alive_before=alive_before, alive_after=alive_before - {2},
        )
        self.assertEqual(rules.groups, ['solid', 'stripe'])
        self.assertEqual(outcome.next_player, 0)
        self.assertFalse(outcome.foul)

    def test_hitting_opponent_ball_first_is_foul_with_ball_in_hand(self):
        rules = EightBallRules(MODE_8BALL_AI)
        rules.groups = ['solid', 'stripe']
        alive = set(range(1, 16))
        outcome = rules.evaluate_shot(
            was_break=False, first_hit=11, pocketed=[2], scratch=False,
            alive_before=alive, alive_after=alive - {2},
        )
        self.assertTrue(outcome.foul)
        self.assertTrue(outcome.ball_in_hand)
        self.assertEqual(outcome.next_player, 1)

    def test_hitting_eight_first_on_open_table_is_foul(self):
        rules = EightBallRules(MODE_8BALL_PVP)
        alive = set(range(1, 16))
        outcome = rules.evaluate_shot(
            was_break=False, first_hit=8, pocketed=[], scratch=False,
            alive_before=alive, alive_after=alive,
        )
        self.assertTrue(outcome.foul)
        self.assertTrue(outcome.ball_in_hand)
        self.assertEqual(outcome.next_player, 1)

    def test_early_eight_ball_loses_immediately(self):
        rules = EightBallRules(MODE_8BALL_AI)
        rules.groups = ['solid', 'stripe']
        alive_before = {1, 8, 9, 10}
        outcome = rules.evaluate_shot(
            was_break=False, first_hit=1, pocketed=[8], scratch=False,
            alive_before=alive_before, alive_after={1, 9, 10},
        )
        self.assertEqual(outcome.winner, 1)

    def test_clean_eight_ball_after_clearing_group_wins(self):
        rules = EightBallRules(MODE_8BALL_AI)
        rules.groups = ['solid', 'stripe']
        alive_before = {8, 9, 10}
        outcome = rules.evaluate_shot(
            was_break=False, first_hit=8, pocketed=[8], scratch=False,
            alive_before=alive_before, alive_after={9, 10},
        )
        self.assertEqual(outcome.winner, 0)
        self.assertFalse(outcome.foul)

    def test_eight_ball_with_scratch_loses(self):
        rules = EightBallRules(MODE_8BALL_AI)
        rules.groups = ['solid', 'stripe']
        alive_before = {8, 9}
        outcome = rules.evaluate_shot(
            was_break=False, first_hit=8, pocketed=[8], scratch=True,
            alive_before=alive_before, alive_after={9},
        )
        self.assertEqual(outcome.winner, 1)
        self.assertTrue(outcome.foul)


class EightBallTableTests(unittest.TestCase):
    def make_table(self, count=20, mode=MODE_8BALL_AI):
        return BilliardsMotion((0, 0, 1920, 1040), [(48, 48)] * count, mode=mode)

    def test_caps_to_fifteen_balls_and_switches_back_to_classic(self):
        table = self.make_table(count=20, mode=MODE_8BALL_AI)
        self.assertEqual(table.icon_count, 15)
        self.assertEqual(len(table.alive_ball_numbers()), 15)
        self.assertEqual(len(table.inactive_indices), 5)

        table.set_mode(MODE_CLASSIC)
        self.assertEqual(table.icon_count, 20)
        self.assertEqual(len(table.inactive_indices), 0)

    def test_aim_preview_flags_illegal_target_in_eight_ball(self):
        table = self.make_table(count=15, mode=MODE_8BALL_PVP)
        table.break_shot = False
        table.rules.groups = ['solid', 'stripe']
        # Find one stripe ball and place it directly to the right of the cue ball.
        stripe_idx = next(i for i, n in enumerate(table.ball_numbers) if ball_group(n) == 'stripe')
        for idx, body in enumerate(table.icons):
            if idx != stripe_idx:
                table.sunk.add(idx + 1)
        target = table.icons[stripe_idx]
        target.x = table.white.x + 140
        target.y = table.white.y
        table.aim_at(target.x, target.y)
        lines, circles = table.aim_preview()
        self.assertTrue(any(role == 'illegal_target' for role, _, _ in circles))
        self.assertTrue(any(role == 'illegal' for role, _, _ in lines))
        # Ensure guide_art renders the illegal role cleanly without KeyError.
        frame, _, _ = guide_art(lines, circles)
        self.assertGreater(frame.width, 0)

    def test_ai_places_free_ball_and_shoots(self):
        table = self.make_table(count=15, mode=MODE_8BALL_AI)
        table.rules.current_player = 1
        table.rules.groups = ['solid', 'stripe']
        table.break_shot = False
        table.white_sunk = True
        table.sunk.add(0)
        table.state = 'ball_in_hand'

        alive = [i for i in range(1, 16) if i not in table.sunk]
        legal = table.legal_target_indices()
        px, py = choose_ai_ball_in_hand(table, legal, alive)
        self.assertTrue(table.can_place_white(px, py))

        now = 1.0
        for _ in range(50):
            now += 0.04
            table.step(0.04, now)
            if table.state in ('stroke', 'rolling'):
                break
        self.assertIn(table.state, ('stroke', 'rolling'))

    def test_ai_planner_returns_unit_vector_and_valid_power(self):
        table = self.make_table(count=15, mode=MODE_8BALL_AI)
        alive = [i for i in range(1, 16)]
        aim, power = plan_ai_shot(table, alive, alive, is_break=False, rng=random.Random(7))
        self.assertAlmostEqual(aim[0] ** 2 + aim[1] ** 2, 1.0, places=4)
        self.assertGreaterEqual(power, 0.2)
        self.assertLessEqual(power, 1.0)


class EightBallArtTests(unittest.TestCase):
    def test_solid_eight_and_stripe_balls_render_distinctly(self):
        icon = _sample_icon()
        solid = eight_ball_art(icon, 1, 26)
        eight = eight_ball_art(icon, 8, 26)
        stripe = eight_ball_art(icon, 9, 26)
        for img in (solid, eight, stripe):
            self.assertEqual(img.mode, 'RGBA')
            self.assertEqual(img.width, img.height)
            self.assertGreater(img.width, 40)
            # Corners must be transparent (round sphere).
            self.assertEqual(img.getpixel((0, 0))[3], 0)
        # Top cap of stripe #9 should be bright ivory white, unlike solid #1 (yellow) and #8 (black).
        cx = solid.width // 2
        top_y = round(solid.height * 0.16)
        sp = stripe.getpixel((cx, top_y))
        ep = eight.getpixel((cx, top_y))
        self.assertGreater(min(sp[:3]), 190)
        self.assertLess(max(ep[:3]), 90)

    def test_ball_in_hand_and_victory_banner_render(self):
        ok_img = ball_in_hand_art(22, valid=True)
        bad_img = ball_in_hand_art(22, valid=False)
        self.assertEqual(ok_img.size, bad_img.size)
        table = BilliardsMotion((0, 0, 1920, 1040), [(48, 48)] * 15, mode=MODE_8BALL_AI)
        banner, _, _ = round_actions_art(table, headline='你清台并合法打进黑8！')
        self.assertGreater(banner.height, 80)

    def test_hide_transient_layers_hides_round_actions_and_resets_keys(self):
        from unittest.mock import patch
        import win32con
        from dib.overlay import BilliardsOverlay

        overlay = BilliardsOverlay.__new__(BilliardsOverlay)
        overlay.table_windows = {'round_actions': 101, 'placement': 102, 'cue': 103, 'guide': 104, 'charge': 105}
        overlay.round_actions_key = (1, None, None, 'win')
        overlay.placement_key = (10, 20, True)
        overlay.cue_key = (1, 2, 3, 4)
        overlay.guide_key = ('g',)
        overlay.charge_key = ('c',)
        overlay.round_action_hover = 'again'
        overlay.round_action_pressed = (1, 'again')

        with patch('dib.overlay.win32gui.ShowWindow') as show_window:
            overlay.hide_transient_layers()

        hidden_hwnds = {call.args[0] for call in show_window.call_args_list if call.args[1] == win32con.SW_HIDE}
        self.assertEqual(hidden_hwnds, {101, 102, 103, 104, 105})
        self.assertIsNone(overlay.round_actions_key)
        self.assertIsNone(overlay.placement_key)
        self.assertIsNone(overlay.cue_key)
        self.assertIsNone(overlay.guide_key)
        self.assertIsNone(overlay.charge_key)


if __name__ == '__main__':
    unittest.main()
