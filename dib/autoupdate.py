"""Self-updating engine for 摸鱼台球: dual-source (LAN peer + Online URL) discovery,
verified EXE download, and safe in-place overwrite & restart on Windows.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import config
from .lan import _is_tun_or_reserved_ip, _send_udp_from_adapters, local_lan_ip, physical_lan_adapters
from .paths import runtime_directory
from .update import MAX_FEED_BYTES, MAX_NOTES, release_date, version_tuple

UPDATE_HTTP_PORT = 24890
UPDATE_DISCOVERY_PORT = 24891
UPDATE_MAGIC = 'MOYU_UPD_V1'
UPDATE_QUERY_MAGIC = 'MOYU_UPD_QUERY_V1'
MAX_EXE_BYTES = 180 * 1024 * 1024  # 180 MB upper guard

# Public GitHub mirror prefixes used as automatic fallback for PCs that cannot reach github.com directly.
GITHUB_MIRROR_PREFIXES = (
    'https://ghfast.top/',
    'https://gh-proxy.com/',
    'https://hk.gh-proxy.com/',
)

RELEASE_NOTES_CURRENT = (
    '- 彻底修复不同屏幕宽高比（如 16:9 台式机 vs 16:10 笔记本 / 不同任务栏高度）在线联机时「打完球后球位错乱/回跳」的核心问题\n'
    '- 新增房主等比物理空间同步（Host-Aspect Congruent Physics）：客队瞄准方向、出杆角度与本地 60 FPS 碰撞推演自动对齐房主桌面宽高比，跨分辨率击球落点 1:1 精准一致\n'
    '- 新增在线房间「公开大厅 / 私密房间」开关：创建公开在线房间会直接展示在在线大厅列表中，所有玩家一键点击即可进入；勾选「🔒 设为私密房间」则隐藏大厅入口，仅凭 6 位房间号才能加入'
)


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        while True:
            chunk = fh.read(256 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().upper()


def parse_flexible_update(data: bytes, current: str, *, source_label: str = '在线服务器') -> dict | None:
    """Parse an update JSON feed (supports HTTPS and HTTP/LAN update sources plus optional sha256/size)."""
    info = json.loads(data.decode('utf-8-sig'))
    if not isinstance(info, dict):
        raise ValueError('更新清单格式无效（不是 JSON 对象）')
    latest_str = info.get('version')
    latest = version_tuple(latest_str)
    installed = version_tuple(current)
    if latest <= installed:
        return None
    url = info.get('download_url', '')
    if not isinstance(url, str):
        raise ValueError('下载地址无效')
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('download_url 必须是有效的 HTTP/HTTPS 地址')
    notes = info.get('notes', '')
    if not isinstance(notes, str) or len(notes) > MAX_NOTES:
        notes = str(notes)[:MAX_NOTES]
    sha256 = str(info.get('sha256') or '').strip().upper()
    size = int(info.get('size') or 0) if str(info.get('size') or '').isdigit() else 0
    return {
        'version': latest_str,
        'download_url': url,
        'notes': notes,
        'sha256': sha256,
        'size': size,
        'source_label': source_label,
        **release_date(info),
    }


class LanUpdateServer:
    """Serve this running frozen EXE to older 摸鱼台球 clients on the same LAN."""

    def __init__(
        self,
        exe_path: Path | None = None,
        *,
        version: str = config.VERSION,
        notes: str = RELEASE_NOTES_CURRENT,
        http_port: int = UPDATE_HTTP_PORT,
        discovery_port: int = UPDATE_DISCOVERY_PORT,
    ):
        self.exe_path = Path(exe_path) if exe_path is not None else (
            Path(sys.executable) if getattr(sys, 'frozen', False) else None
        )
        self.version = version
        self.notes = notes
        self.requested_http_port = http_port
        self.discovery_port = discovery_port
        self.http_port = http_port
        self.sha256 = ''
        self.size = 0
        self._stop = threading.Event()
        self._httpd: ThreadingHTTPServer | None = None
        self._udp_sock: socket.socket | None = None
        self._threads: list[threading.Thread] = []

    def start(self) -> bool:
        if self.exe_path is None or not self.exe_path.is_file():
            return False
        try:
            self.size = self.exe_path.stat().st_size
            self.sha256 = file_sha256(self.exe_path)
        except OSError:
            return False

        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path).path
                if path == '/update.json':
                    host_ip = local_lan_ip()
                    body = json.dumps({
                        'version': outer.version,
                        'download_url': f'http://{host_ip}:{outer.http_port}/app.exe',
                        'sha256': outer.sha256,
                        'size': outer.size,
                        'notes': outer.notes,
                    }, ensure_ascii=False).encode('utf-8')
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json; charset=utf-8')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                elif path == '/app.exe':
                    try:
                        size = outer.exe_path.stat().st_size
                        self.send_response(200)
                        self.send_header('Content-Type', 'application/octet-stream')
                        self.send_header('Content-Length', str(size))
                        self.end_headers()
                        with open(outer.exe_path, 'rb') as fh:
                            while True:
                                chunk = fh.read(64 * 1024)
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                    except OSError:
                        pass
                else:
                    self.send_response(404)
                    self.end_headers()

        class ReusableHTTPServer(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True

        try:
            httpd = ReusableHTTPServer(('0.0.0.0', self.requested_http_port), Handler)
        except OSError:
            try:
                httpd = ReusableHTTPServer(('0.0.0.0', 0), Handler)
            except OSError:
                return False
        self.http_port = httpd.server_address[1]
        self._httpd = httpd

        t_http = threading.Thread(target=httpd.serve_forever, kwargs={'poll_interval': 0.3},
                                  name='Moyu-UpdHTTP', daemon=True)
        t_udp = threading.Thread(target=self._udp_responder_loop, name='Moyu-UpdUDP', daemon=True)
        t_bcast = threading.Thread(target=self._announce_loop, name='Moyu-UpdAnnounce', daemon=True)
        self._threads = [t_http, t_udp, t_bcast]
        for t in self._threads:
            t.start()
        return True

    def _beacon_bytes(self) -> bytes:
        return json.dumps({
            'magic': UPDATE_MAGIC,
            'version': self.version,
            'ip': local_lan_ip(),
            'port': self.http_port,
            'sha256': self.sha256,
            'size': self.size,
            'notes': self.notes[:800],
        }, ensure_ascii=False).encode('utf-8')

    def _announce_loop(self):
        # Broadcast once soon after startup, then gently every 12 seconds.
        self._stop.wait(0.8)
        while not self._stop.is_set():
            try:
                _send_udp_from_adapters(self._beacon_bytes(), self.discovery_port)
            except Exception:
                pass
            self._stop.wait(12.0)

    def _udp_responder_loop(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.settimeout(0.35)
        try:
            sock.bind(('', self.discovery_port))
        except OSError:
            sock.close()
            return
        self._udp_sock = sock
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
                if isinstance(msg, dict) and msg.get('magic') == UPDATE_QUERY_MAGIC:
                    try:
                        sock.sendto(self._beacon_bytes(), addr)
                    except OSError:
                        pass
        finally:
            try:
                sock.close()
            except OSError:
                pass
            self._udp_sock = None

    def close(self):
        self._stop.set()
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        if self._udp_sock is not None:
            try:
                self._udp_sock.close()
            except OSError:
                pass
            self._udp_sock = None
        for t in self._threads:
            if t.is_alive() and t is not threading.current_thread():
                t.join(0.6)
        self._threads.clear()


def _query_lan_updates(
    current: str,
    *,
    timeout: float = 0.9,
    discovery_port: int = UPDATE_DISCOVERY_PORT,
    known_peers: list[str] | None = None,
    http_port: int = UPDATE_HTTP_PORT,
) -> list[dict]:
    """Query newer 摸鱼台球 instances on the same LAN via UDP broadcast and known peer HTTP."""
    found: list[dict] = []
    installed = version_tuple(current)
    query_payload = json.dumps({'magic': UPDATE_QUERY_MAGIC}, separators=(',', ':')).encode('utf-8')
    adapters = physical_lan_adapters()
    bind_ips = [a.ip for a in adapters] if adapters else ['']

    sockets: list[socket.socket] = []
    try:
        for ip in bind_ips:
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                s.settimeout(0.15)
                if ip:
                    s.bind((ip, 0))
                    bcast = next((a.broadcast for a in adapters if a.ip == ip), '255.255.255.255')
                    for dst in dict.fromkeys((bcast, '255.255.255.255')):
                        try:
                            s.sendto(query_payload, (dst, discovery_port))
                        except OSError:
                            pass
                else:
                    s.bind(('', 0))
                    s.sendto(query_payload, ('255.255.255.255', discovery_port))
                sockets.append(s)
            except OSError:
                pass

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and sockets:
            for s in sockets:
                try:
                    data, addr = s.recvfrom(4096)
                except socket.timeout:
                    continue
                except OSError:
                    continue
                try:
                    msg = json.loads(data.decode('utf-8'))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(msg, dict) or msg.get('magic') != UPDATE_MAGIC:
                    continue
                try:
                    ver = version_tuple(msg.get('version'))
                except ValueError:
                    continue
                if ver <= installed:
                    continue
                port = msg.get('port')
                if not isinstance(port, int) or not (1 <= port <= 65535):
                    continue
                peer_ip = str(msg.get('ip') or addr[0])
                if (not peer_ip or _is_tun_or_reserved_ip(peer_ip)) and addr[0]:
                    peer_ip = addr[0]
                found.append({
                    'version': msg['version'],
                    'download_url': f'http://{peer_ip}:{port}/app.exe',
                    'sha256': str(msg.get('sha256') or '').strip().upper(),
                    'size': int(msg.get('size') or 0),
                    'notes': str(msg.get('notes') or '局域网内发现更新版本，点击立即同步更新。'),
                    'source_label': f'局域网主机 ({peer_ip})',
                })
    finally:
        for s in sockets:
            try:
                s.close()
            except OSError:
                pass

    # Also check any known peer IPs directly over HTTP in case Wi-Fi drops UDP broadcast.
    for peer_ip in (known_peers or ()):
        if not peer_ip:
            continue
        url = f'http://{peer_ip}:{http_port}/update.json'
        try:
            req = urllib.request.Request(url, headers={'User-Agent': f'MoyuBilliards/{current}'})
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                raw = resp.read(MAX_FEED_BYTES + 1)
            if len(raw) <= MAX_FEED_BYTES:
                parsed = parse_flexible_update(raw, current, source_label=f'局域网主机 ({peer_ip})')
                if parsed:
                    found.append(parsed)
        except Exception:
            continue
    return found


def parse_github_release_api(data: bytes, current: str, *, source_label: str = 'GitHub Releases') -> dict | None:
    """Parse GitHub's ``/releases/latest`` API JSON and pick the ``.exe`` release asset."""
    payload = json.loads(data.decode('utf-8-sig'))
    if not isinstance(payload, dict):
        return None
    tag = str(payload.get('tag_name') or '').strip().lstrip('vV')
    latest = version_tuple(tag)
    if latest <= version_tuple(current):
        return None
    assets = payload.get('assets')
    if not isinstance(assets, list):
        return None
    exe_asset = None
    for asset in assets:
        if isinstance(asset, dict):
            name = str(asset.get('name') or '').lower()
            dl = str(asset.get('browser_download_url') or '')
            if name.endswith('.exe') and dl.startswith(('https://', 'http://')):
                exe_asset = asset
                break
    if exe_asset is None:
        return None
    notes = str(payload.get('body') or '')[:MAX_NOTES]
    date_str = str(payload.get('published_at') or '')[:10]
    info = {
        'version': tag,
        'download_url': str(exe_asset['browser_download_url']),
        'sha256': '',
        'size': int(exe_asset.get('size') or 0),
        'notes': notes,
        'source_label': source_label,
    }
    if date_str:
        info['date'] = date_str
    return info


def expand_feed_urls(primary_url: str) -> list[tuple[str, str, bool]]:
    """Build ordered ``[(url, label, is_github_api), ...]`` with China-friendly CDN/mirror fallbacks."""
    url = (primary_url or '').strip()
    entries: list[tuple[str, str, bool]] = []
    seen: set[str] = set()

    def add(u: str, label: str, is_api: bool = False):
        if u and u not in seen:
            seen.add(u)
            entries.append((u, label, is_api))

    # Automatically expand GitHub-hosted default repository feeds with multi-CDN & mirror fallbacks
    owner = getattr(config, 'GITHUB_OWNER', '').strip()
    repo = getattr(config, 'GITHUB_REPO', '').strip()
    is_default_repo = bool(owner and repo and (not url or f'{owner}/{repo}' in url))
    if is_default_repo:
        raw_url = f'https://raw.githubusercontent.com/{owner}/{repo}/main/update.json'
        # Prefer low-latency uncached mirrors first so newly published releases appear immediately.
        for prefix in GITHUB_MIRROR_PREFIXES:
            add(prefix + raw_url, '在线加速镜像')
        add(raw_url, 'GitHub Raw')
        add(f'https://cdn.jsdelivr.net/gh/{owner}/{repo}@main/update.json', '在线加速源 (jsDelivr)')
        add(f'https://fastly.jsdelivr.net/gh/{owner}/{repo}@main/update.json', '在线加速源 (Fastly)')
        add(f'https://api.github.com/repos/{owner}/{repo}/releases/latest', 'GitHub Releases', is_api=True)
        if url:
            add(url, '在线更新源', is_api=('/releases/latest' in url and 'api.github.com' in url))
    else:
        if url:
            add(url, '在线更新源', is_api=('/releases/latest' in url and 'api.github.com' in url))
        if url.startswith('https://raw.githubusercontent.com/') or url.startswith('https://github.com/'):
            for prefix in GITHUB_MIRROR_PREFIXES:
                add(prefix + url, '在线加速镜像')

    return entries


def expand_download_urls(url: str) -> list[str]:
    """Return ordered download URLs: direct URL plus GitHub mirror fallbacks when downloading from GitHub."""
    urls = [url]
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or '').lower()
    if host in ('github.com', 'raw.githubusercontent.com', 'objects.githubusercontent.com'):
        for prefix in GITHUB_MIRROR_PREFIXES:
            candidate = prefix + url
            if candidate not in urls:
                urls.append(candidate)
    return urls


def _probe_lan_http_updates(current: str, http_port: int = UPDATE_HTTP_PORT) -> list[dict]:
    """Actively TCP-probe the local physical /24 subnet on ``http_port`` in case Wi-Fi drops UDP broadcast."""
    adapters = physical_lan_adapters()
    if not adapters:
        return []
    targets: list[str] = []
    local_ips = {a.ip for a in adapters}
    for adapter in adapters[:2]:
        try:
            net = ipaddress.IPv4Network(f'{adapter.ip}/24', strict=False)
        except ValueError:
            continue
        for host in net.hosts():
            ip = str(host)
            if ip not in local_ips:
                targets.append(ip)
    if not targets:
        return []

    def check_ip(ip: str) -> dict | None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.20)
        try:
            if sock.connect_ex((ip, http_port)) != 0:
                return None
        except OSError:
            return None
        finally:
            try:
                sock.close()
            except OSError:
                pass
        url = f'http://{ip}:{http_port}/update.json'
        try:
            req = urllib.request.Request(url, headers={'User-Agent': f'MoyuBilliards/{current}'})
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                raw = resp.read(MAX_FEED_BYTES + 1)
            if len(raw) <= MAX_FEED_BYTES:
                return parse_flexible_update(raw, current, source_label=f'局域网主机 ({ip})')
        except Exception:
            return None
        return None

    found: list[dict] = []
    with ThreadPoolExecutor(max_workers=min(64, len(targets))) as pool:
        for res in pool.map(check_ip, targets):
            if res is not None:
                found.append(res)
    return found


def check_for_update(
    current: str,
    *,
    online_url: str = '',
    lan_timeout: float = 0.9,
    discovery_port: int = UPDATE_DISCOVERY_PORT,
    known_peers: list[str] | None = None,
    http_port: int = UPDATE_HTTP_PORT,
    scan_subnet: bool = False,
) -> dict | None:
    """Check LAN peers + multi-CDN/mirror/GitHub online feeds; return the best newer release or None."""
    candidates: list[dict] = []

    # 1) LAN peer updates (fastest when on the same Wi-Fi — works even with zero internet access!)
    lan_hits = _query_lan_updates(
        current,
        timeout=lan_timeout,
        discovery_port=discovery_port,
        known_peers=known_peers,
        http_port=http_port,
    )
    if not lan_hits and scan_subnet:
        lan_hits = _probe_lan_http_updates(current, http_port=http_port)
    for item in lan_hits:
        item['_is_lan'] = True
    candidates.extend(lan_hits)

    # 2) Online feeds (jsDelivr CDN -> China GitHub mirrors -> GitHub Raw -> GitHub Releases API)
    feed_list = expand_feed_urls(online_url) if online_url else []
    for feed_url, label, is_api in feed_list:
        try:
            req = urllib.request.Request(
                feed_url,
                headers={'User-Agent': f'MoyuBilliards/{current}', 'Cache-Control': 'no-cache'},
            )
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                raw = resp.read(MAX_FEED_BYTES + 1)
            if len(raw) <= MAX_FEED_BYTES:
                parsed = (
                    parse_github_release_api(raw, current, source_label=label)
                    if is_api else
                    parse_flexible_update(raw, current, source_label=label)
                )
                if parsed:
                    parsed['_is_lan'] = False
                    candidates.append(parsed)
                    break  # Got a valid newer release from the fastest reachable online endpoint
                # If a mirror returned "up-to-date", it may be serving a stale short-TTL cache;
                # keep checking until we hit raw GitHub directly.
                if 'raw.githubusercontent.com' in feed_url and not feed_url.startswith(GITHUB_MIRROR_PREFIXES):
                    break
        except Exception:
            continue

    if not candidates:
        return None
    # Highest version wins; on a version tie, prefer LAN peer for instant local Wi-Fi download.
    candidates.sort(key=lambda item: (version_tuple(item['version']), 1 if item.get('_is_lan') else 0), reverse=True)
    best = dict(candidates[0])
    best.pop('_is_lan', None)
    return best


def _download_single_url(
    url: str,
    dest_path: Path,
    *,
    expected_sha: str,
    fallback_size: int,
    on_progress=None,
    cancel_event: threading.Event | None = None,
    verify_pe: bool = True,
    timeout: float = 12.0,
) -> Path:
    req = urllib.request.Request(url, headers={'User-Agent': f'MoyuBilliards/{config.VERSION}'})
    hasher = hashlib.sha256()
    downloaded = 0
    first_two = b''
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            total = int(resp.headers.get('Content-Length') or fallback_size or 0)
            if total > MAX_EXE_BYTES:
                raise ValueError('更新包体积异常过大，已取消下载')
            with open(dest_path, 'wb') as out:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError('已取消更新下载')
                    chunk = resp.read(64 * 1024)
                    if not chunk:
                        break
                    if not first_two:
                        first_two = chunk[:2]
                    downloaded += len(chunk)
                    if downloaded > MAX_EXE_BYTES:
                        raise ValueError('更新包体积超过安全限制')
                    out.write(chunk)
                    hasher.update(chunk)
                    if on_progress is not None:
                        on_progress(downloaded, total)
        if downloaded == 0:
            raise ValueError('下载到的更新文件为空')
        if verify_pe and first_two != b'MZ':
            raise ValueError('下载的文件不是有效的 Windows 可执行程序 (.exe)')
        digest = hasher.hexdigest().upper()
        if expected_sha and digest != expected_sha:
            raise ValueError('文件校验失败（SHA-256 不匹配）')
        return dest_path
    except Exception:
        try:
            if dest_path.exists():
                dest_path.unlink()
        except OSError:
            pass
        raise


def download_update_exe(
    info: dict,
    dest_path: Path,
    *,
    on_progress=None,
    cancel_event: threading.Event | None = None,
    verify_pe: bool = True,
) -> Path:
    """Download the new EXE with automatic GitHub mirror fallback, PE check, and strict SHA-256 verification."""
    urls = expand_download_urls(info['download_url'])
    expected_sha = str(info.get('sha256') or '').strip().upper()
    fallback_size = int(info.get('size') or 0)
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    last_error: Exception | None = None
    for idx, url in enumerate(urls):
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError('已取消更新下载')
        try:
            return _download_single_url(
                url,
                dest_path,
                expected_sha=expected_sha,
                fallback_size=fallback_size,
                on_progress=on_progress,
                cancel_event=cancel_event,
                verify_pe=verify_pe,
                timeout=8.0 if idx == 0 and len(urls) > 1 else 18.0,
            )
        except Exception as exc:
            last_error = exc
            if cancel_event is not None and cancel_event.is_set():
                raise
            # Never retry other mirrors when SHA-256 mismatch came from a local LAN URL
            if len(urls) == 1:
                raise
            continue
    assert last_error is not None
    raise last_error


def _clean_pyinstaller_env() -> dict[str, str]:
    """Return a copy of ``os.environ`` stripped of PyInstaller one-file runtime variables."""
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith('_PYI_') and not k.startswith('_MEIPASS')
    }
    env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'
    return env


def build_replace_script(new_exe: Path, target_exe: Path, old_pid: int, parent_pid: int = 0) -> str:
    """Generate a UTF-8 PowerShell script that waits for old processes, overwrites target_exe in place,
    clears PyInstaller bootloader env vars, and cleanly relaunches the updated EXE.
    """
    src = str(Path(new_exe).resolve()).replace("'", "''")
    dst = str(Path(target_exe).resolve()).replace("'", "''")
    log_path = str((runtime_directory() / 'update-apply.log').resolve()).replace("'", "''")
    return (
        "$ErrorActionPreference = 'SilentlyContinue'\n"
        f"$oldPid = {int(old_pid)}\n"
        f"$parentPid = {int(parent_pid)}\n"
        f"$src = '{src}'\n"
        f"$dst = '{dst}'\n"
        f"$log = '{log_path}'\n"
        "function Write-UpdLog($msg) { Add-Content -LiteralPath $log -Value \"$(Get-Date -Format 'HH:mm:ss') $msg\" -Encoding UTF8 }\n"
        "Write-UpdLog \"start oldPid=$oldPid parentPid=$parentPid dst=$dst\"\n"
        "Get-ChildItem env: | Where-Object { $_.Name -like '_PYI_*' -or $_.Name -like '_MEIPASS*' } | Remove-Item -ErrorAction SilentlyContinue\n"
        "$env:PYINSTALLER_RESET_ENVIRONMENT = '1'\n"
        "for ($i = 0; $i -lt 50; $i++) {\n"
        "    $alive1 = Get-Process -Id $oldPid -ErrorAction SilentlyContinue\n"
        "    $alive2 = if ($parentPid -gt 0 -and $parentPid -ne $oldPid) { Get-Process -Id $parentPid -ErrorAction SilentlyContinue } else { $null }\n"
        "    if (-not $alive1 -and -not $alive2) { break }\n"
        "    Start-Sleep -Milliseconds 300\n"
        "}\n"
        "Start-Sleep -Milliseconds 350\n"
        "$copied = $false\n"
        "for ($j = 0; $j -lt 30; $j++) {\n"
        "    try {\n"
        "        Copy-Item -LiteralPath $src -Destination $dst -Force -ErrorAction Stop\n"
        "        $copied = $true\n"
        "        break\n"
        "    } catch {\n"
        "        Start-Sleep -Milliseconds 350\n"
        "    }\n"
        "}\n"
        "if ($copied) {\n"
        "    Write-UpdLog 'copied ok'\n"
        "    & icacls.exe $dst /setintegritylevel M | Out-Null\n"
        "    Remove-Item -LiteralPath $src -Force -ErrorAction SilentlyContinue\n"
        "    $workDir = Split-Path -Parent $dst\n"
        "    Start-Sleep -Milliseconds 250\n"
        "    Start-Process -FilePath $dst -WorkingDirectory $workDir\n"
        "    Write-UpdLog 'relaunched ok'\n"
        "} else {\n"
        "    Write-UpdLog 'copy failed after retries'\n"
        "}\n"
        "Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue\n"
    )


def spawn_replace_and_restart(new_exe: Path, target_exe: Path | None = None, old_pid: int | None = None) -> Path:
    """Launch a detached helper to replace the running EXE in place once this process exits."""
    if target_exe is None:
        if not getattr(sys, 'frozen', False):
            raise RuntimeError('当前为源码运行模式，无法覆盖 Python 解释器；请直接使用打包后的 摸鱼台球.exe。')
        target_exe = Path(sys.executable).resolve()
    pid = os.getpid() if old_pid is None else int(old_pid)
    # In PyInstaller --onefile mode, the parent bootloader holds the lock on target_exe until child exits.
    parent_pid = os.getppid() if (old_pid is None and getattr(sys, 'frozen', False)) else 0
    script_path = runtime_directory() / f'apply_update_{pid}.ps1'
    script_path.write_text(
        build_replace_script(Path(new_exe), Path(target_exe), pid, parent_pid=parent_pid),
        encoding='utf-8-sig',
    )
    subprocess.Popen(
        ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden',
         '-File', str(script_path)],
        env=_clean_pyinstaller_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    return script_path
