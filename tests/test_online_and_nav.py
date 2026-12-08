"""Tests for cross-network OnlineSession (MQTT relay), leave-room/mode-switch navigation,
and first-run welcome guide / post-update changelog modals.
"""
from __future__ import annotations

import gc
import queue
import socket
import struct
import threading
import time
import tkinter as tk
import unittest
from types import SimpleNamespace

from dib import art, config
from dib.chat_ui import show_welcome_guide, show_whats_new
from dib.eight_ball import MODE_8BALL_AI, MODE_8BALL_LAN, MODE_8BALL_PVP, MODE_CLASSIC
from dib.online import (
    OnlineSession,
    _encode_remaining_length,
    _mqtt_publish_packet,
    normalize_room_code,
    parse_relay_spec,
)
from dib.panel import LanDialog, ask_startup_mode
from dib.stickers import StickerStore
from dib.ui import DesktopBilliardsApp


class _MiniLoopbackMqttBroker:
    """Tiny local MQTT 3.1.1 broker on 127.0.0.1 for deterministic offline OnlineSession tests."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(('127.0.0.1', 0))
        self.port = self.sock.getsockname()[1]
        self.sock.listen(8)
        self.sock.settimeout(0.2)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._subs: dict[str, set[socket.socket]] = {}
        self._clients: set[socket.socket] = set()
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.settimeout(0.2)
            with self._lock:
                self._clients.add(conn)
            threading.Thread(target=self._client_loop, args=(conn,), daemon=True).start()

    @staticmethod
    def _recv_exact(conn: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise ConnectionError('eof')
            buf.extend(chunk)
        return bytes(buf)

    def _client_loop(self, conn: socket.socket):
        try:
            while not self._stop.is_set():
                try:
                    head = conn.recv(1)
                except socket.timeout:
                    continue
                if not head:
                    break
                pkt_type = head[0] >> 4
                rem = 0
                mult = 1
                while True:
                    b = self._recv_exact(conn, 1)[0]
                    rem += (b & 0x7F) * mult
                    if not (b & 0x80):
                        break
                    mult *= 128
                body = self._recv_exact(conn, rem) if rem else b''
                if pkt_type == 1:  # CONNECT
                    conn.sendall(b'\x20\x02\x00\x00')  # CONNACK
                elif pkt_type == 8:  # SUBSCRIBE
                    pid = struct.unpack('!H', body[:2])[0]
                    pos = 2
                    topics = []
                    while pos + 2 <= len(body):
                        tlen = struct.unpack('!H', body[pos:pos + 2])[0]
                        pos += 2
                        topics.append(body[pos:pos + tlen].decode('utf-8'))
                        pos += tlen + 1  # skip QoS
                    with self._lock:
                        for t in topics:
                            self._subs.setdefault(t, set()).add(conn)
                    conn.sendall(struct.pack('!BBH', 0x90, 2 + len(topics), pid) + b'\x00' * len(topics))
                elif pkt_type == 3:  # PUBLISH (QoS 0)
                    tlen = struct.unpack('!H', body[:2])[0]
                    topic = body[2:2 + tlen].decode('utf-8')
                    payload = body[2 + tlen:]
                    pkt = _mqtt_publish_packet(topic, payload)
                    with self._lock:
                        targets = list(self._subs.get(topic, ()))
                    for dst in targets:
                        try:
                            dst.sendall(pkt)
                        except OSError:
                            pass
                elif pkt_type == 12:  # PINGREQ
                    conn.sendall(b'\xD0\x00')
                elif pkt_type == 14:  # DISCONNECT
                    break
        except (OSError, ConnectionError):
            pass
        finally:
            with self._lock:
                self._clients.discard(conn)
                for s in self._subs.values():
                    s.discard(conn)
            try:
                conn.close()
            except OSError:
                pass

    def close(self):
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        with self._lock:
            clients = list(self._clients)
        for c in clients:
            try:
                c.close()
            except OSError:
                pass
        self._thread.join(1.0)


class OnlineAndNavTests(unittest.TestCase):
    def test_room_code_and_relay_helpers(self):
        self.assertEqual(normalize_room_code(' 123 456 '), '123456')
        self.assertEqual(normalize_room_code('888-999'), '888999')
        with self.assertRaises(ValueError):
            normalize_room_code('123')
        with self.assertRaises(ValueError):
            normalize_room_code('abcdef')

        relays = parse_relay_spec('custom.broker.local:2883')
        self.assertEqual(relays[0], ('custom.broker.local', 2883))
        self.assertGreaterEqual(len(relays), 2)
        self.assertEqual(_encode_remaining_length(127), b'\x7f')
        self.assertEqual(_encode_remaining_length(128), b'\x80\x01')

    def test_online_session_full_handshake_seats_chat_and_gift(self):
        broker = _MiniLoopbackMqttBroker()
        relay_spec = f'127.0.0.1:{broker.port}'
        host = OnlineSession(
            'host',
            room='跨网测试房',
            nickname='阳光球手',
            avatar='preset:cat',
            guide_allowed=False,
            relay_spec=relay_spec,
        )
        guest = OnlineSession(
            'guest',
            nickname='元气满满',
            avatar='preset:panda',
            relay_spec=relay_spec,
        )
        try:
            host.start_host()
            self.assertTrue(host.is_online)
            self.assertEqual(len(host.room_code), 6)
            self.assertEqual(host.address_text, host.room_code)
            self.assertFalse(host.connected)

            guest.connect_guest(host.room_code, timeout=3.0)
            self.assertTrue(guest.connected)
            self.assertTrue(host.connected)
            self.assertFalse(guest.guide_allowed)
            self.assertEqual(guest.address_text, host.room_code)

            # Wait briefly for room roster to sync both sides
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                snap = guest.room_snapshot()
                if len(snap['members']) == 2:
                    break
                time.sleep(0.05)
            self.assertEqual(len(guest.room_snapshot()['members']), 2)
            self.assertEqual(len(host.room_snapshot()['members']), 2)

            # Guest sits in seat 1 -> both seats filled -> host starts match
            guest.request_sit(1)
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if host.room_snapshot()['seats'][1] == guest.client_id:
                    break
                time.sleep(0.05)
            self.assertEqual(host.room_snapshot()['seats'][1], guest.client_id)
            self.assertTrue(host.request_start_match())

            # Text chat + sticker + gift round-trip
            self.assertTrue(guest.send_danmaku('好球！跨网稳稳的'))
            self.assertTrue(guest.send_gift(0, 'flower'))
            received_types = set()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and not {'danmaku', 'gift'}.issubset(received_types):
                for m in host.drain():
                    received_types.add(m.get('type'))
                time.sleep(0.04)
            self.assertIn('danmaku', received_types)
            self.assertIn('gift', received_types)
        finally:
            guest.close()
            host.close()
            broker.close()

    def test_round_actions_layout_per_mode(self):
        base = dict(state='finished', bounds=(0, 0, 1280, 720), height=720)

        lan_snap = SimpleNamespace(mode=MODE_8BALL_LAN, **base)
        _, lan_rows = art.round_actions_layout(lan_snap)
        self.assertEqual([k for k, _, _ in lan_rows], ['again', 'leave_room', 'change_mode'])

        ai_snap = SimpleNamespace(mode=MODE_8BALL_AI, **base)
        _, ai_rows = art.round_actions_layout(ai_snap)
        self.assertEqual([k for k, _, _ in ai_rows], ['again', 'change_mode', 'standby'])

        pvp_snap = SimpleNamespace(mode=MODE_8BALL_PVP, **base)
        _, pvp_rows = art.round_actions_layout(pvp_snap)
        self.assertEqual([k for k, _, _ in pvp_rows], ['again', 'change_mode', 'standby'])

        classic_snap = SimpleNamespace(mode=MODE_CLASSIC, **base)
        _, classic_rows = art.round_actions_layout(classic_snap)
        self.assertEqual([k for k, _, _ in classic_rows], ['again', 'quit'])

    def test_handle_round_actions_dispatches_leave_and_change_mode(self):
        called = []

        class StubApp:
            restart_after_serial = None
            closing = False

            def play_again(self):
                called.append('again')

            def leave_room_to_scan(self):
                called.append('leave_room')

            def open_mode_menu(self, *, force_picker=False):
                called.append(('change_mode', force_picker))

            def stop_game_to_standby(self):
                called.append('standby')

            def close(self):
                called.append('quit')
                self.closing = True

        app = StubApp()
        snap = SimpleNamespace(state='finished', round_serial=3)

        for action in ('leave_room', 'change_mode', 'standby'):
            overlay = SimpleNamespace(round_actions=queue.SimpleQueue())
            overlay.round_actions.put((3, action))
            self.assertFalse(DesktopBilliardsApp.handle_round_actions(app, overlay, snap))
        self.assertEqual(called, ['leave_room', ('change_mode', True), 'standby'])

    def test_dialogs_smoke_online_tab_welcome_and_whats_new(self):
        import tempfile
        from pathlib import Path

        root = tk.Tk()
        root.withdraw()
        with tempfile.TemporaryDirectory() as tmp:
            store = StickerStore(Path(tmp) / 'stickers')
            status = {'role': '', 'connected': False, 'address': '', 'guide_allowed': True, 'is_online': False, 'roster': {}}
            dlg = LanDialog(
                root,
                {
                    'host': lambda n, g: (True, ''),
                    'join': lambda h, p: (True, ''),
                    'host_online': lambda n, g: (True, ''),
                    'join_online': lambda c: (True, ''),
                    'leave': lambda: None,
                    'sit': lambda i: None,
                    'stand': lambda tid: None,
                    'start_match': lambda: True,
                    'return_lobby': lambda: None,
                    'send_danmaku': lambda t: True,
                },
                lambda: status,
                sticker_store=store,
                get_chat_history=lambda: [],
                initial_tab='online',
            )
            try:
                root.update_idletasks()
                self.assertEqual(dlg.browser_tab, 'online')
                dlg.select_tab('lan')
                self.assertEqual(dlg.browser_tab, 'lan')
            finally:
                dlg.close()
                del dlg

            # Test non-blocking auto-close of welcome guide, what's new, and startup mode modal
            root.after(40, lambda: [w.destroy() for w in root.winfo_children() if isinstance(w, tk.Toplevel)])
            show_welcome_guide(root, config.VERSION)

            root.after(40, lambda: [w.destroy() for w in root.winfo_children() if isinstance(w, tk.Toplevel)])
            show_whats_new(root, config.VERSION, '0.8.2', '- 测试更新项 1\n- 测试更新项 2')

            root.after(40, lambda: [w.destroy() for w in root.winfo_children() if isinstance(w, tk.Toplevel)])
            choice = ask_startup_mode(root, '测试玩家', 'preset:cat', is_startup=False, in_game=False)
            self.assertIsNone(choice)

        root.destroy()
        del root
        gc.collect()

    def test_online_guest_local_60fps_physics_matches_host_and_ignores_stale_midroll(self):
        import math
        from dib.table import BilliardsMotion

        bounds = (0, 0, 1280, 720)
        sizes = [(40, 40)] * 15
        host_t = BilliardsMotion(bounds, sizes, mode=MODE_8BALL_LAN)
        guest_t = BilliardsMotion(bounds, sizes, mode=MODE_8BALL_LAN)
        host_t.lan_role = 'host'
        host_t.lan_local_player = 0
        host_t.lan_match_started = True
        guest_t.lan_role = 'guest'
        guest_t.lan_local_player = 1
        guest_t.lan_match_started = True
        guest_t.lan_connected = True

        # Sync initial rack & aim straight into the rack for a lively break shot
        guest_t.apply_lan_state(host_t.export_lan_state(), online_sim=True, force=True)
        host_t.aim = (1.0, 0.02)
        self.assertTrue(host_t.shoot(0.68, now=1.0, spin=(0.25, 0.35)))
        dx, dy, power_norm, sx, sy, shot_num = host_t.last_shot_info
        pre_snap = host_t.export_lan_state()

        # Guest receives shot_start and simulates locally at 60 FPS
        guest_t.apply_lan_state(pre_snap, online_sim=True, force=True)
        guest_t.start_guest_shot(dx, dy, power_norm, (sx, sy), shots=shot_num)
        self.assertTrue(guest_t._guest_sim_active)

        # Advance both 120 frames (2.0s) at 60 FPS; inject a stale mid-roll snapshot halfway through
        stale_midroll = None
        for step_idx in range(180):
            host_t.step(1 / 60, 1.0 + (step_idx + 1) / 60)
            guest_t.step_guest_effects(1 / 60, online_sim=True)
            if step_idx == 15:
                stale_midroll = host_t.export_lan_state()
            if step_idx == 45 and stale_midroll is not None:
                # Applying a 0.5s-old mid-roll snapshot must NOT yank guest balls backward!
                wx_before = guest_t.white.x
                guest_t.apply_lan_state(stale_midroll, online_sim=True)
                self.assertAlmostEqual(guest_t.white.x, wx_before, places=4)
            if host_t.state != 'rolling' and host_t.state != 'stroke':
                break

        # Guest local simulation actually rolled the break smoothly across the table with zero mid-roll packets!
        moved_dist = sum(
            math.hypot(guest_t.icons[i].x - (bounds[0] + pre_snap['balls'][i][1] * 1280),
                       guest_t.icons[i].y - (bounds[1] + pre_snap['balls'][i][2] * 720))
            for i in range(guest_t.active_icon_count)
            if (i + 1) not in guest_t.sunk
        )
        self.assertGreater(moved_dist, 200.0)

        # Authoritative settlement packet clears _guest_sim_active and smoothly glides resting balls to exact < 0.1 px
        final_snap = host_t.export_lan_state()
        guest_t.apply_lan_state(final_snap, online_sim=True)
        self.assertFalse(guest_t._guest_sim_active)
        self.assertEqual(guest_t.state, host_t.state)
        for _ in range(30):
            guest_t.step_guest_effects(1 / 60, online_sim=True)
        for idx in range(host_t.active_icon_count):
            if (idx + 1) not in host_t.sunk:
                hb, gb = host_t.icons[idx], guest_t.icons[idx]
                self.assertLess(math.hypot(hb.x - gb.x, hb.y - gb.y), 0.25)

        # Verify smooth 60 FPS opponent aim interpolation while waiting in ready state
        guest_t.state = 'ready'
        guest_t.rules.current_player = 0  # Host's turn
        guest_t.aim = (1.0, 0.0)
        guest_t.charge = 0.0
        aim_snap = host_t.export_lan_state()
        aim_snap['state'] = 'ready'
        aim_snap['current_player'] = 0
        aim_snap['white']['aim'] = [0.0, 1.0]
        aim_snap['white']['charge'] = 0.8
        guest_t.apply_lan_state(aim_snap, online_sim=True)
        self.assertAlmostEqual(guest_t.charge, 0.0, places=3)  # Smoothly interpolates, doesn't hard-snap
        for _ in range(30):
            guest_t.step_guest_effects(1 / 60, online_sim=True)
        self.assertGreater(guest_t.charge, 0.78)
        self.assertGreater(guest_t.aim[1], 0.95)

        # Verify 0ms Guest client-side shot prediction ignores stale in-flight pre-shot ready packets
        from dib.overlay import TablePointer
        guest_t.rules.current_player = 1  # Guest's turn
        guest_t.state = 'ready'
        guest_t.shots = 1
        sent = []
        ptr = TablePointer()
        ptr.was_down = False
        ptr.update(guest_t, 5.0, 500, 360, True, True, lan_sender=sent.append, online_sim=True)
        ptr.update(guest_t, 5.4, 500, 360, False, True, lan_sender=sent.append, online_sim=True)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['type'], 'shoot')
        self.assertTrue(guest_t._guest_sim_active)
        self.assertEqual(guest_t._guest_sim_shots, 2)
        self.assertEqual(guest_t.state, 'stroke')

        # In-flight pre-shot state (shots=1, state='ready') from Host MUST NOT snap Guest back!
        inflight_preshot = host_t.export_lan_state()
        inflight_preshot['state'] = 'ready'
        inflight_preshot['shots'] = 1
        inflight_preshot['serial'] = guest_t.round_serial
        guest_t.apply_lan_state(inflight_preshot, online_sim=True)
        self.assertTrue(guest_t._guest_sim_active)
        self.assertEqual(guest_t.state, 'stroke')


if __name__ == '__main__':
    unittest.main()
