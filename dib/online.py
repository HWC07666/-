"""Zero-dependency cross-network Online 8-ball room relay via lightweight MQTT 3.1.1 over TCP.

Exposes the exact same session interface as :class:`dib.lan.LanSession` (host/guest roles,
seat selection, spectators, avatars, text bubbles, static/GIF stickers, Sanguosha flower/egg
gifts, and coalesced 30-40 Hz game state sync) so two players on completely different networks
can play together using a 6-digit room code.
"""
from __future__ import annotations

import json
import queue
import random
import socket
import struct
import threading
import time
import uuid
from dataclasses import dataclass

from .lan import default_room_name
from .profile import DEFAULT_AVATAR, sanitize_avatar

DEFAULT_ONLINE_RELAYS: tuple[tuple[str, int], ...] = (
    ('broker-cn.emqx.io', 1883),
    ('broker.emqx.io', 1883),
    ('broker.hivemq.com', 1883),
)

TOPIC_PREFIX = 'moyu_billiards_v1/r'
LOBBY_TOPIC_PREFIX = 'moyu_billiards_v1/lobby'
MAX_MQTT_PACKET = 524288  # 512 KB (fits animated GIF stickers comfortably)


@dataclass(frozen=True)
class OnlineRoom:
    """A public cross-network room advertised in the Online Lobby."""
    code: str
    room: str
    host_name: str
    members: int
    started: bool
    guide_allowed: bool
    broker: str = ''


def generate_room_code() -> str:
    """Generate a memorable 6-digit numeric room code."""
    return f'{random.randint(100000, 999999)}'


def normalize_room_code(raw: str) -> str:
    """Extract digits from a user-entered room code and validate 4-10 digits."""
    digits = ''.join(ch for ch in (raw or '').strip() if ch.isdigit())
    if not (4 <= len(digits) <= 10):
        raise ValueError('请输入 6 位数字在线房间号（例如 839421）。')
    return digits


def parse_relay_spec(raw: str) -> list[tuple[str, int]]:
    """Parse optional custom ``host:port`` relay string, falling back to :data:`DEFAULT_ONLINE_RELAYS`."""
    cleaned = (raw or '').strip()
    if not cleaned:
        return list(DEFAULT_ONLINE_RELAYS)
    if ':' in cleaned:
        host, port_s = cleaned.rsplit(':', 1)
        try:
            port = int(port_s)
            if 1 <= port <= 65535 and host.strip():
                return [(host.strip(), port), *DEFAULT_ONLINE_RELAYS]
        except ValueError:
            pass
    return [(cleaned, 1883), *DEFAULT_ONLINE_RELAYS]


# -- Minimal pure-Python MQTT 3.1.1 packet codec ---------------------------
def _encode_remaining_length(length: int) -> bytes:
    out = bytearray()
    while True:
        byte = length % 128
        length //= 128
        if length > 0:
            byte |= 0x80
        out.append(byte)
        if length == 0:
            break
    return bytes(out)


def _encode_utf8(text: str) -> bytes:
    raw = text.encode('utf-8')
    return struct.pack('!H', len(raw)) + raw


def _mqtt_connect_packet(
    client_id: str,
    keepalive: int = 30,
    *,
    will_topic: str = '',
    will_payload: bytes = b'',
    will_retain: bool = False,
) -> bytes:
    flags = 0x02  # Clean Session
    payload = _encode_utf8(client_id)
    if will_topic:
        flags |= 0x04  # Will Flag (QoS 0)
        if will_retain:
            flags |= 0x20  # Will Retain
        payload += _encode_utf8(will_topic) + struct.pack('!H', len(will_payload)) + will_payload
    var_hdr = _encode_utf8('MQTT') + bytes([4, flags]) + struct.pack('!H', keepalive)
    body = var_hdr + payload
    return bytes([0x10]) + _encode_remaining_length(len(body)) + body


def _mqtt_subscribe_packet(packet_id: int, topic: str) -> bytes:
    body = struct.pack('!H', packet_id) + _encode_utf8(topic) + bytes([0x00])
    return bytes([0x82]) + _encode_remaining_length(len(body)) + body


def _mqtt_unsubscribe_packet(packet_id: int, topic: str) -> bytes:
    body = struct.pack('!H', packet_id) + _encode_utf8(topic)
    return bytes([0xA2]) + _encode_remaining_length(len(body)) + body


def _mqtt_publish_packet(topic: str, payload: bytes, *, retain: bool = False) -> bytes:
    body = _encode_utf8(topic) + payload
    hdr = 0x31 if retain else 0x30
    return bytes([hdr]) + _encode_remaining_length(len(body)) + body


def _mqtt_pingreq_packet() -> bytes:
    return b'\xC0\x00'


def _mqtt_disconnect_packet() -> bytes:
    return b'\xE0\x00'


class _MiniMqttClient:
    """Tiny stdlib-only MQTT 3.1.1 QoS-0 client with non-blocking recv parser."""

    def __init__(
        self,
        client_id: str,
        keepalive: int = 30,
        *,
        will_topic: str = '',
        will_payload: bytes = b'',
        will_retain: bool = False,
    ):
        self.client_id = client_id
        self.keepalive = keepalive
        self.will_topic = will_topic
        self.will_payload = will_payload
        self.will_retain = will_retain
        self._sock: socket.socket | None = None
        self._send_lock = threading.Lock()
        self._buf = bytearray()
        self._next_pid = 1
        self.broker: tuple[str, int] | None = None

    def connect(self, relays: list[tuple[str, int]], timeout: float = 4.0) -> tuple[str, int]:
        last_err: Exception | None = None
        for host, port in relays:
            sock = None
            try:
                sock = socket.create_connection((host, port), timeout=timeout)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.settimeout(timeout)
                sock.sendall(_mqtt_connect_packet(
                    self.client_id,
                    self.keepalive,
                    will_topic=self.will_topic,
                    will_payload=self.will_payload,
                    will_retain=self.will_retain,
                ))
                # Read CONNACK (4 bytes: 0x20 0x02 flags rc)
                ack = self._recv_exact(sock, 4)
                if len(ack) < 4 or ack[0] != 0x20 or ack[3] != 0:
                    raise OSError(f'MQTT CONNACK rejected: {ack!r}')
                sock.settimeout(0.05)
                self._sock = sock
                self.broker = (host, port)
                return host, port
            except Exception as exc:
                last_err = exc
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
        raise OSError(f'无法连接在线联机中继服务器：{last_err}')

    @staticmethod
    def _recv_exact(sock: socket.socket, n: int) -> bytes:
        data = bytearray()
        while len(data) < n:
            chunk = sock.recv(n - len(data))
            if not chunk:
                break
            data.extend(chunk)
        return bytes(data)

    def subscribe(self, topic: str):
        pid = self._next_pid
        self._next_pid = (self._next_pid % 65535) + 1
        self._send_raw(_mqtt_subscribe_packet(pid, topic))

    def unsubscribe(self, topic: str):
        pid = self._next_pid
        self._next_pid = (self._next_pid % 65535) + 1
        self._send_raw(_mqtt_unsubscribe_packet(pid, topic))

    def publish(self, topic: str, payload: bytes, *, retain: bool = False) -> bool:
        return self._send_raw(_mqtt_publish_packet(topic, payload, retain=retain))

    def ping(self) -> bool:
        return self._send_raw(_mqtt_pingreq_packet())

    def _send_raw(self, data: bytes) -> bool:
        with self._send_lock:
            sock = self._sock
            if sock is None:
                return False
            try:
                sock.sendall(data)
                return True
            except OSError:
                return False

    def poll_messages(self) -> list[tuple[str, bytes]]:
        """Read available bytes from socket and return decoded ``[(topic, payload), ...]``.

        Raises ``EOFError`` on clean remote close and ``OSError`` on fatal socket error.
        """
        sock = self._sock
        if sock is None:
            raise EOFError('socket closed')
        try:
            chunk = sock.recv(65536)
            if not chunk:
                raise EOFError('broker closed connection')
            self._buf.extend(chunk)
        except socket.timeout:
            pass

        messages: list[tuple[str, bytes]] = []
        buf = self._buf
        while len(buf) >= 2:
            pkt_type = buf[0] >> 4
            flags = buf[0] & 0x0F
            # Decode variable-length Remaining Length
            mul = 1
            rem_len = 0
            idx = 1
            complete_len = False
            while idx < len(buf) and idx <= 4:
                b = buf[idx]
                rem_len += (b & 0x7F) * mul
                idx += 1
                if (b & 0x80) == 0:
                    complete_len = True
                    break
                mul *= 128
            if not complete_len:
                if len(buf) > 5:
                    raise OSError('malformed MQTT remaining length')
                break
            if rem_len > MAX_MQTT_PACKET:
                raise OSError('MQTT packet exceeds safety limit')
            total = idx + rem_len
            if len(buf) < total:
                break
            body = bytes(buf[idx:total])
            del buf[:total]
            if pkt_type == 3:  # PUBLISH
                if len(body) >= 2:
                    tlen = struct.unpack('!H', body[:2])[0]
                    t_end = 2 + tlen
                    if t_end <= len(body):
                        topic = body[2:t_end].decode('utf-8', errors='replace')
                        qos = (flags >> 1) & 0x03
                        p_start = t_end + (2 if qos > 0 else 0)
                        if p_start <= len(body):
                            messages.append((topic, body[p_start:]))
        return messages

    def close(self):
        with self._send_lock:
            sock = self._sock
            self._sock = None
        if sock is not None:
            try:
                sock.sendall(_mqtt_disconnect_packet())
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass


class OnlineSession:
    """Cross-network Host/Guest session matching :class:`dib.lan.LanSession`'s exact API."""

    is_online = True

    def __init__(
        self,
        role: str,
        *,
        room: str = '',
        room_code: str = '',
        nickname: str = '',
        avatar: str = DEFAULT_AVATAR,
        guide_allowed: bool = True,
        is_private: bool = False,
        relay_spec: str = '',
    ):
        self.role = role  # 'host' or 'guest'
        self.nickname = (nickname or '').strip()[:16] or ('房主' if role == 'host' else '玩家')
        self.avatar = sanitize_avatar(avatar)
        self.peer_name = '客队' if role == 'host' else '房主'
        self.room = room or default_room_name()
        self.room_code = room_code or (generate_room_code() if role == 'host' else '')
        self.guide_allowed = bool(guide_allowed)
        self.is_private = bool(is_private)
        self.relay_spec = relay_spec
        self.host_id = uuid.uuid4().hex[:10]
        self.client_id = 'host' if role == 'host' else uuid.uuid4().hex[:8]
        self.local_ip = ''
        self.port = 1883
        self.peer_address: tuple[str, int] | None = None
        self.broker_label: str = ''

        self.inbox: queue.SimpleQueue = queue.SimpleQueue()
        self._out_cond = threading.Condition()
        self._out_reliable: list[bytes] = []
        self._out_latest: dict[str, bytes] = {}
        self._state_lock = threading.Lock()
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._welcomed = threading.Event()

        self._mqtt: _MiniMqttClient | None = None
        self._members: dict[str, str] = {'host': self.nickname} if role == 'host' else {}
        self._avatars: dict[str, str] = {'host': self.avatar} if role == 'host' else {}
        self._last_seen: dict[str, float] = {}
        self._seats: list[str | None] = ['host', None] if role == 'host' else [None, None]
        self._match_started: bool = False
        self._threads: list[threading.Thread] = []
        self.disconnect_reason: str = ''
        self._peer_chat_v2: bool = False
        self._seen_chat_ids: list[str] = []
        self._seen_chat_set: set[str] = set()
        self._recent_self_chat: list[tuple[str, float]] = []

    @property
    def _topic_c2h(self) -> str:
        return f'{TOPIC_PREFIX}/{self.room_code}/c2h'

    @property
    def _topic_h2c(self) -> str:
        return f'{TOPIC_PREFIX}/{self.room_code}/h2c'

    @property
    def _topic_chat(self) -> str:
        return f'{TOPIC_PREFIX}/{self.room_code}/chat'

    @property
    def _topic_lobby(self) -> str:
        return f'{LOBBY_TOPIC_PREFIX}/{self.room_code}'

    def _remember_chat_id(self, msg_id: str) -> bool:
        """Return True if ``msg_id`` has not been seen before (dedup for 0ms local echo + direct chat)."""
        if not msg_id:
            return True
        with self._state_lock:
            if msg_id in self._seen_chat_set:
                return False
            self._seen_chat_set.add(msg_id)
            self._seen_chat_ids.append(msg_id)
            if len(self._seen_chat_ids) > 256:
                old = self._seen_chat_ids.pop(0)
                self._seen_chat_set.discard(old)
        return True

    def _record_local_chat_fp(self, fp: str):
        now = time.monotonic()
        with self._state_lock:
            self._recent_self_chat = [(k, t) for k, t in self._recent_self_chat if now - t < 8.0]
            self._recent_self_chat.append((fp, now))

    def _consume_local_chat_fp(self, fp: str) -> bool:
        now = time.monotonic()
        with self._state_lock:
            self._recent_self_chat = [(k, t) for k, t in self._recent_self_chat if now - t < 8.0]
            for i, (k, _) in enumerate(self._recent_self_chat):
                if k == fp:
                    self._recent_self_chat.pop(i)
                    return True
        return False

    def _local_sender_meta(self) -> tuple[str, str, int | None, bool]:
        with self._state_lock:
            cid = self.client_id
            sender = self._members.get(cid, self.nickname)
            avatar = self._avatars.get(cid, self.avatar)
            seat = 0 if cid == self._seats[0] else (1 if cid == self._seats[1] else None)
            is_spectator = seat is None
        return sender, avatar, seat, is_spectator

    @property
    def connected(self) -> bool:
        if self._stop.is_set() or self._mqtt is None:
            return False
        if self.role == 'host':
            with self._state_lock:
                return len(self._members) > 1
        return self._connected.is_set()

    @property
    def address_text(self) -> str:
        return self.room_code

    def room_snapshot(self) -> dict:
        with self._state_lock:
            members = [
                {'id': cid, 'name': name, 'avatar': self._avatars.get(cid, DEFAULT_AVATAR)}
                for cid, name in self._members.items()
            ]
            seats = list(self._seats)
            started = self._match_started
            my_id = self.client_id
            guide = self.guide_allowed
            room = self.room
        return {
            'room': room,
            'room_code': self.room_code,
            'is_online': True,
            'is_private': self.is_private,
            'guide_allowed': guide,
            'match_started': started,
            'seats': seats,
            'members': members,
            'my_id': my_id,
        }

    def _room_update_msg(self) -> dict:
        snap = self.room_snapshot()
        return {
            'type': 'room_update',
            'room': snap['room'],
            'is_private': snap['is_private'],
            'guide_allowed': snap['guide_allowed'],
            'match_started': snap['match_started'],
            'seats': snap['seats'],
            'members': snap['members'],
        }

    def _publish_lobby_ad(self, *, clear: bool = False):
        """Advertise (or withdraw) this public online room via MQTT retained message."""
        if self.role != 'host' or self.is_private:
            return
        mqtt = self._mqtt
        if mqtt is None or not self.room_code:
            return
        if clear:
            mqtt.publish(self._topic_lobby, b'', retain=True)
            return
        with self._state_lock:
            payload = {
                'code': self.room_code,
                'room': self.room[:32],
                'host_name': self.nickname[:16],
                'members': len(self._members),
                'started': self._match_started,
                'guide_allowed': self.guide_allowed,
                'ts': int(time.time()),
            }
        raw = json.dumps(payload, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
        mqtt.publish(self._topic_lobby, raw, retain=True)

    # -- public controls (identical to LanSession) -------------------------
    def set_profile(self, name: str | None = None, avatar: str | None = None):
        cleaned = (name or '').strip()[:16] if name is not None else self.nickname
        if cleaned:
            self.nickname = cleaned
        if avatar is not None:
            self.avatar = sanitize_avatar(avatar)
        if self.role == 'host':
            with self._state_lock:
                self._members['host'] = self.nickname
                self._avatars['host'] = self.avatar
            msg = self._room_update_msg()
            self.send(msg)
            self.inbox.put(msg)
            self._publish_lobby_ad()
        else:
            self.send({'type': 'profile', 'name': self.nickname, 'avatar': self.avatar})

    def set_nickname(self, name: str):
        self.set_profile(name=name)

    def request_sit(self, seat_index: int, target_id: str | None = None):
        if seat_index not in (0, 1):
            return
        if self.role == 'host':
            self._apply_sit(target_id or 'host', seat_index)
        else:
            self.send({'type': 'sit', 'seat': seat_index})

    def request_stand(self, target_id: str | None = None):
        if self.role == 'host':
            self._apply_stand(target_id or 'host')
        else:
            self.send({'type': 'stand'})

    def request_start_match(self) -> bool:
        if self.role != 'host':
            return False
        with self._state_lock:
            if not (self._seats[0] and self._seats[1]):
                return False
            self._match_started = True
        msg = self._room_update_msg()
        self.send(msg)
        self.inbox.put(msg)
        self.inbox.put({'type': '_start_match'})
        self._publish_lobby_ad()
        return True

    def request_return_lobby(self):
        if self.role != 'host':
            return
        with self._state_lock:
            self._match_started = False
        msg = self._room_update_msg()
        self.send(msg)
        self.inbox.put(msg)
        self.inbox.put({'type': '_return_lobby'})
        self._publish_lobby_ad()

    def send_danmaku(self, text: str) -> bool:
        cleaned = ' '.join((text or '').splitlines()).strip()[:60]
        if not cleaned:
            return False
        if self.role == 'host':
            self._dispatch_danmaku('host', cleaned)
            return True
        if not self._connected.is_set() or self._mqtt is None:
            return False
        msg_id = uuid.uuid4().hex[:10]
        sender, avatar, seat, is_spectator = self._local_sender_meta()
        local_msg = {
            'type': 'danmaku', 'msg_id': msg_id, 'sender_id': self.client_id, 'sender': sender,
            'avatar': avatar, 'seat': seat, 'text': cleaned, 'spectator': is_spectator,
        }
        self._remember_chat_id(msg_id)
        # 0ms optimistic local echo so Guest never waits on internet round-trip to see their own chat!
        self.inbox.put(local_msg)
        if self._peer_chat_v2:
            return self._enqueue_publish(local_msg, topic=self._topic_chat)
        self._record_local_chat_fp(f'd:{cleaned}')
        return self.send({'type': 'danmaku', 'text': cleaned, 'msg_id': msg_id})

    def send_sticker(self, sticker_id: str, fmt: str, b64: str) -> bool:
        if not sticker_id or not b64 or len(b64) > 400000:
            return False
        if self.role == 'host':
            self._dispatch_sticker('host', sticker_id, fmt, b64)
            return True
        if not self._connected.is_set() or self._mqtt is None:
            return False
        msg_id = uuid.uuid4().hex[:10]
        sender, avatar, seat, is_spectator = self._local_sender_meta()
        local_msg = {
            'type': 'sticker', 'msg_id': msg_id, 'sender_id': self.client_id, 'sender': sender,
            'avatar': avatar, 'seat': seat, 'spectator': is_spectator,
            'sticker_id': str(sticker_id)[:32], 'fmt': str(fmt or 'png')[:8], 'b64': str(b64),
        }
        self._remember_chat_id(msg_id)
        self.inbox.put(local_msg)
        if self._peer_chat_v2:
            return self._enqueue_publish(local_msg, topic=self._topic_chat)
        self._record_local_chat_fp(f's:{str(sticker_id)[:32]}')
        return self.send({'type': 'sticker', 'sticker_id': sticker_id, 'fmt': fmt, 'b64': b64, 'msg_id': msg_id})

    def send_gift(self, target_seat: int, gift: str) -> bool:
        if target_seat not in (0, 1) or gift not in ('flower', 'egg'):
            return False
        if self.role == 'host':
            self._dispatch_gift('host', int(target_seat), gift)
            return True
        if not self._connected.is_set() or self._mqtt is None:
            return False
        msg_id = uuid.uuid4().hex[:10]
        sender, avatar, _, _ = self._local_sender_meta()
        with self._state_lock:
            target_cid = self._seats[int(target_seat)]
            target_name = self._members.get(target_cid, f'{int(target_seat) + 1}号位') if target_cid else f'{int(target_seat) + 1}号位'
        local_msg = {
            'type': 'gift', 'msg_id': msg_id, 'sender_id': self.client_id, 'sender': sender,
            'avatar': avatar, 'target_seat': int(target_seat), 'target_name': target_name, 'gift': gift,
        }
        self._remember_chat_id(msg_id)
        self.inbox.put(local_msg)
        if self._peer_chat_v2:
            return self._enqueue_publish(local_msg, topic=self._topic_chat)
        self._record_local_chat_fp(f'g:{int(target_seat)}:{gift}')
        return self.send({'type': 'gift', 'target_seat': int(target_seat), 'gift': gift, 'msg_id': msg_id})

    # -- startup -----------------------------------------------------------
    def start_host(self):
        if not self.room_code:
            self.room_code = generate_room_code()
        mqtt = _MiniMqttClient(
            f'moyu-h-{self.host_id}-{uuid.uuid4().hex[:4]}',
            will_topic='' if self.is_private else self._topic_lobby,
            will_payload=b'',
            will_retain=True,
        )
        broker = mqtt.connect(parse_relay_spec(self.relay_spec))
        mqtt.subscribe(self._topic_c2h)
        mqtt.subscribe(self._topic_chat)
        self._mqtt = mqtt
        self.broker_label = f'{broker[0]}:{broker[1]}'
        self._publish_lobby_ad()
        self._start_loops()

    def connect_guest(self, room_code: str, timeout: float = 5.0):
        self.room_code = normalize_room_code(room_code)
        mqtt = _MiniMqttClient(f'moyu-g-{self.client_id}-{uuid.uuid4().hex[:4]}')
        broker = mqtt.connect(parse_relay_spec(self.relay_spec), timeout=min(4.0, timeout))
        mqtt.subscribe(self._topic_h2c)
        mqtt.subscribe(self._topic_chat)
        self._mqtt = mqtt
        self.broker_label = f'{broker[0]}:{broker[1]}'
        self._connected.set()
        self._start_loops()

        # Send hello and retry once after 1.5s while waiting for host welcome
        hello = {'type': 'hello', 'name': self.nickname, 'avatar': self.avatar}
        self._enqueue_publish(hello)
        if not self._welcomed.wait(min(2.0, timeout * 0.45)):
            self._enqueue_publish(hello)
            if not self._welcomed.wait(max(1.5, timeout - 2.0)):
                self.close()
                raise OSError(f'未找到在线房间 {self.room_code}，请确认房主已创建在线房间且 6 位房间号正确。')

    def _start_loops(self):
        t_recv = threading.Thread(target=self._recv_loop, name='Moyu-Online-Recv', daemon=True)
        t_write = threading.Thread(target=self._writer_loop, name='Moyu-Online-Write', daemon=True)
        self._threads = [t_recv, t_write]
        t_recv.start()
        t_write.start()

    # -- internal room state helpers ---------------------------------------
    def _apply_sit(self, cid: str, seat_index: int):
        changed = False
        with self._state_lock:
            if cid not in self._members or self._match_started:
                return
            other = 1 - seat_index
            if self._seats[seat_index] is None:
                if self._seats[other] == cid:
                    self._seats[other] = None
                self._seats[seat_index] = cid
                changed = True
        if changed:
            msg = self._room_update_msg()
            self.send(msg)
            self.inbox.put(msg)

    def _apply_stand(self, cid: str):
        changed = False
        with self._state_lock:
            if self._match_started:
                return
            for i in (0, 1):
                if self._seats[i] == cid:
                    self._seats[i] = None
                    changed = True
        if changed:
            msg = self._room_update_msg()
            self.send(msg)
            self.inbox.put(msg)

    def _dispatch_danmaku(self, sender_id: str, text: str, *, msg_id: str = ''):
        with self._state_lock:
            sender = self._members.get(sender_id, '玩家')
            avatar = self._avatars.get(sender_id, DEFAULT_AVATAR)
            seat = 0 if sender_id == self._seats[0] else (1 if sender_id == self._seats[1] else None)
            is_spectator = seat is None
        mid = msg_id or uuid.uuid4().hex[:10]
        self._remember_chat_id(mid)
        msg = {
            'type': 'danmaku', 'msg_id': mid, 'sender_id': sender_id, 'sender': sender,
            'avatar': avatar, 'seat': seat, 'text': text[:60], 'spectator': is_spectator,
        }
        self.send(msg)
        self.inbox.put(msg)

    def _dispatch_sticker(self, sender_id: str, sticker_id: str, fmt: str, b64: str, *, msg_id: str = ''):
        with self._state_lock:
            sender = self._members.get(sender_id, '玩家')
            avatar = self._avatars.get(sender_id, DEFAULT_AVATAR)
            seat = 0 if sender_id == self._seats[0] else (1 if sender_id == self._seats[1] else None)
            is_spectator = seat is None
        mid = msg_id or uuid.uuid4().hex[:10]
        self._remember_chat_id(mid)
        msg = {
            'type': 'sticker', 'msg_id': mid, 'sender_id': sender_id, 'sender': sender,
            'avatar': avatar, 'seat': seat, 'spectator': is_spectator,
            'sticker_id': str(sticker_id)[:32], 'fmt': str(fmt or 'png')[:8], 'b64': str(b64),
        }
        self.send(msg)
        self.inbox.put(msg)

    def _dispatch_gift(self, sender_id: str, target_seat: int, gift: str, *, msg_id: str = ''):
        if target_seat not in (0, 1) or gift not in ('flower', 'egg'):
            return
        with self._state_lock:
            sender = self._members.get(sender_id, '玩家')
            avatar = self._avatars.get(sender_id, DEFAULT_AVATAR)
            target_cid = self._seats[target_seat]
            target_name = self._members.get(target_cid, f'{target_seat + 1}号位') if target_cid else f'{target_seat + 1}号位'
        mid = msg_id or uuid.uuid4().hex[:10]
        self._remember_chat_id(mid)
        msg = {
            'type': 'gift', 'msg_id': mid, 'sender_id': sender_id, 'sender': sender,
            'avatar': avatar, 'target_seat': int(target_seat),
            'target_name': target_name, 'gift': gift,
        }
        self.send(msg)
        self.inbox.put(msg)

    def _try_reconnect(self) -> bool:
        """Silently reconnect to the same MQTT broker up to 3 times on transient public-broker resets."""
        old = self._mqtt
        target = [old.broker] if (old is not None and old.broker is not None) else parse_relay_spec(self.relay_spec)
        if old is not None:
            old.close()
        for attempt in range(3):
            if self._stop.is_set():
                return False
            if attempt > 0 and self._stop.wait(0.8):
                return False
            client_id = (
                f'moyu-h-{self.host_id}-{uuid.uuid4().hex[:4]}'
                if self.role == 'host'
                else f'moyu-g-{self.client_id}-{uuid.uuid4().hex[:4]}'
            )
            mqtt = _MiniMqttClient(
                client_id,
                will_topic='' if (self.role != 'host' or self.is_private) else self._topic_lobby,
                will_payload=b'',
                will_retain=True,
            )
            try:
                mqtt.connect(target, timeout=3.5)
                if self.role == 'host':
                    mqtt.subscribe(self._topic_c2h)
                else:
                    mqtt.subscribe(self._topic_h2c)
                mqtt.subscribe(self._topic_chat)
                self._mqtt = mqtt
                if self.role == 'host':
                    self._publish_lobby_ad()
                else:
                    self._enqueue_publish({'type': 'hb'})
                return True
            except OSError:
                mqtt.close()
        return False

    def _handle_direct_chat_message(self, msg: dict):
        """Process a 1-hop direct chat/sticker/gift packet from ``_topic_chat`` with deduplication."""
        kind = msg.get('type')
        if kind not in ('danmaku', 'sticker', 'gift'):
            return
        mid = str(msg.get('msg_id') or '')
        if not self._remember_chat_id(mid):
            return
        cid = str(msg.get('sender_id') or msg.get('_from') or '')
        if self.role == 'host' and cid and cid != 'host':
            with self._state_lock:
                if cid in self._members:
                    self._last_seen[cid] = time.monotonic()
        self.inbox.put(msg)

    # -- message loops -----------------------------------------------------
    def _recv_loop(self):
        last_ping = time.monotonic()
        last_hb = time.monotonic()
        last_ad = time.monotonic()
        try:
            while not self._stop.is_set() and self._mqtt is not None:
                now = time.monotonic()
                if now - last_ping >= 14.0:
                    if not self._mqtt.ping():
                        if not self._try_reconnect():
                            break
                    last_ping = now
                if self.role == 'guest' and now - last_hb >= 6.0:
                    self._enqueue_publish({'type': 'hb'})
                    last_hb = now
                elif self.role == 'host' and now - last_hb >= 5.0:
                    self._prune_stale_guests(now)
                    last_hb = now
                if self.role == 'host' and not self.is_private and now - last_ad >= 20.0:
                    self._publish_lobby_ad()
                    last_ad = now

                try:
                    packets = self._mqtt.poll_messages()
                except (EOFError, OSError):
                    if not self._stop.is_set() and self._try_reconnect():
                        last_ping = time.monotonic()
                        continue
                    break
                for topic, payload in packets:
                    try:
                        msg = json.loads(payload.decode('utf-8'))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if topic == self._topic_chat:
                        self._handle_direct_chat_message(msg)
                        continue
                    if self.role == 'host':
                        cid = str(msg.get('_from') or '')
                        if cid and cid != 'host':
                            self._handle_host_message(cid, msg)
                    else:
                        self._handle_guest_message(msg)
        finally:
            if not self._stop.is_set() and self.role == 'guest':
                self._connected.clear()
                if not self.disconnect_reason:
                    self.disconnect_reason = '与在线房间的连接已断开'
                self.inbox.put({'type': '_disconnected', 'reason': self.disconnect_reason})

    def _prune_stale_guests(self, now: float):
        stale = []
        with self._state_lock:
            for cid, ts in list(self._last_seen.items()):
                if now - ts > 24.0:
                    stale.append(cid)
        for cid in stale:
            self._drop_guest(cid)

    def _drop_guest(self, cid: str):
        was_seated = False
        with self._state_lock:
            if cid not in self._members:
                return
            dropped_name = self._members.pop(cid, '成员')
            self._avatars.pop(cid, None)
            self._last_seen.pop(cid, None)
            for i in (0, 1):
                if self._seats[i] == cid:
                    self._seats[i] = None
                    was_seated = True
            if was_seated and self._match_started:
                self._match_started = False
        roster = self._room_update_msg()
        self.send(roster)
        self.inbox.put(roster)
        self._publish_lobby_ad()
        self.inbox.put({'type': '_peer_left', 'client_id': cid, 'name': dropped_name, 'was_seated': was_seated})

    def _handle_host_message(self, cid: str, msg: dict):
        kind = msg.get('type')
        now = time.monotonic()
        with self._state_lock:
            if cid in self._members:
                self._last_seen[cid] = now
        if kind == 'hb':
            return
        if kind == 'bye':
            self._drop_guest(cid)
            return
        if kind == 'hello':
            guest_name = str(msg.get('name') or '玩家').strip()[:16] or '玩家'
            guest_avatar = sanitize_avatar(msg.get('avatar'))
            is_new = False
            with self._state_lock:
                is_new = cid not in self._members
                self._members[cid] = guest_name
                self._avatars[cid] = guest_avatar
                self._last_seen[cid] = now
                self.peer_name = guest_name
                if not self._match_started and self._seats[1] is None and cid not in self._seats:
                    self._seats[1] = cid
            self._enqueue_publish({
                'type': 'welcome',
                'target_id': cid,
                'client_id': cid,
                'room': self.room,
                'guide_allowed': self.guide_allowed,
                'host_name': self.nickname,
                'chat_v': 2,
            })
            roster = self._room_update_msg()
            self._enqueue_publish(roster)
            self.inbox.put(roster)
            self._publish_lobby_ad()
            if is_new:
                self.inbox.put({'type': '_connected', 'addr': (self.room_code, 0),
                                'client_id': cid, 'peer_name': guest_name})
            return
        if kind == 'profile':
            new_name = str(msg.get('name') or '').strip()[:16]
            has_av = 'avatar' in msg and msg.get('avatar') is not None
            changed = False
            with self._state_lock:
                if cid in self._members:
                    if new_name:
                        self._members[cid] = new_name
                        changed = True
                    if has_av:
                        self._avatars[cid] = sanitize_avatar(msg.get('avatar'))
                        changed = True
            if changed:
                roster = self._room_update_msg()
                self.send(roster)
                self.inbox.put(roster)
            return
        if kind == 'sit':
            if msg.get('seat') in (0, 1):
                self._apply_sit(cid, int(msg['seat']))
            return
        if kind == 'stand':
            self._apply_stand(cid)
            return
        if kind == 'danmaku':
            text = ' '.join(str(msg.get('text') or '').splitlines()).strip()[:60]
            if text:
                self._dispatch_danmaku(cid, text, msg_id=str(msg.get('msg_id') or ''))
            return
        if kind == 'sticker':
            sid = str(msg.get('sticker_id') or '').strip()[:32]
            fmt = str(msg.get('fmt') or 'png').strip()[:8]
            b64 = str(msg.get('b64') or '')
            if sid and b64 and len(b64) <= 400000:
                self._dispatch_sticker(cid, sid, fmt, b64, msg_id=str(msg.get('msg_id') or ''))
            return
        if kind == 'gift':
            if msg.get('target_seat') in (0, 1) and msg.get('gift') in ('flower', 'egg'):
                self._dispatch_gift(cid, int(msg['target_seat']), str(msg['gift']), msg_id=str(msg.get('msg_id') or ''))
            return
        tagged = dict(msg)
        tagged['_from'] = cid
        self.inbox.put(tagged)

    def _handle_guest_message(self, msg: dict):
        kind = msg.get('type')
        if kind == 'welcome':
            target = msg.get('target_id')
            if target and target != self.client_id:
                return
            self.guide_allowed = bool(msg.get('guide_allowed', True))
            if msg.get('room'):
                self.room = str(msg['room'])
            if msg.get('host_name'):
                self.peer_name = str(msg['host_name']).strip()[:16] or self.peer_name
            if int(msg.get('chat_v') or 0) >= 2:
                self._peer_chat_v2 = True
            self._welcomed.set()
            self.inbox.put(msg)
            return
        if kind == 'room_update':
            with self._state_lock:
                if msg.get('room'):
                    self.room = str(msg['room'])
                if 'is_private' in msg:
                    self.is_private = bool(msg.get('is_private'))
                self.guide_allowed = bool(msg.get('guide_allowed', self.guide_allowed))
                self._match_started = bool(msg.get('match_started', False))
                seats = msg.get('seats')
                if isinstance(seats, list) and len(seats) == 2:
                    self._seats = [seats[0], seats[1]]
                members = msg.get('members')
                if isinstance(members, list):
                    self._members = {
                        str(m['id']): str(m['name'])
                        for m in members if isinstance(m, dict) and 'id' in m
                    }
                    self._avatars = {
                        str(m['id']): sanitize_avatar(m.get('avatar'))
                        for m in members if isinstance(m, dict) and 'id' in m
                    }
            self.inbox.put(msg)
            return
        if kind == 'bye':
            self.disconnect_reason = '房主已关闭在线房间'
            self._connected.clear()
            self.inbox.put({'type': '_disconnected', 'reason': self.disconnect_reason})
            return
        if kind in ('danmaku', 'sticker', 'gift'):
            mid = str(msg.get('msg_id') or '')
            if mid and not self._remember_chat_id(mid):
                return
            if msg.get('sender_id') == self.client_id:
                fp = (
                    f'd:{msg.get("text", "")}' if kind == 'danmaku'
                    else f's:{msg.get("sticker_id", "")}' if kind == 'sticker'
                    else f'g:{msg.get("target_seat", "")}:{msg.get("gift", "")}'
                )
                if self._consume_local_chat_fp(fp):
                    return
        self.inbox.put(msg)

    # -- outbound queue (instant reliable delivery + throttled state/aim) --
    def _writer_loop(self):
        last_high_freq = 0.0
        while not self._stop.is_set():
            reliable: list[tuple[str, bytes]] = []
            latest: list[tuple[str, bytes]] = []
            with self._out_cond:
                while not self._stop.is_set() and not self._out_reliable and not self._out_latest:
                    self._out_cond.wait(0.2)
                if self._stop.is_set():
                    break
                if self._out_reliable:
                    reliable.extend(self._out_reliable)
                    self._out_reliable.clear()
                now = time.monotonic()
                if self._out_latest and now - last_high_freq >= (1 / 12):
                    latest.extend(self._out_latest.values())
                    self._out_latest.clear()
                    last_high_freq = now
                elif not reliable and self._out_latest:
                    # Wait on condition so urgent reliable chat/shoot wakes immediately (<0.1ms)!
                    wait_s = max(0.002, (1 / 12) - (now - last_high_freq))
                    self._out_cond.wait(wait_s)
                    continue
            mqtt = self._mqtt
            if mqtt is None:
                continue
            for topic, payload in reliable:
                mqtt.publish(topic, payload)
            for topic, payload in latest:
                mqtt.publish(topic, payload)

    def _enqueue_publish(self, message: dict, *, topic: str | None = None) -> bool:
        if self._stop.is_set() or self._mqtt is None:
            return False
        tagged = dict(message)
        force_reliable = bool(tagged.pop('_reliable', False))
        if self.role == 'guest':
            tagged['_from'] = self.client_id
        data = json.dumps(tagged, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
        kind = tagged.get('type')
        dest_topic = topic or (self._topic_h2c if self.role == 'host' else self._topic_c2h)
        with self._out_cond:
            if not force_reliable and kind in ('state', 'aim', 'aim_sync'):
                self._out_latest[kind] = (dest_topic, data)
            else:
                if len(self._out_reliable) > 128:
                    self._out_reliable = self._out_reliable[-64:]
                self._out_reliable.append((dest_topic, data))
            self._out_cond.notify()
        return True

    def send(self, message: dict) -> bool:
        if self._stop.is_set() or self._mqtt is None:
            return False
        if self.role == 'guest' and not self._connected.is_set():
            return False
        if self.role == 'host' and not self.connected and message.get('type') in ('state', 'aim'):
            return False
        return self._enqueue_publish(message)

    def drain(self) -> list[dict]:
        items = []
        while True:
            try:
                items.append(self.inbox.get_nowait())
            except queue.Empty:
                return items

    def close(self):
        if self._stop.is_set():
            return
        try:
            if self._mqtt is not None:
                if self.role == 'host' and not self.is_private:
                    self._publish_lobby_ad(clear=True)
                topic = self._topic_h2c if self.role == 'host' else self._topic_c2h
                bye = {'type': 'bye'} if self.role == 'host' else {'type': 'bye', '_from': self.client_id}
                self._mqtt.publish(topic, json.dumps(bye, separators=(',', ':')).encode('utf-8'))
        except Exception:
            pass
        self._stop.set()
        self._connected.clear()
        with self._out_cond:
            self._out_reliable.clear()
            self._out_latest.clear()
            self._out_cond.notify_all()
        if self._mqtt is not None:
            self._mqtt.close()
            self._mqtt = None
        for t in self._threads:
            if t.is_alive() and t is not threading.current_thread():
                t.join(0.6)
        self._threads.clear()


class OnlineScanner:
    """Live browser for public cross-network Online rooms via MQTT retained lobby topics."""

    def __init__(self, relay_spec: str = ''):
        self.relay_spec = relay_spec
        self._lock = threading.Lock()
        self._rooms: dict[str, tuple[OnlineRoom, float]] = {}
        self._stop = threading.Event()
        self._rescan = threading.Event()
        self._scanning = False
        self._last_error = ''
        self._broker_label = ''
        self._mqtt: _MiniMqttClient | None = None
        self._thread: threading.Thread | None = None

    @property
    def scanning(self) -> bool:
        with self._lock:
            return self._scanning

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    def start(self):
        """No-op until :meth:`scan_now` is called so LAN-only users don't open internet sockets."""
        return

    def scan_now(self):
        if self._stop.is_set():
            return
        with self._lock:
            self._scanning = True
            self._last_error = ''
        self._rescan.set()
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, name='Moyu-Online-LobbyScan', daemon=True)
            self._thread.start()

    def _loop(self):
        lobby_filter = f'{LOBBY_TOPIC_PREFIX}/+'
        last_ping = 0.0
        scan_until = 0.0
        while not self._stop.is_set():
            # Connect lazily if not currently connected
            mqtt = self._mqtt
            if mqtt is None:
                if not self._rescan.wait(0.25):
                    continue
                if self._stop.is_set():
                    break
                self._rescan.clear()
                mqtt = _MiniMqttClient(f'moyu-scan-{uuid.uuid4().hex[:8]}')
                try:
                    broker = mqtt.connect(parse_relay_spec(self.relay_spec), timeout=4.0)
                    if self._stop.is_set():
                        mqtt.close()
                        break
                    mqtt.subscribe(lobby_filter)
                    self._mqtt = mqtt
                    with self._lock:
                        self._broker_label = f'{broker[0]}:{broker[1]}'
                        self._last_error = ''
                    last_ping = time.monotonic()
                    scan_until = last_ping + 0.9
                except OSError as exc:
                    mqtt.close()
                    with self._lock:
                        self._scanning = False
                        self._last_error = str(exc)
                    continue

            now = time.monotonic()
            if self._rescan.is_set():
                self._rescan.clear()
                try:
                    # Re-subscribing forces the MQTT broker to replay all retained lobby rooms
                    mqtt.unsubscribe(lobby_filter)
                    mqtt.subscribe(lobby_filter)
                    scan_until = now + 0.8
                except OSError:
                    mqtt.close()
                    if self._mqtt is mqtt:
                        self._mqtt = None
                    continue

            if now - last_ping >= 14.0:
                if not mqtt.ping():
                    mqtt.close()
                    if self._mqtt is mqtt:
                        self._mqtt = None
                    continue
                last_ping = now

            try:
                packets = mqtt.poll_messages()
            except (EOFError, OSError):
                mqtt.close()
                if self._mqtt is mqtt:
                    self._mqtt = None
                with self._lock:
                    self._scanning = False
                continue

            prefix = f'{LOBBY_TOPIC_PREFIX}/'
            now_mono = time.monotonic()
            now_wall = time.time()
            for topic, payload in packets:
                if not topic.startswith(prefix):
                    continue
                code = topic[len(prefix):].strip()
                if not code or '/' in code or not code.isdigit():
                    continue
                if not payload:
                    with self._lock:
                        self._rooms.pop(code, None)
                    continue
                try:
                    info = json.loads(payload.decode('utf-8'))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(info, dict):
                    continue
                ts = info.get('ts')
                if isinstance(ts, (int, float)) and abs(now_wall - float(ts)) > 120.0:
                    # Stale zombie retained entry from a crashed host
                    with self._lock:
                        self._rooms.pop(code, None)
                    continue
                room = OnlineRoom(
                    code=str(info.get('code') or code),
                    room=str(info.get('room') or f'在线房间 {code}')[:32],
                    host_name=str(info.get('host_name') or '房主')[:16],
                    members=max(1, int(info.get('members') or 1)),
                    started=bool(info.get('started', False)),
                    guide_allowed=bool(info.get('guide_allowed', True)),
                    broker=self._broker_label,
                )
                with self._lock:
                    self._rooms[code] = (room, now_mono)

            if scan_until and now_mono >= scan_until:
                scan_until = 0.0
                with self._lock:
                    self._scanning = False

    def rooms(self) -> list[OnlineRoom]:
        cutoff = time.monotonic() - 95.0
        with self._lock:
            fresh = {code: item for code, item in self._rooms.items() if item[1] >= cutoff}
            self._rooms = fresh
            result = [item[0] for item in fresh.values()]
        result.sort(key=lambda r: (r.started, -r.members, r.room, r.code))
        return result

    def close(self):
        self._stop.set()
        self._rescan.set()
        mqtt = self._mqtt
        self._mqtt = None
        if mqtt is not None:
            mqtt.close()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(0.6)
        self._thread = None
