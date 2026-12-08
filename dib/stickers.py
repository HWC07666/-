"""Personal sticker library: built-in memes, static images, lightweight animated GIFs, clipboard & file import."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageGrab, ImageOps, ImageSequence

MAX_STATIC_DIM = 128
MAX_GIF_DIM = 96
MAX_GIF_FRAMES = 18
MAX_STATIC_BYTES = 45_000
MAX_GIF_BYTES = 180_000
MAX_PAYLOAD_B64 = 260_000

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


def encode_sticker_image(img: Image.Image) -> tuple[str, str, str]:
    """Encode a PIL Image (static or animated GIF) into ``(sticker_id, fmt, b64)``.

    Animated GIFs preserve motion up to :data:`MAX_GIF_FRAMES` frames at compact size;
    static images preserve alpha as PNG/WebP or compact JPEG.
    """
    n_frames = int(getattr(img, 'n_frames', 1) or 1)
    is_animated = bool(getattr(img, 'is_animated', False) and n_frames > 1)

    if is_animated:
        raw_frames: list[tuple[Image.Image, int]] = []
        step = max(1, (n_frames + MAX_GIF_FRAMES - 1) // MAX_GIF_FRAMES)
        for idx, frame in enumerate(ImageSequence.Iterator(img)):
            if idx % step != 0:
                continue
            dur = int(frame.info.get('duration', 90) or 90) * step
            dur = max(55, min(280, dur))
            raw_frames.append((frame.convert('RGBA'), dur))
            if len(raw_frames) >= MAX_GIF_FRAMES:
                break

        if len(raw_frames) >= 2:
            for dim in (MAX_GIF_DIM, 80, 68):
                tw, th = _fit_size(raw_frames[0][0].width, raw_frames[0][0].height, dim)
                pal_frames = []
                durations = []
                for fr, dur in raw_frames:
                    resized = fr.resize((tw, th), Image.Resampling.LANCZOS)
                    # Convert RGBA -> palette with clean transparency index 255
                    alpha = resized.getchannel('A')
                    pal = resized.convert('RGB').quantize(colors=255, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.FLOYDSTEINBERG)
                    mask = alpha.point(lambda a: 255 if a < 96 else 0)
                    pal.paste(255, mask)
                    pal_frames.append(pal)
                    durations.append(dur)
                buf = io.BytesIO()
                pal_frames[0].save(
                    buf,
                    format='GIF',
                    save_all=True,
                    append_images=pal_frames[1:],
                    duration=durations,
                    loop=0,
                    transparency=255,
                    disposal=2,
                    optimize=True,
                )
                data = buf.getvalue()
                if len(data) <= MAX_GIF_BYTES:
                    sid = hashlib.sha256(data).hexdigest()[:12]
                    return sid, 'gif', base64.b64encode(data).decode('ascii')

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
    with Image.open(path) as img:
        return encode_sticker_image(img)


def import_from_clipboard() -> list[tuple[str, str, str]]:
    """Read image(s) or copied image file path(s) from the Windows clipboard."""
    clip = ImageGrab.grabclipboard()
    results: list[tuple[str, str, str]] = []
    if isinstance(clip, Image.Image):
        results.append(encode_sticker_image(clip))
    elif isinstance(clip, list):
        for entry in clip:
            p = Path(str(entry))
            if p.is_file() and p.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp'):
                try:
                    results.append(encode_sticker_file(p))
                except Exception:
                    continue
    return results


@lru_cache(maxsize=128)
def decode_sticker_frames(b64: str, max_size: int = 112) -> tuple[tuple[Image.Image, ...], tuple[int, ...]]:
    """Decode a base64 sticker into ``(rgba_frames, durations_ms)`` resized to fit ``max_size``."""
    raw = base64.b64decode(b64.encode('ascii'), validate=True)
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
                    rgba = rgba.resize((tw, th), Image.Resampling.LANCZOS)
                dur = max(55, min(300, int(fr.info.get('duration', 95) or 95)))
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
