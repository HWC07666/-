"""Personal sticker library: built-in memes, static images, lightweight animated GIFs, clipboard & file import."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import struct
import time
import urllib.parse
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageGrab, ImageOps, ImageSequence

try:
    import win32clipboard
except ImportError:  # pragma: no cover
    win32clipboard = None

MAX_STATIC_DIM = 128
MAX_GIF_DIM = 112
MAX_GIF_FRAMES = 60
MAX_STATIC_BYTES = 45_000
MAX_GIF_BYTES = 260_000
MAX_PAYLOAD_B64 = 380_000

BUILTIN_STICKERS: tuple[tuple[str, str, str, tuple[int, int, int], tuple[int, int, int]], ...] = (
    ('builtin:steady', '稳了', '稳了!', (24, 96, 72), (105, 235, 180)),
    ('builtin:gg', '寄了', '寄了...', (120, 44, 52), (255, 180, 175)),
    ('builtin:boss', '老板来了', '老板来了!', (138, 72, 24), (255, 224, 128)),
    ('builtin:nice', '神杆', '神杆!', (34, 78, 134), (150, 224, 255)),
    ('builtin:moyu', '摸鱼中', '摸鱼中~', (46, 108, 92), (242, 210, 132)),
    ('builtin:youtry', '你行你上', '你行你上', (104, 54, 118), (248, 198, 255)),
)


@dataclass(frozen=True)
class StickerItem:
    sticker_id: str
    fmt: str  # 'png' | 'webp' | 'gif'
    b64: str
    label: str = ''
    builtin: bool = False
    added_at: float = 0.0


def _font(size: int):
    for path in ('C:/Windows/Fonts/msyhbd.ttc', 'C:/Windows/Fonts/msyh.ttc', 'C:/Windows/Fonts/segoeuib.ttf'):
        try:
            return ImageFont.truetype(path, max(10, size))
        except OSError:
            continue
    return ImageFont.load_default()


@lru_cache(maxsize=32)
def _render_builtin_bytes(key: str) -> bytes:
    meta = next((m for m in BUILTIN_STICKERS if m[0] == key), BUILTIN_STICKERS[0])
    _, _, caption, bg_col, accent = meta
    size = 128
    s = 2
    img = Image.new('RGBA', (size * s, size * s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = 8 * s
    draw.rounded_rectangle(
        (pad, pad, size * s - pad, size * s - pad),
        radius=26 * s,
        fill=(*bg_col, 248),
        outline=(*accent, 255),
        width=4 * s,
    )
    cx = size * s / 2
    # Cute expressive face / emblem on top half
    cy = size * s * 0.39
    r = 26 * s
    if key == 'builtin:steady':
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 222, 130, 255), outline=(40, 32, 20, 255), width=3 * s)
        # Sunglasses
        draw.rounded_rectangle((cx - r * 0.72, cy - r * 0.22, cx - r * 0.06, cy + r * 0.16), radius=4 * s, fill=(20, 24, 28, 255))
        draw.rounded_rectangle((cx + r * 0.06, cy - r * 0.22, cx + r * 0.72, cy + r * 0.16), radius=4 * s, fill=(20, 24, 28, 255))
        draw.line((cx - r * 0.08, cy - r * 0.05, cx + r * 0.08, cy - r * 0.05), fill=(20, 24, 28, 255), width=3 * s)
        draw.arc((cx - r * 0.35, cy + r * 0.12, cx + r * 0.35, cy + r * 0.56), 15, 165, fill=(40, 32, 20, 255), width=3 * s)
    elif key == 'builtin:gg':
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(232, 238, 246, 255), outline=(44, 48, 56, 255), width=3 * s)
        # X_X eyes
        for ox in (-r * 0.32, r * 0.32):
            draw.line((cx + ox - 7 * s, cy - 8 * s, cx + ox + 7 * s, cy + 4 * s), fill=(44, 48, 56, 255), width=3 * s)
            draw.line((cx + ox + 7 * s, cy - 8 * s, cx + ox - 7 * s, cy + 4 * s), fill=(44, 48, 56, 255), width=3 * s)
        draw.arc((cx - r * 0.34, cy + r * 0.28, cx + r * 0.34, cy + r * 0.7), 195, 345, fill=(44, 48, 56, 255), width=3 * s)
    elif key == 'builtin:boss':
        # Warning triangle + exclamation
        draw.polygon([(cx, cy - r * 1.05), (cx - r * 1.05, cy + r * 0.8), (cx + r * 1.05, cy + r * 0.8)],
                     fill=(255, 208, 66, 255), outline=(42, 24, 10, 255), width=3 * s)
        draw.rounded_rectangle((cx - 4 * s, cy - r * 0.45, cx + 4 * s, cy + r * 0.22), radius=3 * s, fill=(42, 24, 10, 255))
        draw.ellipse((cx - 4.5 * s, cy + r * 0.36, cx + 4.5 * s, cy + r * 0.62), fill=(42, 24, 10, 255))
    elif key == 'builtin:nice':
        # Glowing 8-ball with star sparks
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(20, 24, 28, 255), outline=(245, 250, 255, 240), width=3 * s)
        draw.ellipse((cx - r * 0.48, cy - r * 0.48, cx + r * 0.48, cy + r * 0.48), fill=(252, 252, 250, 255))
        draw.text((cx, cy), '8', font=_font(22 * s), anchor='mm', fill=(20, 24, 28, 255))
    elif key == 'builtin:moyu':
        # Cute golden fish silhouette
        draw.ellipse((cx - r * 0.95, cy - r * 0.56, cx + r * 0.55, cy + r * 0.56),
                     fill=(255, 198, 86, 255), outline=(72, 42, 16, 255), width=3 * s)
        draw.polygon([(cx + r * 0.42, cy), (cx + r * 1.05, cy - r * 0.55), (cx + r * 1.05, cy + r * 0.55)],
                     fill=(255, 174, 62, 255), outline=(72, 42, 16, 255), width=2 * s)
        draw.ellipse((cx - r * 0.58, cy - r * 0.16, cx - r * 0.36, cy + r * 0.06), fill=(30, 24, 20, 255))
    else:
        # Cheeky smirk face
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 218, 178, 255), outline=(48, 30, 24, 255), width=3 * s)
        draw.ellipse((cx - r * 0.38, cy - r * 0.18, cx - r * 0.18, cy + r * 0.04), fill=(34, 24, 22, 255))
        draw.ellipse((cx + r * 0.18, cy - r * 0.18, cx + r * 0.38, cy + r * 0.04), fill=(34, 24, 22, 255))
        draw.arc((cx - r * 0.28, cy + r * 0.06, cx + r * 0.42, cy + r * 0.48), 10, 155, fill=(48, 30, 24, 255), width=3 * s)

    # Bold caption at bottom
    fsize = 20 * s if len(caption) <= 3 else 17 * s
    draw.text((cx, size * s * 0.78), caption, font=_font(fsize), anchor='mm',
              fill=(255, 255, 255, 255), stroke_width=2 * s, stroke_fill=(14, 22, 20, 235))

    out = img.resize((size, size), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, format='PNG', optimize=True)
    return buf.getvalue()


def builtin_sticker_items() -> list[StickerItem]:
    items = []
    for key, label, _, _, _ in BUILTIN_STICKERS:
        raw = _render_builtin_bytes(key)
        items.append(StickerItem(
            sticker_id=key,
            fmt='png',
            b64=base64.b64encode(raw).decode('ascii'),
            label=label,
            builtin=True,
        ))
    return items


def _fit_size(w: int, h: int, max_dim: int) -> tuple[int, int]:
    if w <= max_dim and h <= max_dim:
        return max(1, w), max(1, h)
    scale = max_dim / max(1, max(w, h))
    return max(1, round(w * scale)), max(1, round(h * scale))


def _encode_animated_sequence(raw_frames: list[tuple[Image.Image, int]]) -> tuple[str, str, str]:
    """Encode up to 60 RGBA frames into compact Animated WebP (true 60 FPS / 16ms timing), with GIF fallback."""
    # Prefer Animated WebP: 5-6x smaller than GIF, full 24-bit color + alpha, exact 16ms (60 FPS) delays!
    for dim, quality in ((MAX_GIF_DIM, 78), (84, 68), (72, 58)):
        tw, th = _fit_size(raw_frames[0][0].width, raw_frames[0][0].height, dim)
        webp_frames = [
            fr.resize((tw, th), Image.Resampling.BILINEAR) if (tw, th) != fr.size else fr
            for fr, _ in raw_frames
        ]
        durations = [max(16, min(260, int(dur))) for _, dur in raw_frames]
        try:
            buf = io.BytesIO()
            webp_frames[0].save(
                buf,
                format='WEBP',
                save_all=True,
                append_images=webp_frames[1:],
                duration=durations,
                loop=0,
                quality=quality,
                method=2,
            )
            data = buf.getvalue()
            if len(data) <= MAX_GIF_BYTES:
                sid = hashlib.sha256(data).hexdigest()[:12]
                return sid, 'webp', base64.b64encode(data).decode('ascii')
        except Exception:
            break

    # GIF fallback if WebP encoder is unavailable or oversized
    for dim, colors in ((80, 128), (68, 96)):
        tw, th = _fit_size(raw_frames[0][0].width, raw_frames[0][0].height, dim)
        pal_frames = []
        durations = []
        has_any_trans = any(fr.getchannel('A').getextrema()[0] < 96 for fr, _ in raw_frames[:3])
        for fr, dur in raw_frames:
            resized = fr.resize((tw, th), Image.Resampling.BILINEAR) if (tw, th) != fr.size else fr
            pal = resized.convert('RGB').quantize(
                colors=min(255, colors),
                method=Image.Quantize.FASTOCTREE,
                dither=Image.Dither.NONE,
            )
            if has_any_trans:
                mask = resized.getchannel('A').point(lambda a: 255 if a < 96 else 0)
                pal.paste(255, mask)
            pal_frames.append(pal)
            durations.append(max(20, min(260, int(dur))))
        buf = io.BytesIO()
        save_kw = dict(
            format='GIF',
            save_all=True,
            append_images=pal_frames[1:],
            duration=durations,
            loop=0,
            disposal=2,
            optimize=True,
        )
        if has_any_trans:
            save_kw['transparency'] = 255
        pal_frames[0].save(buf, **save_kw)
        data = buf.getvalue()
        if len(data) <= MAX_GIF_BYTES:
            sid = hashlib.sha256(data).hexdigest()[:12]
            return sid, 'gif', base64.b64encode(data).decode('ascii')

    # Last-resort compact Animated WebP
    trimmed = raw_frames[::2][:30] or raw_frames[:30]
    tw, th = _fit_size(trimmed[0][0].width, trimmed[0][0].height, 64)
    wframes = [fr.resize((tw, th), Image.Resampling.BILINEAR) for fr, _ in trimmed]
    wdurs = [max(16, min(260, int(dur) * 2)) for _, dur in trimmed]
    buf = io.BytesIO()
    wframes[0].save(buf, format='WEBP', save_all=True, append_images=wframes[1:], duration=wdurs, loop=0, quality=52, method=2)
    data = buf.getvalue()
    sid = hashlib.sha256(data).hexdigest()[:12]
    return sid, 'webp', base64.b64encode(data).decode('ascii')


def _parse_webp_durations(raw: bytes) -> list[int]:
    """Read exact per-frame millisecond durations from WebP RIFF/ANMF chunks.

    Pillow's WebPImagePlugin often omits ``duration`` from ``frame.info`` during iteration,
    so reading the RIFF ANMF header directly guarantees exact 1:1 playback timing (e.g. 20ms = 50 FPS).
    """
    if len(raw) < 12 or raw[:4] != b'RIFF' or raw[8:12] != b'WEBP':
        return []
    durs: list[int] = []
    pos = 12
    total = len(raw)
    while pos + 8 <= total:
        tag = raw[pos:pos + 4]
        sz = struct.unpack('<I', raw[pos + 4:pos + 8])[0]
        if tag == b'ANMF' and pos + 8 + 15 <= total:
            ms = int.from_bytes(raw[pos + 8 + 12:pos + 8 + 15], 'little')
            durs.append(ms)
        pos += 8 + sz + (sz & 1)
    return durs


def encode_sticker_image(img: Image.Image, *, known_durations: list[int] | None = None) -> tuple[str, str, str]:
    """Encode a PIL Image (static or animated GIF/WebP up to 60 frames / 60 FPS) into ``(sticker_id, fmt, b64)``."""
    n_frames = int(getattr(img, 'n_frames', 1) or 1)
    is_animated = bool(getattr(img, 'is_animated', False) and n_frames > 1)

    if is_animated:
        # Read all frames sequentially so Pillow composites delta frames properly,
        # preserving original 60 FPS (16ms) frame timing up to MAX_GIF_FRAMES (60).
        all_frames: list[tuple[Image.Image, int]] = []
        for idx, frame in enumerate(ImageSequence.Iterator(img)):
            raw_dur = (
                known_durations[idx]
                if (known_durations and idx < len(known_durations) and known_durations[idx] > 0)
                else (frame.info.get('duration') or img.info.get('duration') or 33)
            )
            dur = max(16, min(250, int(raw_dur)))
            all_frames.append((frame.convert('RGBA'), dur))
            if len(all_frames) >= 240:
                break

        raw_frames: list[tuple[Image.Image, int]] = []
        if len(all_frames) <= MAX_GIF_FRAMES:
            raw_frames = all_frames
        else:
            # Uniform timeline sampling while accumulating skipped durations so playback speed stays 1:1
            total_n = len(all_frames)
            picks = [round(i * (total_n - 1) / (MAX_GIF_FRAMES - 1)) for i in range(MAX_GIF_FRAMES)]
            seen_idx = set()
            unique_picks = []
            for p in picks:
                if p not in seen_idx:
                    seen_idx.add(p)
                    unique_picks.append(p)
            for pos, start_idx in enumerate(unique_picks):
                end_idx = unique_picks[pos + 1] if pos + 1 < len(unique_picks) else total_n
                acc_dur = sum(all_frames[k][1] for k in range(start_idx, max(start_idx + 1, end_idx)))
                raw_frames.append((all_frames[start_idx][0], max(16, min(220, acc_dur))))

        if len(raw_frames) >= 2:
            return _encode_animated_sequence(raw_frames)

    # Static image path (preserves transparency when small enough)
    rgba = ImageOps.exif_transpose(img).convert('RGBA')
    has_alpha = rgba.getchannel('A').getextrema()[0] < 248

    for dim in (MAX_STATIC_DIM, 104, 88):
        tw, th = _fit_size(rgba.width, rgba.height, dim)
        resized = rgba.resize((tw, th), Image.Resampling.LANCZOS)
        if has_alpha:
            buf = io.BytesIO()
            resized.save(buf, format='PNG', optimize=True)
            data = buf.getvalue()
            if len(data) <= MAX_STATIC_BYTES:
                sid = hashlib.sha256(data).hexdigest()[:12]
                return sid, 'png', base64.b64encode(data).decode('ascii')
            # Try WebP with alpha (Pillow 13 supports WebP natively & produces tiny sharp files)
            try:
                wbuf = io.BytesIO()
                resized.save(wbuf, format='WEBP', quality=82, method=4)
                wdata = wbuf.getvalue()
                if len(wdata) <= MAX_STATIC_BYTES:
                    sid = hashlib.sha256(wdata).hexdigest()[:12]
                    return sid, 'webp', base64.b64encode(wdata).decode('ascii')
            except Exception:
                pass
        else:
            rgb = resized.convert('RGB')
            for q in (84, 72, 60):
                buf = io.BytesIO()
                rgb.save(buf, format='JPEG', quality=q, optimize=True)
                data = buf.getvalue()
                if len(data) <= MAX_STATIC_BYTES:
                    sid = hashlib.sha256(data).hexdigest()[:12]
                    return sid, 'jpg', base64.b64encode(data).decode('ascii')

    # Guaranteed fallback
    fallback = rgba.resize(_fit_size(rgba.width, rgba.height, 84), Image.Resampling.LANCZOS).convert('RGB')
    buf = io.BytesIO()
    fallback.save(buf, format='JPEG', quality=65, optimize=True)
    data = buf.getvalue()
    sid = hashlib.sha256(data).hexdigest()[:12]
    return sid, 'jpg', base64.b64encode(data).decode('ascii')


def encode_sticker_file(path: str | Path) -> tuple[str, str, str]:
    raw = Path(path).read_bytes()
    return encode_sticker_bytes(raw)


def encode_sticker_bytes(raw: bytes) -> tuple[str, str, str]:
    webp_durs = _parse_webp_durations(raw)
    with Image.open(io.BytesIO(raw)) as img:
        return encode_sticker_image(img, known_durations=webp_durs or None)


def _frames_similar(a: Image.Image, b: Image.Image) -> bool:
    """Fast check whether two small RGB frames are virtually identical."""
    if a.size != b.size:
        return False
    diff = ImageChops.difference(a, b)
    extrema = diff.getextrema()
    # extrema is ((minR, maxR), (minG, maxG), (minB, maxB))
    return all(hi <= 6 for _, hi in extrema)


def encode_sticker_frames(
    frames: list[Image.Image],
    durations_ms: list[int] | None = None,
) -> tuple[str, str, str]:
    """Encode a list of captured screen frames into a smooth 60-frame Animated WebP (or static image if still)."""
    if not frames:
        raise ValueError('未捕获到有效画面')
    durs = list(durations_ms) if durations_ms and len(durations_ms) == len(frames) else [33] * len(frames)

    merged_frames: list[Image.Image] = []
    merged_durs: list[int] = []
    prev_probe: Image.Image | None = None
    for fr, dur in zip(frames, durs):
        rgba = fr.convert('RGBA')
        probe = rgba.convert('RGB').resize((48, 48), Image.Resampling.BILINEAR)
        if prev_probe is not None and _frames_similar(prev_probe, probe):
            merged_durs[-1] = min(450, merged_durs[-1] + max(16, int(dur)))
        else:
            merged_frames.append(rgba)
            merged_durs.append(max(16, min(260, int(dur))))
            prev_probe = probe

    # If the captured sticker didn't animate at all, save as a sharper static sticker!
    if len(merged_frames) <= 1:
        return encode_sticker_image(merged_frames[0])

    if len(merged_frames) > MAX_GIF_FRAMES:
        total_n = len(merged_frames)
        picks = [round(i * (total_n - 1) / (MAX_GIF_FRAMES - 1)) for i in range(MAX_GIF_FRAMES)]
        seen_idx = set()
        uniq = []
        for p in picks:
            if p not in seen_idx:
                seen_idx.add(p)
                uniq.append(p)
        seq = []
        for pos, s_idx in enumerate(uniq):
            e_idx = uniq[pos + 1] if pos + 1 < len(uniq) else total_n
            seq.append((merged_frames[s_idx], max(16, min(260, sum(merged_durs[s_idx:max(s_idx + 1, e_idx)])))))
    else:
        seq = list(zip(merged_frames, merged_durs))

    return _encode_animated_sequence(seq)


_IMG_SRC_RE = re.compile(r'<img[^>]+src=["\']([^"\']+)["\']', re.IGNORECASE)
_MAX_IMPORT_FILE_BYTES = 25 * 1024 * 1024


def _extract_html_image_paths(html_bytes: bytes) -> list[Path]:
    """Extract local image file paths referenced by ``<img src="...">`` in Windows ``HTML Format``."""
    text = html_bytes.decode('utf-8', errors='ignore')
    paths: list[Path] = []
    seen: set[str] = set()
    for match in _IMG_SRC_RE.finditer(text):
        src = match.group(1).strip()
        if not src:
            continue
        candidate: str | None = None
        if src.lower().startswith('file:///'):
            raw_path = urllib.parse.unquote(src[8:])
            candidate = raw_path.replace('/', '\\')
        elif src.lower().startswith('file://'):
            raw_path = urllib.parse.unquote(src[7:])
            candidate = raw_path.replace('/', '\\')
        elif len(src) >= 3 and src[1] == ':' and src[2] in ('\\', '/'):
            candidate = urllib.parse.unquote(src)
        if candidate:
            key = candidate.lower()
            if key not in seen:
                seen.add(key)
                paths.append(Path(candidate))
    return paths


def _try_encode_path(path: Path) -> tuple[str, str, str] | None:
    """Open any local file (including extensionless WeChat cache files) if it is a valid image."""
    try:
        if not path.is_file():
            return None
        size = path.stat().st_size
        if size <= 0 or size > _MAX_IMPORT_FILE_BYTES:
            return None
        return encode_sticker_file(path)
    except Exception:
        return None


def import_from_clipboard() -> list[tuple[str, str, str]]:
    """Read image(s), animated GIFs, HTML ``<img>`` paths, or extensionless image files from Windows clipboard."""
    results: list[tuple[str, str, str]] = []

    if win32clipboard is not None:
        opened = False
        try:
            win32clipboard.OpenClipboard()
            opened = True

            # 1) CF_HDROP file list (QQ/WeChat copied sticker files — may have NO extension!)
            if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_HDROP):
                try:
                    dropped = win32clipboard.GetClipboardData(win32clipboard.CF_HDROP)
                    for entry in dropped or ():
                        encoded = _try_encode_path(Path(str(entry)))
                        if encoded is not None:
                            results.append(encoded)
                except Exception:
                    pass
            if results:
                return results

            # 2) Registered raw binary image formats (preserves animated GIF & PNG transparency)
            for fmt_name in ('GIF', 'image/gif', 'PNG', 'image/png', 'image/webp', 'JFIF', 'image/jpeg'):
                try:
                    fmt_id = win32clipboard.RegisterClipboardFormat(fmt_name)
                    if win32clipboard.IsClipboardFormatAvailable(fmt_id):
                        raw = win32clipboard.GetClipboardData(fmt_id)
                        if isinstance(raw, (bytes, bytearray)) and len(raw) > 8:
                            results.append(encode_sticker_bytes(bytes(raw)))
                            return results
                except Exception:
                    continue

            # 3) HTML Format (<img src="file:///..."> from QQ / WeChat / browsers)
            try:
                html_fmt = win32clipboard.RegisterClipboardFormat('HTML Format')
                if win32clipboard.IsClipboardFormatAvailable(html_fmt):
                    raw_html = win32clipboard.GetClipboardData(html_fmt)
                    if isinstance(raw_html, str):
                        raw_html = raw_html.encode('utf-8', errors='ignore')
                    if isinstance(raw_html, (bytes, bytearray)):
                        for p in _extract_html_image_paths(bytes(raw_html)):
                            encoded = _try_encode_path(p)
                            if encoded is not None:
                                results.append(encoded)
                        if results:
                            return results
            except Exception:
                pass
        except Exception:
            pass
        finally:
            if opened:
                try:
                    win32clipboard.CloseClipboard()
                except Exception:
                    pass

    # 4) Fallback: Pillow ImageGrab (handles CF_DIB / CF_DIBV5 / Win+Shift+S / Alt+A screenshots)
    clip = ImageGrab.grabclipboard()
    if isinstance(clip, Image.Image):
        results.append(encode_sticker_image(clip))
    elif isinstance(clip, list):
        for entry in clip:
            encoded = _try_encode_path(Path(str(entry)))
            if encoded is not None:
                results.append(encoded)
    return results


@lru_cache(maxsize=128)
def decode_sticker_frames(b64: str, max_size: int = 112) -> tuple[tuple[Image.Image, ...], tuple[int, ...]]:
    """Decode a base64 sticker into ``(rgba_frames, durations_ms)`` resized to fit ``max_size``."""
    raw = base64.b64decode(b64.encode('ascii'), validate=True)
    webp_durs = _parse_webp_durations(raw)
    frames: list[Image.Image] = []
    durations: list[int] = []
    with Image.open(io.BytesIO(raw)) as img:
        n_frames = int(getattr(img, 'n_frames', 1) or 1)
        if getattr(img, 'is_animated', False) and n_frames > 1:
            for idx, fr in enumerate(ImageSequence.Iterator(img)):
                if idx >= MAX_GIF_FRAMES:
                    break
                rgba = fr.convert('RGBA')
                tw, th = _fit_size(rgba.width, rgba.height, max_size)
                if (tw, th) != rgba.size:
                    rgba = rgba.resize((tw, th), Image.Resampling.BILINEAR)
                raw_dur = (
                    webp_durs[idx]
                    if (webp_durs and idx < len(webp_durs) and webp_durs[idx] > 0)
                    else (fr.info.get('duration') or img.info.get('duration') or 33)
                )
                dur = max(16, min(260, int(raw_dur)))
                frames.append(rgba)
                durations.append(dur)
        else:
            rgba = img.convert('RGBA')
            tw, th = _fit_size(rgba.width, rgba.height, max_size)
            if (tw, th) != rgba.size:
                rgba = rgba.resize((tw, th), Image.Resampling.LANCZOS)
            frames.append(rgba)
            durations.append(1000)
    return tuple(frames), tuple(durations)


class StickerStore:
    """Persistent user sticker repository stored under ``base_dir`` (deduplicated by content hash)."""

    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir)
        self.index_path = self.base_dir / 'index.json'
        self._custom: list[StickerItem] = []
        self._load()

    def _load(self):
        self._custom = []
        if not self.index_path.exists():
            return
        try:
            entries = json.loads(self.index_path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            return
        if not isinstance(entries, list):
            return
        seen = set()
        for row in entries:
            if not isinstance(row, dict):
                continue
            sid = str(row.get('id') or '').strip()
            fmt = str(row.get('fmt') or 'png').strip().lower()
            fname = str(row.get('file') or '').strip()
            if not sid or not fname or sid in seen:
                continue
            fpath = self.base_dir / fname
            if not fpath.is_file():
                continue
            try:
                raw = fpath.read_bytes()
            except OSError:
                continue
            seen.add(sid)
            self._custom.append(StickerItem(
                sticker_id=sid,
                fmt=fmt,
                b64=base64.b64encode(raw).decode('ascii'),
                label=str(row.get('label') or ''),
                builtin=False,
                added_at=float(row.get('added_at', 0.0) or 0.0),
            ))

    def _save_index(self):
        self.base_dir.mkdir(parents=True, exist_ok=True)
        payload = [
            {
                'id': item.sticker_id,
                'fmt': item.fmt,
                'file': f'{item.sticker_id}.{item.fmt}',
                'label': item.label,
                'added_at': item.added_at,
            }
            for item in self._custom
        ]
        self.index_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')

    def all_stickers(self) -> list[StickerItem]:
        """Custom stickers (newest first) followed by built-in stickers."""
        return list(self._custom) + builtin_sticker_items()

    def custom_stickers(self) -> list[StickerItem]:
        return list(self._custom)

    def has_sticker(self, sticker_id: str) -> bool:
        if sticker_id.startswith('builtin:'):
            return True
        return any(it.sticker_id == sticker_id for it in self._custom)

    def add_encoded(self, sticker_id: str, fmt: str, b64: str, label: str = '') -> tuple[StickerItem, bool]:
        """Persist an encoded sticker. Returns ``(item, newly_added)``."""
        if not sticker_id or not b64 or len(b64) > MAX_PAYLOAD_B64:
            raise ValueError('无效的表情包数据或文件过大')
        fmt = fmt.lower().strip()
        if fmt not in ('png', 'jpg', 'jpeg', 'webp', 'gif'):
            fmt = 'png'
        for existing in self._custom:
            if existing.sticker_id == sticker_id:
                return existing, False
        raw = base64.b64decode(b64.encode('ascii'), validate=True)
        # Re-hash raw bytes for strict dedup across peers
        canonical_id = hashlib.sha256(raw).hexdigest()[:12]
        for existing in self._custom:
            if existing.sticker_id == canonical_id:
                return existing, False
        self.base_dir.mkdir(parents=True, exist_ok=True)
        fpath = self.base_dir / f'{canonical_id}.{fmt}'
        fpath.write_bytes(raw)
        item = StickerItem(
            sticker_id=canonical_id,
            fmt=fmt,
            b64=b64,
            label=label[:16],
            builtin=False,
            added_at=time.time(),
        )
        self._custom.insert(0, item)
        self._save_index()
        return item, True

    def add_file(self, path: str | Path) -> tuple[StickerItem, bool]:
        sid, fmt, b64 = encode_sticker_file(path)
        return self.add_encoded(sid, fmt, b64, label=Path(path).stem[:16])

    def add_image(self, img: Image.Image, label: str = '') -> tuple[StickerItem, bool]:
        sid, fmt, b64 = encode_sticker_image(img)
        return self.add_encoded(sid, fmt, b64, label=label[:16])

    def add_frames(
        self,
        frames: list[Image.Image],
        durations_ms: list[int] | None = None,
        label: str = '',
    ) -> tuple[StickerItem, bool]:
        sid, fmt, b64 = encode_sticker_frames(frames, durations_ms)
        return self.add_encoded(sid, fmt, b64, label=label[:16])

    def add_from_clipboard(self) -> list[tuple[StickerItem, bool]]:
        encoded = import_from_clipboard()
        return [self.add_encoded(sid, fmt, b64) for sid, fmt, b64 in encoded]

    def remove(self, sticker_id: str) -> bool:
        for idx, item in enumerate(self._custom):
            if item.sticker_id == sticker_id:
                self._custom.pop(idx)
                fpath = self.base_dir / f'{item.sticker_id}.{item.fmt}'
                try:
                    fpath.unlink(missing_ok=True)
                except OSError:
                    pass
                self._save_index()
                return True
        return False
