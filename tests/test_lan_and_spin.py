"""Tests for cue-ball English/spin physics and LAN multiplayer synchronization."""
from __future__ import annotations

import time
import unittest

from dib.art import spin_toast_art
from dib.eight_ball import MODE_8BALL_LAN, MODE_8BALL_PVP
from dib.lan import LanScanner, LanSession, parse_address
from dib.table import BilliardsMotion, clamp_spin, spin_label, step_spin


class SpinPhysicsTests(unittest.TestCase):
    def _make_straight_hit_table(self):
        table = BilliardsMotion((0, 0, 1920, 1040), [(48, 48)] * 15, mode=MODE_8BALL_PVP)
        # Keep only ball 0 directly ahead of white ball along +x.
        for idx in range(1, 15):
            table.sunk.add(idx + 1)
        table.break_shot = False
        table.white.x = table.bounds[0] + table.width * 0.30
        table.white.y = (table.bounds[1] + table.bounds[3]) / 2
        target = table.icons[0]
        target.x = table.white.x + table.white.radius * 6
        target.y = table.white.y
        table.aim_at(target.x, target.y)
        return table, target

    def _run_until_stop(self, table, max_seconds=5.0):
        now = 1.0
        dt = 0.01
        steps = int(max_seconds / dt)
        for _ in range(steps):
            now += dt
            table.step(dt, now)
            if table.state != 'stroke' and table.state != 'rolling':
                break

    def test_clamp_and_label(self):
        sx, sy = clamp_spin(2.0, 0.0)
        self.assertAlmostEqual(sx, 0.85, places=4)
        self.assertEqual(spin_label(0.0, 0.0), '中杆')
        self.assertEqual(spin_label(0.0, 0.7), '高杆')
        self.assertEqual(spin_label(0.0, -0.7), '低杆')
        self.assertEqual(spin_label(0.6, 0.5), '高杆+右塞')
        self.assertEqual(spin_label(-0.6, -0.5), '低杆+左塞')

    def test_keyboard_step_spin_and_toast(self):
        # Start at 中杆 (0, 0) -> Up => 高杆 -> Left => 高杆+左塞 -> Down => 左塞 -> Right => 中杆
        sx, sy = 0.0, 0.0
        sx, sy = step_spin(sx, sy, 0, 1)
        self.assertEqual(spin_label(sx, sy), '高杆')
        sx, sy = step_spin(sx, sy, -1, 0)
        self.assertEqual(spin_label(sx, sy), '高杆+左塞')
        toast = spin_toast_art(sx, sy, spin_label(sx, sy))
        self.assertEqual(toast.mode, 'RGBA')
        self.assertGreater(toast.width, 100)
        sx, sy = step_spin(sx, sy, 0, -1)
        self.assertEqual(spin_label(sx, sy), '左塞')
        sx, sy = step_spin(sx, sy, 1, 0)
        self.assertEqual((sx, sy), (0.0, 0.0))
        self.assertEqual(spin_label(sx, sy), '中杆')

    def test_topspin_follows_forward_and_backspin_draws_backward(self):
        t_center, target_c = self._make_straight_hit_table()
        contact_x = target_c.x - (t_center.white.radius + target_c.radius)
        t_center.shoot(0.65, 1.0, spin=(0.0, 0.0))
        self._run_until_stop(t_center)

        t_follow, _ = self._make_straight_hit_table()
        t_follow.shoot(0.65, 1.0, spin=(0.0, 0.85))
        self._run_until_stop(t_follow)

        t_draw, _ = self._make_straight_hit_table()
        t_draw.shoot(0.65, 1.0, spin=(0.0, -0.85))
        self._run_until_stop(t_draw)

        # Topspin should roll significantly past the center-ball stop point; backspin should draw behind contact.
        self.assertGreater(t_follow.white.x, t_center.white.x + t_follow.white.radius * 2)
        self.assertLess(t_draw.white.x, contact_x - t_draw.white.radius * 1.5)
        # Spin auto-resets after shooting.
        self.assertEqual(t_follow.spin, (0.0, 0.0))

    def test_right_and_left_english_deflect_off_top_rail(self):
        def shoot_top_rail(spin_x):
            table = BilliardsMotion((0, 0, 1920, 1040), [(48, 48)] * 15, mode=MODE_8BALL_PVP)
            for idx in range(15):
                table.sunk.add(idx + 1)
            start_x = (table.bounds[0] + table.bounds[2]) / 2
            start_y = table.bounds[1] + table.height * 0.45
            table.white.x, table.white.y = start_x, start_y
            # Aim straight UP toward top rail (between side pocket and corner pocket, offset slightly).
            table.white.x = table.bounds[0] + table.width * 0.32
            table.aim = (0.0, -1.0)
            table.shoot(0.6, 1.0, spin=(spin_x, 0.0))
            now = 1.0
            for _ in range(120):
                now += 0.01
                table.step(0.01, now)
            return table.white.x - (table.bounds[0] + table.width * 0.32)

        right_dx = shoot_top_rail(0.8)
        left_dx = shoot_top_rail(-0.8)
        self.assertGreater(right_dx, 25.0)
        self.assertLess(left_dx, -25.0)

    def test_aim_preview_bends_with_spin(self):
        table, _ = self._make_straight_hit_table()
        table.set_spin(0.0, 0.8)
        lines_follow, _ = table.aim_preview()
        table.set_spin(0.0, -0.8)
        lines_draw, _ = table.aim_preview()
        white_follow = next(end for role, _, end in lines_follow if role == 'white')
        white_draw = next(end for role, _, end in lines_draw if role == 'white')
        self.assertGreater(white_follow[0], white_draw[0])


class LanSyncTests(unittest.TestCase):
    def test_parse_address(self):
        self.assertEqual(parse_address('192.168.1.10'), ('192.168.1.10', 24888))
        self.assertEqual(parse_address('192.168.1.10:25000'), ('192.168.1.10', 25000))
        with self.assertRaises(ValueError):
            parse_address('')
        with self.assertRaises(ValueError):
            parse_address('192.168.1.10:99999')

    def test_host_guest_loopback_handshake_and_state_sync(self):
        # Different resolutions on host vs guest to verify normalized coordinate fidelity!
        host_table = BilliardsMotion((0, 0, 1920, 1040), [(48, 48)] * 15, mode=MODE_8BALL_LAN)
        host_table.set_mode(MODE_8BALL_LAN, lan_role='host', guide_allowed=False)

        guest_table = BilliardsMotion((0, 0, 2560, 1400), [(64, 64)] * 15, mode=MODE_8BALL_LAN)
        guest_table.set_mode(MODE_8BALL_LAN, lan_role='guest', guide_allowed=True)

        host = LanSession('host', room='测试房', guide_allowed=False, port=0, discovery_port=24999)
        guest = LanSession('guest')
        try:
            host.start_host()
            guest.connect_guest('127.0.0.1', host.port, timeout=3.0)

            deadline = time.monotonic() + 3.0
            welcome = None
            while time.monotonic() < deadline and welcome is None:
                for msg in guest.drain():
                    if msg.get('type') == 'welcome':
                        welcome = msg
                time.sleep(0.02)
            self.assertIsNotNone(welcome)
            self.assertFalse(welcome['guide_allowed'])

            host_table.lan_connected = True
            guest_table.lan_connected = True
            state_msg = host_table.export_lan_state()
            self.assertTrue(host.send(state_msg))

            received = None
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and received is None:
                for msg in guest.drain():
                    if msg.get('type') == 'state':
                        received = msg
                time.sleep(0.02)
            self.assertIsNotNone(received)
            guest_table.apply_lan_state(received)

            self.assertFalse(guest_table.guide_allowed)
            self.assertEqual(guest_table.ball_numbers[:15], host_table.ball_numbers[:15])
            # Verify normalized white-ball position matches across 1920x1040 and 2560x1400!
            h_nx = (host_table.white.x - host_table.bounds[0]) / host_table.width
            g_nx = (guest_table.white.x - guest_table.bounds[0]) / guest_table.width
            self.assertAlmostEqual(h_nx, g_nx, places=3)

            # Switch turn to guest and verify guest shoot command arrives at host.
            host_table.rules.current_player = 1
            host_table.break_shot = False
            self.assertTrue(guest.send({'type': 'shoot', 'dx': 1.0, 'dy': 0.0, 'power': 0.5, 'spin': [0.4, -0.3]}))
            got_shoot = None
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline and got_shoot is None:
                for msg in host.drain():
                    if msg.get('type') == 'shoot':
                        got_shoot = msg
                time.sleep(0.02)
            self.assertIsNotNone(got_shoot)
            self.assertTrue(host_table.apply_remote_shoot(
                got_shoot['dx'], got_shoot['dy'], got_shoot['power'], got_shoot['spin'], 2.0))
            self.assertEqual(host_table.state, 'stroke')
        finally:
            guest.close()
            host.close()

    def test_udp_scanner_lifecycle(self):
        scanner = LanScanner(discovery_port=24998)
        scanner.start()
        try:
            self.assertIsInstance(scanner.rooms(), list)
        finally:
            scanner.close()

    def test_local_lan_ip_skips_clash_tun_adapter(self):
        from dib.lan import local_lan_ip, physical_lan_adapters

        ip = local_lan_ip()
        self.assertFalse(ip.startswith('198.18.'), f'Should skip proxy TUN IP, got {ip}')
        self.assertFalse(ip.startswith('198.19.'), f'Should skip proxy TUN IP, got {ip}')
        adapters = physical_lan_adapters()
        for adapter in adapters:
            self.assertFalse(adapter.is_virtual)

    def test_tcp_probe_discovers_host_without_consuming_slot(self):
        host = LanSession('host', room='TCP探测测试房', guide_allowed=True, port=0, discovery_port=24997)
        scanner = LanScanner(discovery_port=24997, game_port=0)
        guest = LanSession('guest')
        try:
            host.start_host()
            scanner._probe_tcp_host('127.0.0.1', host.port, timeout=1.0)
            rooms = scanner.rooms()
            self.assertEqual(len(rooms), 1)
            self.assertEqual(rooms[0].room, 'TCP探测测试房')
            self.assertEqual(rooms[0].port, host.port)
            # Probe must NOT occupy the host's game slot: real guest can still connect cleanly!
            self.assertFalse(host.connected)
            guest.connect_guest('127.0.0.1', host.port, timeout=2.0)
            deadline = time.monotonic() + 2.0
            got_welcome = False
            while time.monotonic() < deadline and not got_welcome:
                for msg in guest.drain():
                    if msg.get('type') == 'welcome':
                        got_welcome = True
                time.sleep(0.02)
            self.assertTrue(got_welcome)
        finally:
            guest.close()
            scanner.close()
            host.close()

    def test_break_without_pot_switches_turn_and_syncs_nicknames(self):
        from dib.art import cue_art, turn_banner_art

        host_table = BilliardsMotion((0, 0, 1920, 1040), [(48, 48)] * 15, mode=MODE_8BALL_LAN,
                                     player_names=('张三', '李四'))
        host_table.set_mode(MODE_8BALL_LAN, lan_role='host', guide_allowed=True, player_names=('张三', '李四'))
        guest_table = BilliardsMotion((0, 0, 1920, 1040), [(48, 48)] * 15, mode=MODE_8BALL_LAN,
                                      player_names=('房主', '李四'))
        guest_table.set_mode(MODE_8BALL_LAN, lan_role='guest', guide_allowed=True, player_names=('房主', '李四'))

        host = LanSession('host', room='昵称测试房', nickname='张三', guide_allowed=True, port=0, discovery_port=24996)
        guest = LanSession('guest', nickname='李四')
        try:
            host.start_host()
            guest.connect_guest('127.0.0.1', host.port, timeout=2.0)

            deadline = time.monotonic() + 2.0
            welcome = None
            while time.monotonic() < deadline and welcome is None:
                for msg in guest.drain():
                    if msg.get('type') == 'welcome':
                        welcome = msg
                time.sleep(0.02)
            self.assertIsNotNone(welcome)
            self.assertEqual(welcome.get('host_name'), '张三')
            self.assertEqual(host.peer_name, '李四')

            host_table.lan_connected = True
            guest_table.lan_connected = True
            self.assertTrue(host_table.is_local_turn())
            self.assertFalse(guest_table.is_local_turn())

            # Host executes a soft break that hits the rack without potting any ball.
            self.assertTrue(host_table.shoot(0.25, 1.0))
            now = 1.0
            for _ in range(1500):
                now += 0.016
                host_table.step(0.016, now)
                if host_table.state not in ('stroke', 'rolling'):
                    break
            self.assertEqual(host_table.shot_pocketed, [])
            self.assertEqual(host_table.rules.current_player, 1)
            self.assertIn('李四', host_table.rules.notice)
            self.assertFalse(host_table.is_local_turn())

            # Sync state to guest: guest now owns the turn and sees both nicknames!
            guest_table.apply_lan_state(host_table.export_lan_state())
            self.assertEqual(guest_table.rules.current_player, 1)
            self.assertEqual(guest_table.rules.player_names, ['张三', '李四'])
            self.assertTrue(guest_table.is_local_turn())

            # Render green/yellow turn banner and tinted cues cleanly.
            banner, _, _ = turn_banner_art(guest_table, '李四', '张三', True, '未分球')
            self.assertGreater(banner.width, 100)
            c_self, _, _ = cue_art(((100, 100), (20, 100)), thickness=1.65, owner='self')
            c_opp, _, _ = cue_art(((100, 100), (20, 100)), thickness=1.65, owner='opponent')
            self.assertEqual(c_self.size, c_opp.size)
        finally:
            guest.close()
            host.close()

    def test_multi_client_room_seats_spectators_and_danmaku(self):
        from dib.art import DANMAKU_PALETTE, danmaku_sprite, danmaku_strip_art

        host = LanSession('host', room='多人大厅', nickname='房主A', guide_allowed=True, port=0, discovery_port=24995)
        g1 = LanSession('guest', nickname='选手B')
        g2 = LanSession('guest', nickname='观众C')
        try:
            host.start_host()
            g1.connect_guest('127.0.0.1', host.port, timeout=2.0)
            g2.connect_guest('127.0.0.1', host.port, timeout=2.0)

            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                for s in (host, g1, g2):
                    s.drain()
                snap = host.room_snapshot()
                if len(snap['members']) == 3 and g1.client_id and g2.client_id:
                    break
                time.sleep(0.02)

            snap = host.room_snapshot()
            self.assertEqual(len(snap['members']), 3)
            self.assertEqual(snap['seats'][0], 'host')
            self.assertEqual(snap['seats'][1], g1.client_id)

            # Host stands up to spectate, and g2 sits into Seat 0!
            host.request_stand()
            g2.request_sit(0)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                for s in (host, g1, g2):
                    s.drain()
                if host.room_snapshot()['seats'] == [g2.client_id, g1.client_id]:
                    break
                time.sleep(0.02)
            self.assertEqual(host.room_snapshot()['seats'], [g2.client_id, g1.client_id])

            # Host starts the match with g2 vs g1 seated.
            self.assertTrue(host.request_start_match())
            self.assertTrue(host.room_snapshot()['match_started'])

            # Host (now spectating!) sends a danmaku; everyone including g1 & g2 must receive it!
            self.assertTrue(host.send_danmaku('666 这杆太帅了！'))
            got = {'host': None, 'g1': None, 'g2': None}
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and any(v is None for v in got.values()):
                for key, sess in (('host', host), ('g1', g1), ('g2', g2)):
                    for msg in sess.drain():
                        if msg.get('type') == 'danmaku':
                            got[key] = msg
                time.sleep(0.02)
            for key, msg in got.items():
                self.assertIsNotNone(msg, f'{key} missed danmaku')
                self.assertEqual(msg['sender'], '房主A')
                self.assertEqual(msg['text'], '666 这杆太帅了！')
                self.assertTrue(msg['spectator'])

            # Verify danmaku sprite & top-of-felt strip rendering.
            sprite = danmaku_sprite('观众C', '加油！', DANMAKU_PALETTE[0], 20, is_spectator=True)
            strip = danmaku_strip_art(1200, 36, 3, [{'sprite': sprite, 'lane': 0, 'x': 400.0}])
            self.assertEqual(strip.size, (1200, 108))
            self.assertGreater(strip.getchannel('A').getbbox()[2], 400)
        finally:
            g2.close()
            g1.close()
            host.close()

    def test_seat2_cross_resolution_cut_shot_guide_matches_host_pocket(self):
        """Seat 2 on 1366x728 aiming a cut shot must sink the exact ball on a 2560x1440 Host."""
        import math

        host_table = BilliardsMotion((0, 0, 2560, 1400), [(48, 48)] * 15, mode=MODE_8BALL_LAN)
        host_table.set_mode(MODE_8BALL_LAN, lan_role='host', guide_allowed=True, match_started=True)
        host_table.lan_connected = True
        host_table.break_shot = False
        host_table.rules.current_player = 1

        guest_table = BilliardsMotion((0, 0, 1366, 728), [(48, 48)] * 15, mode=MODE_8BALL_LAN)
        guest_table.set_mode(MODE_8BALL_LAN, lan_role='guest', guide_allowed=True, match_started=True)
        guest_table.lan_connected = True

        # Leave only ball 0 on Host for a ~30-degree cut into the top-right pocket.
        for idx in range(1, 15):
            host_table.sunk.add(idx + 1)
        left, top, right, bottom = host_table.bounds
        target = host_table.icons[0]
        target.x = left + host_table.width * 0.78
        target.y = top + host_table.height * 0.28
        host_table.white.x = left + host_table.width * 0.56
        host_table.white.y = top + host_table.height * 0.42

        # Sync Host -> Guest and verify exact normalized radius parity.
        guest_table.apply_lan_state(host_table.export_lan_state())
        self.assertAlmostEqual(guest_table.radius / guest_table.height,
                               host_table.radius / host_table.height, places=4)
        self.assertAlmostEqual(guest_table.white_radius / guest_table.height,
                               host_table.white_radius / host_table.height, places=4)

        # Guest computes ghost-ball aim into Guest's top-right corner pocket!
        g_target = guest_table.icons[0]
        px, py = guest_table.pockets[2]  # top-right pocket
        dx, dy = px - g_target.x, py - g_target.y
        dist = math.hypot(dx, dy)
        ux, uy = dx / dist, dy / dist
        contact = g_target.radius + guest_table.white.radius
        gx, gy = g_target.x - ux * contact, g_target.y - uy * contact
        guest_table.aim_at(gx, gy)

        # Send Guest's exact aim vector to Host and simulate!
        self.assertTrue(host_table.apply_remote_shoot(
            guest_table.aim[0], guest_table.aim[1], 0.55, (0.0, 0.0), 1.0, player_index=1))
        now = 1.0
        for _ in range(1000):
            now += 0.01
            host_table.step(0.01, now)
            if 1 in host_table.sunk:
                break
        self.assertIn(1, host_table.sunk, 'Cut shot aimed by Seat 2 on 1366x728 must sink on 2560x1440 Host!')


if __name__ == '__main__':
    unittest.main()
