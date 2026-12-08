"""Zero-dependency LAN discovery (multi-NIC UDP + TCP subnet probe) and Host/Guest TCP sync."""
from __future__ import annotations

import ctypes
import ipaddress
import json
import os
import queue
import socket
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes as W
from dataclasses import dataclass

from .profile import DEFAULT_AVATAR, sanitize_avatar

DEFAULT_GAME_PORT = 24888
DISCOVERY_PORT = 24889
DISCOVERY_MAGIC = 'DIB_LAN_V1'
QUERY_MAGIC = 'DIB_LAN_QUERY_V1'
MAX_LINE_BYTES = 524288

_AF_INET = 2
_GAA_FLAG_INCLUDE_PREFIX = 0x0010
_GAA_FLAG_INCLUDE_GATEWAYS = 0x0080
_IF_TYPE_ETHERNET = 6
_IF_TYPE_LOOPBACK = 24
_IF_TYPE_PROP_VIRTUAL = 53
_IF_TYPE_WIFI = 71
_IF_TYPE_TUNNEL = 131

_VIRTUAL_KEYWORDS = (
    'mihomo', 'clash', 'meta tunnel', 'wintun', 'tunnel', 'tap-', 'tap ', 'vpn',
    'wireguard', 'tailscale', 'zerotier', 'vmware', 'vmnet', 'virtualbox', 'vbox',
    'hyper-v', 'vethernet', 'wsl', 'docker', 'bluetooth', 'hamachi', 'radmin',
    'loopback', 'pseudo', 'npcap', 'sangfor', 'easyconnect', 'sing-box', 'v2ray',
    'nekoray', 'hiddify', 'flclash', 'verge',
)


@dataclass(frozen=True)
class LanAdapter:
    name: str
    description: str
    ip: str
    prefix_len: int
    broadcast: str
    if_type: int
    has_gateway: bool
    is_virtual: bool


class _SOCKADDR(ctypes.Structure):
    _fields_ = [('sa_family', W.USHORT), ('sa_data', ctypes.c_ubyte * 14)]


class _SOCKET_ADDRESS(ctypes.Structure):
    _fields_ = [('lpSockaddr', ctypes.POINTER(_SOCKADDR)), ('iSockaddrLength', W.INT)]


class _IP_ADAPTER_UNICAST_ADDRESS_LH(ctypes.Structure):
    pass


_IP_ADAPTER_UNICAST_ADDRESS_LH._fields_ = [
    ('Length', W.ULONG), ('Flags', W.DWORD),
    ('Next', ctypes.POINTER(_IP_ADAPTER_UNICAST_ADDRESS_LH)),
    ('Address', _SOCKET_ADDRESS),
    ('PrefixOrigin', W.INT), ('SuffixOrigin', W.INT), ('DadState', W.INT),
    ('ValidLifetime', W.ULONG), ('PreferredLifetime', W.ULONG), ('LeaseLifetime', W.ULONG),
    ('OnLinkPrefixLength', ctypes.c_ubyte),
]


class _IP_ADAPTER_GATEWAY_ADDRESS_LH(ctypes.Structure):
    pass


_IP_ADAPTER_GATEWAY_ADDRESS_LH._fields_ = [
    ('Length', W.ULONG), ('Reserved', W.DWORD),
    ('Next', ctypes.POINTER(_IP_ADAPTER_GATEWAY_ADDRESS_LH)),
    ('Address', _SOCKET_ADDRESS),
]


class _IP_ADAPTER_ADDRESSES_LH(ctypes.Structure):
    pass


_IP_ADAPTER_ADDRESSES_LH._fields_ = [
    ('Length', W.ULONG), ('IfIndex', W.DWORD),
    ('Next', ctypes.POINTER(_IP_ADAPTER_ADDRESSES_LH)),
    ('AdapterName', ctypes.c_char_p),
    ('FirstUnicastAddress', ctypes.POINTER(_IP_ADAPTER_UNICAST_ADDRESS_LH)),
    ('FirstAnycastAddress', ctypes.c_void_p),
    ('FirstMulticastAddress', ctypes.c_void_p),
    ('FirstDnsServerAddress', ctypes.c_void_p),
    ('DnsSuffix', W.LPWSTR),
    ('Description', W.LPWSTR),
    ('FriendlyName', W.LPWSTR),
    ('PhysicalAddress', ctypes.c_ubyte * 8),
    ('PhysicalAddressLength', W.DWORD),
    ('Flags', W.DWORD),
    ('Mtu', W.DWORD),
    ('IfType', W.DWORD),
    ('OperStatus', W.INT),
    ('Ipv6IfIndex', W.DWORD),
    ('ZoneIndices', W.DWORD * 16),
    ('FirstPrefix', ctypes.c_void_p),
    ('TransmitLinkSpeed', ctypes.c_uint64),
    ('ReceiveLinkSpeed', ctypes.c_uint64),
    ('FirstWinsServerAddress', ctypes.c_void_p),
    ('FirstGatewayAddress', ctypes.POINTER(_IP_ADAPTER_GATEWAY_ADDRESS_LH)),
]


def _is_tun_or_reserved_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return True
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return True
    # 198.18.0.0/15 is used by Clash/Mihomo/V2Ray TUN mode; 100.64.0.0/10 is CGNAT/Tailscale.
    if addr in ipaddress.IPv4Network('198.18.0.0/15'):
        return True
    if addr in ipaddress.IPv4Network('100.64.0.0/10'):
        return True
    return False


def _is_rfc1918(ip_str: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return False
    return (
        addr in ipaddress.IPv4Network('192.168.0.0/16')
        or addr in ipaddress.IPv4Network('10.0.0.0/8')
        or addr in ipaddress.IPv4Network('172.16.0.0/12')
    )


def _looks_virtual(name: str, description: str, if_type: int, ip_str: str) -> bool:
    if if_type in (_IF_TYPE_LOOPBACK, _IF_TYPE_PROP_VIRTUAL, _IF_TYPE_TUNNEL):
        return True
    if _is_tun_or_reserved_ip(ip_str):
        return True
    combined = f'{name} {description}'.lower()
    return any(keyword in combined for keyword in _VIRTUAL_KEYWORDS)


def _adapter_rank(adapter: LanAdapter) -> tuple:
    """Higher tuple sorts first: prefer real Wi-Fi/Ethernet adapters with gateway & RFC1918 IP."""
    is_real_nic = adapter.if_type in (_IF_TYPE_WIFI, _IF_TYPE_ETHERNET)
    is_192 = adapter.ip.startswith('192.168.')
    return (
        0 if adapter.is_virtual else 1,
        1 if adapter.has_gateway else 0,
        1 if _is_rfc1918(adapter.ip) else 0,
        1 if is_real_nic else 0,
        1 if adapter.if_type == _IF_TYPE_WIFI else 0,
        1 if is_192 else 0,
    )


def list_lan_adapters() -> list[LanAdapter]:
    """Enumerate active IPv4 adapters via Windows iphlpapi, sorted from best physical LAN NIC first."""
    adapters: list[LanAdapter] = []
    try:
        iphlpapi = ctypes.windll.iphlpapi
        flags = _GAA_FLAG_INCLUDE_PREFIX | _GAA_FLAG_INCLUDE_GATEWAYS
        size = W.ULONG(0)
        iphlpapi.GetAdaptersAddresses(_AF_INET, flags, None, None, ctypes.byref(size))
        if size.value <= 0:
            return adapters
        buf = ctypes.create_string_buffer(size.value)
        ret = iphlpapi.GetAdaptersAddresses(_AF_INET, flags, None, buf, ctypes.byref(size))
        if ret != 0:
            return adapters
        ptr = ctypes.cast(buf, ctypes.POINTER(_IP_ADAPTER_ADDRESSES_LH))
        while ptr:
            a = ptr.contents
            if a.OperStatus == 1:  # IfOperStatusUp
                gws = []
                gp = a.FirstGatewayAddress
                while gp:
                    sa = gp.contents.Address.lpSockaddr.contents
                    if sa.sa_family == _AF_INET:
                        gw_ip = socket.inet_ntoa(bytes(sa.sa_data[2:6]))
                        if not _is_tun_or_reserved_ip(gw_ip):
                            gws.append(gw_ip)
                    gp = gp.contents.Next
                up = a.FirstUnicastAddress
                while up:
                    sa = up.contents.Address.lpSockaddr.contents
                    if sa.sa_family == _AF_INET:
                        ip = socket.inet_ntoa(bytes(sa.sa_data[2:6]))
                        plen = int(up.contents.OnLinkPrefixLength) or 24
                        if not ip.startswith('127.') and not ip.startswith('169.254.'):
                            try:
                                net = ipaddress.IPv4Interface(f'{ip}/{plen}').network
                                bcast = str(net.broadcast_address)
                            except ValueError:
                                bcast = '255.255.255.255'
                            name = a.FriendlyName or ''
                            desc = a.Description or ''
                            virt = _looks_virtual(name, desc, int(a.IfType), ip)
                            adapters.append(LanAdapter(
                                name=name,
                                description=desc,
                                ip=ip,
                                prefix_len=plen,
                                broadcast=bcast,
                                if_type=int(a.IfType),
                                has_gateway=bool(gws),
                                is_virtual=virt,
                            ))
                    up = up.contents.Next
            ptr = a.Next
    except Exception:
        return []
    adapters.sort(key=_adapter_rank, reverse=True)
    return adapters


def physical_lan_adapters() -> list[LanAdapter]:
    """Return non-virtual LAN adapters (excluding TUN/Clash/VMware/WSL/Hyper-V)."""
    all_adapters = list_lan_adapters()
    real = [a for a in all_adapters if not a.is_virtual]
    if real:
        return real
    # Fallback: any non-TUN private IPv4 adapter.
    return [a for a in all_adapters if not _is_tun_or_reserved_ip(a.ip)]


def local_lan_ip() -> str:
    """Return this machine's real LAN IPv4 address (never a Clash/Mihomo 198.18.x.x TUN IP)."""
    real = physical_lan_adapters()
    if real:
        return real[0].ip
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(('10.255.255.255', 1))
            ip = sock.getsockname()[0]
            if ip and not _is_tun_or_reserved_ip(ip):
                return ip
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not _is_tun_or_reserved_ip(ip):
                return ip
    except OSError:
        pass
    return '127.0.0.1'


def default_room_name() -> str:
    host = socket.gethostname().strip()
    return f'{host} 的摸鱼台球房' if host else '摸鱼台球联机房'


def parse_address(text: str, default_port: int = DEFAULT_GAME_PORT) -> tuple[str, int]:
    """Parse ``ip`` or ``ip:port`` into ``(host, port)``."""
    raw = text.strip()
    if not raw:
        raise ValueError('请输入房主 IP 地址')
    if ':' in raw:
        host, port_text = raw.rsplit(':', 1)
        host = host.strip()
        try:
            port = int(port_text.strip())
        except ValueError as exc:
            raise ValueError('端口号必须是数字') from exc
        if not (1 <= port <= 65535):
            raise ValueError('端口号超出范围 (1-65535)')
        return host, port
    return raw, default_port


def _send_udp_from_adapters(payload: bytes, port: int):
    """Broadcast ``payload`` out of every real physical LAN adapter (bypassing VPN/Clash TUN)."""
    adapters = physical_lan_adapters()
    if not adapters:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.sendto(payload, ('255.255.255.255', port))
        except OSError:
            pass
        return
    for adapter in adapters:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.bind((adapter.ip, 0))
                for target_ip in dict.fromkeys((adapter.broadcast, '255.255.255.255')):
                    try:
                        sock.sendto(payload, (target_ip, port))
                    except OSError:
                        pass
        except OSError:
            pass


def _recv_first_line(sock: socket.socket, timeout: float = 1.2) -> tuple[dict | None, bytes]:
    """Read one newline-delimited JSON object from ``sock``; return ``(msg, leftover)``."""
    prev_timeout = sock.gettimeout()
    sock.settimeout(timeout)
    buf = bytearray()
    try:
        while len(buf) < MAX_LINE_BYTES:
            try:
                chunk = sock.recv(2048)
            except socket.timeout:
                return None, bytes(buf)
            except OSError:
                return None, bytes(buf)
            if not chunk:
                return None, bytes(buf)
            buf.extend(chunk)
            nl = buf.find(b'\n')
            if nl >= 0:
                raw = bytes(buf[:nl])
                rest = bytes(buf[nl + 1:])
                try:
                    msg = json.loads(raw.decode('utf-8'))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    return None, rest
                return (msg if isinstance(msg, dict) else None), rest
    finally:
        try:
            sock.settimeout(prev_timeout)
        except OSError:
            pass
    return None, bytes(buf)


@dataclass(frozen=True)
class DiscoveredRoom:
    host_id: str
    room: str
    ip: str
    port: int
    guide_allowed: bool
    last_seen: float
    members: int = 1
    started: bool = False


class LanScanner:
    """Discover LAN rooms via passive UDP beacons, active UDP query, and fast TCP /24 subnet probe."""

    def __init__(self, discovery_port: int = DISCOVERY_PORT, game_port: int = DEFAULT_GAME_PORT):
        self.discovery_port = discovery_port
        self.game_port = game_port
        self._lock = threading.Lock()
        self._rooms: dict[str, DiscoveredRoom] = {}
        self._stop = threading.Event()
        self._scanning = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._scan_thread: threading.Thread | None = None

    @property
    def scanning(self) -> bool:
        return self._scanning.is_set()

    def start(self):
        if self._thread is not None:
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.settimeout(0.25)
        try:
            sock.bind(('', self.discovery_port))
        except OSError:
            sock.close()
            return
        self._sock = sock
        self._thread = threading.Thread(target=self._loop, name='DIB-LAN-Scan', daemon=True)
        self._thread.start()

    def _record_room(self, msg: dict, fallback_ip: str):
        port = msg.get('port')
        if not isinstance(port, int) or not (1 <= port <= 65535):
            return
        ip = str(msg.get('ip') or fallback_ip)
        if (not ip or _is_tun_or_reserved_ip(ip)) and fallback_ip:
            ip = fallback_ip
        host_id = str(msg.get('host_id') or f'{ip}:{port}')
        room = DiscoveredRoom(
            host_id=host_id,
            room=str(msg.get('room') or '黑8房间')[:40],
            ip=ip,
            port=port,
            guide_allowed=bool(msg.get('guide_allowed', True)),
            last_seen=time.monotonic(),
            members=int(msg.get('members') or 1),
            started=bool(msg.get('started', False)),
        )
        with self._lock:
            self._rooms[host_id] = room

    def _loop(self):
        sock = self._sock
        while not self._stop.is_set() and sock is not None:
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                msg = json.loads(data.decode('utf-8'))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if not isinstance(msg, dict) or msg.get('magic') != DISCOVERY_MAGIC:
                continue
            self._record_room(msg, addr[0])

    def _probe_tcp_host(self, ip: str, port: int, timeout: float = 0.30):
        if self._stop.is_set():
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect((ip, port))
            sock.sendall(b'{"type":"probe"}\n')
            reply, _ = _recv_first_line(sock, timeout=0.6)
            if isinstance(reply, dict) and reply.get('type') == 'probe_reply' and not reply.get('busy'):
                self._record_room(reply, ip)
        except OSError:
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def scan_now(self, on_done=None):
        """Actively query UDP broadcast AND probe the real LAN /24 subnet on TCP game port."""
        if self._scanning.is_set() or self._stop.is_set():
            return
        self._scanning.set()

        def worker():
            try:
                # 1. Active UDP query from every physical NIC (instant reply from hosts listening on UDP).
                query = json.dumps({'magic': QUERY_MAGIC}, separators=(',', ':')).encode('utf-8')
                _send_udp_from_adapters(query, self.discovery_port)

                # 2. Fast parallel TCP /24 probe on primary real LAN adapter(s) — works even if Wi-Fi drops UDP!
                adapters = physical_lan_adapters()
                targets = []
                seen_ips = set()
                # Prioritize adapters with default gateway; scan up to 2 real subnets max (~0.8s each).
                for adapter in adapters[:2]:
                    parts = adapter.ip.split('.')
                    if len(parts) != 4:
                        continue
                    prefix = f'{parts[0]}.{parts[1]}.{parts[2]}'
                    for last in range(1, 255):
                        candidate = f'{prefix}.{last}'
                        if candidate != adapter.ip and candidate not in seen_ips:
                            seen_ips.add(candidate)
                            targets.append(candidate)
                if targets and not self._stop.is_set():
                    with ThreadPoolExecutor(max_workers=64, thread_name_prefix='DIB-Probe') as pool:
                        futures = [pool.submit(self._probe_tcp_host, ip, self.game_port) for ip in targets]
                        for fut in futures:
                            if self._stop.is_set():
                                break
                            try:
                                fut.result(timeout=1.5)
                            except Exception:
                                pass
            finally:
                self._scanning.clear()
                if on_done is not None:
                    try:
                        on_done()
                    except Exception:
                        pass

        self._scan_thread = threading.Thread(target=worker, name='DIB-LAN-ActiveScan', daemon=True)
        self._scan_thread.start()

    def rooms(self, max_age: float = 10.0) -> list[DiscoveredRoom]:
        now = time.monotonic()
        with self._lock:
            stale = [k for k, v in self._rooms.items() if now - v.last_seen > max_age]
            for k in stale:
                del self._rooms[k]
            return sorted(self._rooms.values(), key=lambda r: (r.room, r.ip, r.port))

    def close(self):
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread is not None:
            self._thread.join(1.0)
            self._thread = None


class LanSession:
    """Thread-safe multi-client Host hub or Guest client for LAN 8-ball rooms, seats, and danmaku."""

    def __init__(
        self,
        role: str,
        *,
        room: str = '',
        nickname: str = '',
        avatar: str = DEFAULT_AVATAR,
        guide_allowed: bool = True,
        port: int = DEFAULT_GAME_PORT,
        discovery_port: int = DISCOVERY_PORT,
    ):
        self.role = role  # 'host' or 'guest'
        self.nickname = (nickname or '').strip()[:16] or ('房主' if role == 'host' else '玩家')
        self.avatar = sanitize_avatar(avatar)
        self.peer_name = '客队' if role == 'host' else '房主'
        self.room = room or default_room_name()
        self.guide_allowed = bool(guide_allowed)
        self.requested_port = port
        self.discovery_port = discovery_port
        self.host_id = uuid.uuid4().hex[:10]
        self.client_id = 'host' if role == 'host' else ''
        self.local_ip = local_lan_ip()
        self.port = port
        self.peer_address: tuple[str, int] | None = None

        self.inbox: queue.SimpleQueue = queue.SimpleQueue()
        self._send_lock = threading.Lock()
        self._out_cond = threading.Condition()
        self._out_reliable: list[bytes] = []
        self._out_latest: dict[str, bytes] = {}
        self._state_lock = threading.Lock()
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._server_sock: socket.socket | None = None
        self._responder_sock: socket.socket | None = None
        self._peer_sock: socket.socket | None = None  # guest -> host socket
        self._clients: dict[str, socket.socket] = {}  # host -> {client_id: sock}
        self._members: dict[str, str] = {'host': self.nickname} if role == 'host' else {}
        self._avatars: dict[str, str] = {'host': self.avatar} if role == 'host' else {}
        self._seats: list[str | None] = ['host', None] if role == 'host' else [None, None]
        self._match_started: bool = False
        self._threads: list[threading.Thread] = []
        self.disconnect_reason: str = ''

    @property
    def connected(self) -> bool:
        if self._stop.is_set():
            return False
        if self.role == 'host':
            with self._send_lock:
                return bool(self._clients)
        return self._connected.is_set()

    @property
    def address_text(self) -> str:
        return f'{self.local_ip}:{self.port}'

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
            'guide_allowed': snap['guide_allowed'],
            'match_started': snap['match_started'],
            'seats': snap['seats'],
            'members': snap['members'],
        }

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
        else:
            self.send({'type': 'profile', 'name': self.nickname, 'avatar': self.avatar})

    def set_nickname(self, name: str):
        self.set_profile(name=name)

    def request_sit(self, seat_index: int, target_id: str | None = None):
        if seat_index not in (0, 1):
            return
        if self.role == 'host':
            cid = target_id or 'host'
            self._apply_sit(cid, seat_index)
        else:
            self.send({'type': 'sit', 'seat': seat_index})

    def request_stand(self, target_id: str | None = None):
        if self.role == 'host':
            cid = target_id or 'host'
            self._apply_stand(cid)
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

    def send_danmaku(self, text: str) -> bool:
        cleaned = ' '.join((text or '').splitlines()).strip()[:60]
        if not cleaned:
            return False
        if self.role == 'host':
            self._dispatch_danmaku('host', cleaned)
            return True
        return self.send({'type': 'danmaku', 'text': cleaned})

    def send_sticker(self, sticker_id: str, fmt: str, b64: str) -> bool:
        if not sticker_id or not b64 or len(b64) > 400000:
            return False
        if self.role == 'host':
            self._dispatch_sticker('host', sticker_id, fmt, b64)
            return True
        return self.send({'type': 'sticker', 'sticker_id': sticker_id, 'fmt': fmt, 'b64': b64})

    def send_gift(self, target_seat: int, gift: str) -> bool:
        if target_seat not in (0, 1) or gift not in ('flower', 'egg'):
            return False
        if self.role == 'host':
            self._dispatch_gift('host', int(target_seat), gift)
            return True
        return self.send({'type': 'gift', 'target_seat': int(target_seat), 'gift': gift})

    def _apply_sit(self, cid: str, seat_index: int):
        changed = False
        with self._state_lock:
            if cid not in self._members:
                return
            if self._match_started:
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

    def _dispatch_danmaku(self, sender_id: str, text: str):
        with self._state_lock:
            sender = self._members.get(sender_id, '玩家')
            avatar = self._avatars.get(sender_id, DEFAULT_AVATAR)
            if sender_id == self._seats[0]:
                seat = 0
            elif sender_id == self._seats[1]:
                seat = 1
            else:
                seat = None
            is_spectator = seat is None
        msg = {
            'type': 'danmaku',
            'sender_id': sender_id,
            'sender': sender,
            'avatar': avatar,
            'seat': seat,
            'text': text[:60],
            'spectator': is_spectator,
        }
        self.send(msg)
        self.inbox.put(msg)

    def _dispatch_sticker(self, sender_id: str, sticker_id: str, fmt: str, b64: str):
        with self._state_lock:
            sender = self._members.get(sender_id, '玩家')
            avatar = self._avatars.get(sender_id, DEFAULT_AVATAR)
            if sender_id == self._seats[0]:
                seat = 0
            elif sender_id == self._seats[1]:
                seat = 1
            else:
                seat = None
            is_spectator = seat is None
        msg = {
            'type': 'sticker',
            'sender_id': sender_id,
            'sender': sender,
            'avatar': avatar,
            'seat': seat,
            'spectator': is_spectator,
            'sticker_id': str(sticker_id)[:32],
            'fmt': str(fmt or 'png')[:8],
            'b64': str(b64),
        }
        self.send(msg)
        self.inbox.put(msg)

    def _dispatch_gift(self, sender_id: str, target_seat: int, gift: str):
        if target_seat not in (0, 1) or gift not in ('flower', 'egg'):
            return
        with self._state_lock:
            sender = self._members.get(sender_id, '玩家')
            avatar = self._avatars.get(sender_id, DEFAULT_AVATAR)
            target_cid = self._seats[target_seat]
            target_name = self._members.get(target_cid, f'{target_seat + 1}号位') if target_cid else f'{target_seat + 1}号位'
        msg = {
            'type': 'gift',
            'sender_id': sender_id,
            'sender': sender,
            'avatar': avatar,
            'target_seat': int(target_seat),
            'target_name': target_name,
            'gift': gift,
        }
        self.send(msg)
        self.inbox.put(msg)

    def _beacon_dict(self, *, msg_type: str | None = None) -> dict:
        with self._state_lock:
            count = len(self._members)
            started = self._match_started
        data = {
            'magic': DISCOVERY_MAGIC,
            'host_id': self.host_id,
            'room': self.room,
            'ip': self.local_ip,
            'port': self.port,
            'guide_allowed': self.guide_allowed,
            'members': count,
            'started': started,
        }
        if msg_type is not None:
            data['type'] = msg_type
            data['busy'] = False
        return data

    # -- startup -----------------------------------------------------------
    def start_host(self):
        self.local_ip = local_lan_ip()
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            server.bind(('0.0.0.0', self.requested_port))
        except OSError:
            server.bind(('0.0.0.0', 0))
        server.listen(8)
        server.settimeout(0.3)
        self.port = server.getsockname()[1]
        self._server_sock = server

        t_accept = threading.Thread(target=self._host_accept_loop, name='DIB-LAN-Accept', daemon=True)
        t_beacon = threading.Thread(target=self._host_beacon_loop, name='DIB-LAN-Beacon', daemon=True)
        t_respond = threading.Thread(target=self._host_query_responder, name='DIB-LAN-Respond', daemon=True)
        t_writer = threading.Thread(target=self._writer_loop, name='DIB-LAN-Write', daemon=True)
        self._threads.extend([t_accept, t_beacon, t_respond, t_writer])
        t_accept.start()
        t_beacon.start()
        t_respond.start()
        t_writer.start()

    def connect_guest(self, host: str, port: int, timeout: float = 5.0):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect((host, port))
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(0.3)
        self._peer_sock = sock
        self.peer_address = (host, port)
        self._connected.set()
        t_writer = threading.Thread(target=self._writer_loop, name='DIB-LAN-Write', daemon=True)
        t_recv = threading.Thread(target=self._recv_loop, args=(sock,), name='DIB-LAN-Recv', daemon=True)
        self._threads.extend([t_writer, t_recv])
        t_writer.start()
        self.send({'type': 'hello', 'name': self.nickname, 'avatar': self.avatar})
        t_recv.start()

    # -- host loops --------------------------------------------------------
    def _host_beacon_loop(self):
        while not self._stop.is_set():
            payload = json.dumps(self._beacon_dict(), ensure_ascii=False).encode('utf-8')
            _send_udp_from_adapters(payload, self.discovery_port)
            self._stop.wait(1.0)

    def _host_query_responder(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.settimeout(0.3)
        try:
            sock.bind(('', self.discovery_port))
        except OSError:
            sock.close()
            return
        self._responder_sock = sock
        try:
            while not self._stop.is_set():
                try:
                    data, addr = sock.recvfrom(1024)
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    msg = json.loads(data.decode('utf-8'))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(msg, dict) and msg.get('magic') == QUERY_MAGIC:
                    try:
                        payload = json.dumps(self._beacon_dict(), ensure_ascii=False).encode('utf-8')
                        sock.sendto(payload, addr)
                    except OSError:
                        pass
        finally:
            try:
                sock.close()
            except OSError:
                pass
            self._responder_sock = None

    def _host_accept_loop(self):
        server = self._server_sock
        while not self._stop.is_set() and server is not None:
            try:
                client, addr = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            t_client = threading.Thread(
                target=self._handle_incoming_client,
                args=(client, addr),
                name='DIB-LAN-Client',
                daemon=True,
            )
            self._threads.append(t_client)
            t_client.start()

    def _handle_incoming_client(self, client: socket.socket, addr):
        client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        first_msg, leftover = _recv_first_line(client, timeout=1.5)
        if isinstance(first_msg, dict) and first_msg.get('type') == 'probe':
            try:
                reply = (json.dumps(self._beacon_dict(msg_type='probe_reply'),
                                    separators=(',', ':'), ensure_ascii=False) + '\n').encode('utf-8')
                client.sendall(reply)
            except OSError:
                pass
            finally:
                try:
                    client.close()
                except OSError:
                    pass
            return

        cid = uuid.uuid4().hex[:8]
        guest_name = '玩家'
        guest_avatar = DEFAULT_AVATAR
        if isinstance(first_msg, dict) and first_msg.get('type') == 'hello':
            if first_msg.get('name'):
                guest_name = str(first_msg['name']).strip()[:16] or '玩家'
            if first_msg.get('avatar'):
                guest_avatar = sanitize_avatar(first_msg.get('avatar'))

        client.settimeout(0.3)
        with self._send_lock:
            self._clients[cid] = client
        with self._state_lock:
            self._members[cid] = guest_name
            self._avatars[cid] = guest_avatar
            self.peer_name = guest_name
            self.peer_address = addr
            # Conveniently seat the first joining friend if seat 1 is open and match hasn't started.
            if not self._match_started and self._seats[1] is None and cid not in self._seats:
                self._seats[1] = cid
        self._connected.set()

        self._send_one(client, {
            'type': 'welcome',
            'client_id': cid,
            'room': self.room,
            'guide_allowed': self.guide_allowed,
            'host_name': self.nickname,
        })
        roster = self._room_update_msg()
        self.send(roster)
        self.inbox.put({'type': '_connected', 'addr': addr, 'client_id': cid, 'peer_name': guest_name})
        self.inbox.put(roster)
        if isinstance(first_msg, dict):
            tagged = dict(first_msg)
            tagged['_from'] = cid
            self.inbox.put(tagged)
        self._recv_loop(client, initial_buffer=leftover, client_id=cid)

    # -- framing -----------------------------------------------------------
    def _recv_loop(self, sock: socket.socket, initial_buffer: bytes = b'', client_id: str | None = None):
        buf = bytearray(initial_buffer)
        try:
            while not self._stop.is_set():
                while True:
                    nl = buf.find(b'\n')
                    if nl < 0:
                        break
                    raw = bytes(buf[:nl])
                    del buf[:nl + 1]
                    if not raw:
                        continue
                    try:
                        msg = json.loads(raw.decode('utf-8'))
                    except (UnicodeDecodeError, json.JSONDecodeError):
                        continue
                    if isinstance(msg, dict):
                        if self.role == 'host' and client_id is not None:
                            self._handle_host_message(client_id, msg)
                            if msg.get('type') == 'bye':
                                return
                        else:
                            if msg.get('type') == 'welcome':
                                self.client_id = str(msg.get('client_id') or '')
                                self.guide_allowed = bool(msg.get('guide_allowed', True))
                                if msg.get('room'):
                                    self.room = str(msg['room'])
                                if msg.get('host_name'):
                                    self.peer_name = str(msg['host_name']).strip()[:16] or self.peer_name
                            elif msg.get('type') == 'room_update':
                                with self._state_lock:
                                    if msg.get('room'):
                                        self.room = str(msg['room'])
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
                            if msg.get('type') in ('bye', 'busy'):
                                self.disconnect_reason = '房间已满' if msg.get('type') == 'busy' else '房主已关闭房间'
                                return
                try:
                    chunk = sock.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > MAX_LINE_BYTES * 2:
                    break
        finally:
            try:
                sock.close()
            except OSError:
                pass
            if self.role == 'host' and client_id is not None:
                self._drop_host_client(client_id)
            else:
                was_connected = self._connected.is_set()
                self._connected.clear()
                with self._send_lock:
                    if self._peer_sock is sock:
                        self._peer_sock = None
                if was_connected and not self._stop.is_set():
                    if not self.disconnect_reason:
                        self.disconnect_reason = '与房主的连接已断开'
                    self.inbox.put({'type': '_disconnected', 'reason': self.disconnect_reason})

    def _handle_host_message(self, cid: str, msg: dict):
        kind = msg.get('type')
        if kind in ('hello', 'profile'):
            new_name = str(msg.get('name') or '').strip()[:16]
            has_avatar = 'avatar' in msg and msg.get('avatar') is not None
            changed = False
            with self._state_lock:
                if new_name:
                    self._members[cid] = new_name
                    self.peer_name = new_name
                    changed = True
                if has_avatar:
                    self._avatars[cid] = sanitize_avatar(msg.get('avatar'))
                    changed = True
            if changed:
                roster = self._room_update_msg()
                self.send(roster)
                self.inbox.put(roster)
            if kind == 'profile':
                return
        elif kind == 'sit':
            seat = msg.get('seat')
            if seat in (0, 1):
                self._apply_sit(cid, int(seat))
            return
        elif kind == 'stand':
            self._apply_stand(cid)
            return
        elif kind == 'danmaku':
            text = ' '.join(str(msg.get('text') or '').splitlines()).strip()[:60]
            if text:
                self._dispatch_danmaku(cid, text)
            return
        elif kind == 'sticker':
            sid = str(msg.get('sticker_id') or '').strip()[:32]
            fmt = str(msg.get('fmt') or 'png').strip()[:8]
            b64 = str(msg.get('b64') or '')
            if sid and b64 and len(b64) <= 400000:
                self._dispatch_sticker(cid, sid, fmt, b64)
            return
        elif kind == 'gift':
            target_seat = msg.get('target_seat')
            gift = str(msg.get('gift') or '')
            if target_seat in (0, 1) and gift in ('flower', 'egg'):
                self._dispatch_gift(cid, int(target_seat), gift)
            return
        tagged = dict(msg)
        tagged['_from'] = cid
        self.inbox.put(tagged)

    def _drop_host_client(self, cid: str):
        with self._send_lock:
            self._clients.pop(cid, None)
            has_clients = bool(self._clients)
        if not has_clients:
            self._connected.clear()
        was_seated = False
        dropped_name = '成员'
        with self._state_lock:
            dropped_name = self._members.pop(cid, '成员')
            self._avatars.pop(cid, None)
            for i in (0, 1):
                if self._seats[i] == cid:
                    self._seats[i] = None
                    was_seated = True
            if was_seated and self._match_started:
                self._match_started = False
        if not self._stop.is_set():
            roster = self._room_update_msg()
            self.send(roster)
            self.inbox.put(roster)
            self.inbox.put({
                'type': '_peer_left',
                'client_id': cid,
                'name': dropped_name,
                'was_seated': was_seated,
            })

    def _send_one(self, sock: socket.socket, message: dict) -> bool:
        data = (json.dumps(message, separators=(',', ':'), ensure_ascii=False) + '\n').encode('utf-8')
        try:
            sock.sendall(data)
            return True
        except OSError:
            return False

    def _writer_loop(self):
        """Non-blocking background TCP writer so 60 FPS animation never stalls on Wi-Fi."""
        while not self._stop.is_set():
            batch: list[bytes] = []
            with self._out_cond:
                while not self._stop.is_set() and not self._out_reliable and not self._out_latest:
                    self._out_cond.wait(0.25)
                if self._stop.is_set():
                    break
                if self._out_reliable:
                    batch.extend(self._out_reliable)
                    self._out_reliable.clear()
                if self._out_latest:
                    batch.extend(self._out_latest.values())
                    self._out_latest.clear()
            if not batch:
                continue
            payload = b''.join(batch)
            self._write_raw(payload)

    def _write_raw(self, data: bytes) -> bool:
        with self._send_lock:
            if self.role == 'host':
                sockets = list(self._clients.values())
            else:
                sockets = [self._peer_sock] if self._peer_sock is not None else []
        if not sockets:
            return False
        sent_any = False
        for sock in sockets:
            try:
                sock.sendall(data)
                sent_any = True
            except OSError:
                pass
        return sent_any

    def send(self, message: dict) -> bool:
        if self._stop.is_set():
            return False
        if not self.connected:
            return False
        data = (json.dumps(message, separators=(',', ':'), ensure_ascii=False) + '\n').encode('utf-8')
        kind = message.get('type')
        with self._out_cond:
            if kind in ('state', 'aim'):
                # Coalesce high-frequency frames: always deliver the freshest state/aim, never build lag.
                self._out_latest[kind] = data
            else:
                if len(self._out_reliable) > 128:
                    self._out_reliable = self._out_reliable[-64:]
                self._out_reliable.append(data)
            self._out_cond.notify()
        return True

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
            self._write_raw(b'{"type":"bye"}\n')
        except Exception:
            pass
        self._stop.set()
        self._connected.clear()
        with self._out_cond:
            self._out_reliable.clear()
            self._out_latest.clear()
            self._out_cond.notify_all()
        with self._send_lock:
            for sock in list(self._clients.values()):
                try:
                    sock.close()
                except OSError:
                    pass
            self._clients.clear()
            if self._peer_sock is not None:
                try:
                    self._peer_sock.close()
                except OSError:
                    pass
                self._peer_sock = None
        if self._server_sock is not None:
            try:
                self._server_sock.close()
            except OSError:
                pass
            self._server_sock = None
        if self._responder_sock is not None:
            try:
                self._responder_sock.close()
            except OSError:
                pass
            self._responder_sock = None
        for thread in self._threads:
            if thread.is_alive() and thread is not threading.current_thread():
                thread.join(0.6)
        self._threads.clear()
