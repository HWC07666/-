"""Player profile helpers: preset vector avatars, custom image encoding, and circular rendering."""
from __future__ import annotations

import base64
import io
import math
import random
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageTk

DEFAULT_AVATAR = 'preset:billiard8'
AI_AVATAR = 'preset:ai'
EMPTY_AVATAR = 'preset:empty'

POSITIVE_ADJECTIVES: tuple[str, ...] = (
    '阳光', '元气', '锦鲤', '幸运', '开心', '向阳', '星光', '明朗',
    '逐风', '顺遂', '暖阳', '清风', '满电', '喜悦', '飞扬', '灿烂',
)
POSITIVE_NOUNS: tuple[str, ...] = (
    '一杆清', '准星侠', '清台王', '球桌星', '好运杆', '台球手',
    '小太阳', '稳赢侠', '追光者', '连进王', '好手气', '顺风杆',
)


def random_positive_nickname(exclude: str = '') -> str:
    """Generate an upbeat, positive-energy Chinese billiard nickname (never reads OS username)."""
    for _ in range(12):
        candidate = random.choice(POSITIVE_ADJECTIVES) + random.choice(POSITIVE_NOUNS)
        if candidate != exclude:
            return candidate
    return '阳光一杆清'

MAX_CUSTOM_AVATAR_BYTES = 18000  # Keep LAN JSON frames lightweight (~3-8 KB typical).

# (key, label, bg_top, bg_accent, fg)
PRESET_AVATARS: tuple[tuple[str, str, tuple[int, int, int], tuple[int, int, int]], ...] = (
    ('billiard8', '黑8王', (28, 36, 44), (242, 202, 135)),
    ('cat', '摸鱼猫', (46, 98, 92), (255, 214, 153)),
    ('fox', '机智狐', (158, 72, 42), (255, 232, 198)),
    ('frog', '摸鱼蛙', (45, 118, 72), (190, 248, 168)),
    ('bear', '稳重熊', (98, 68, 52), (238, 208, 174)),
    ('star', '准星王', (44, 68, 138), (250, 218, 94)),
    ('crown', '台球帝', (114, 48, 94), (252, 214, 118)),
    ('bolt', '闪电杆', (34, 92, 126), (112, 240, 224)),
)
PRESET_KEYS = {item[0] for item in PRESET_AVATARS} | {'ai', 'empty'}


def sanitize_avatar(token: str | None) -> str:
    """Validate an avatar token ('preset:<key>' or 'b64:<base64>'), falling back to default."""
    if not isinstance(token, str):
        return DEFAULT_AVATAR
    raw = token.strip()
    if raw.startswith('preset:'):
        key = raw[7:].strip()
        if key in PRESET_KEYS:
            return f'preset:{key}'
        return DEFAULT_AVATAR
    if raw.startswith('b64:') and 16 < len(raw) <= 28000:
        return raw
    return DEFAULT_AVATAR


def encode_avatar_image(image: Image.Image, size: int = 72) -> str:
    """Center-crop a PIL image to a square and encode it as a compact LAN-safe ``b64:`` token."""
    rgb = ImageOps.exif_transpose(image).convert('RGBA')
    side = min(rgb.width, rgb.height)
    left = (rgb.width - side) // 2
    top = (rgb.height - side) // 2
    cropped = rgb.crop((left, top, left + side, top + side))
    resized = cropped.resize((size, size), Image.Resampling.LANCZOS)

    # Flatten onto dark emerald background for crisp JPEG compression at tiny size.
    bg = Image.new('RGB', (size, size), (21, 38, 35))
    bg.paste(resized, (0, 0), resized.getchannel('A'))

    for quality in (84, 72, 60, 48):
        buf = io.BytesIO()
        bg.save(buf, format='JPEG', quality=quality, optimize=True)
        raw = buf.getvalue()
        if len(raw) <= MAX_CUSTOM_AVATAR_BYTES:
            return 'b64:' + base64.b64encode(raw).decode('ascii')

    # Last-resort smaller size
    small = bg.resize((48, 48), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    small.save(buf, format='JPEG', quality=55, optimize=True)
    return 'b64:' + base64.b64encode(buf.getvalue()).decode('ascii')


def load_avatar_from_file(path: str | Path) -> str:
    """Read a user-selected image file and return its compact ``b64:`` avatar token."""
    with Image.open(path) as img:
        return encode_avatar_image(img)


def _font(size: int, bold: bool = True):
    candidates = (
        'C:/Windows/Fonts/msyhbd.ttc' if bold else 'C:/Windows/Fonts/msyh.ttc',
        'C:/Windows/Fonts/segoeuib.ttf' if bold else 'C:/Windows/Fonts/segoeui.ttf',
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, max(8, size))
        except OSError:
            continue
    return ImageFont.load_default()


def _draw_preset(key: str, size: int) -> Image.Image:
    """Render a crisp 3x supersampled preset avatar onto a square RGBA canvas."""
    s = 3
    dim = size * s
    img = Image.new('RGBA', (dim, dim), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx = cy = dim / 2
    r = dim * 0.48

    if key == 'empty':
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(26, 44, 40, 255))
        head_r = r * 0.28
        draw.ellipse((cx - head_r, cy - r * 0.42, cx + head_r, cy - r * 0.42 + head_r * 2),
                     fill=(92, 122, 114, 210))
        draw.pieslice((cx - r * 0.56, cy + r * 0.14, cx + r * 0.56, cy + r * 1.15),
                      180, 360, fill=(92, 122, 114, 210))
        return img.resize((size, size), Image.Resampling.LANCZOS)

    if key == 'ai':
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(28, 54, 72, 255))
        # Cute sleek robot face
        bw, bh = r * 0.62, r * 0.46
        draw.rounded_rectangle((cx - bw, cy - bh * 0.85, cx + bw, cy + bh * 1.05),
                               radius=r * 0.22, fill=(214, 236, 248, 255), outline=(105, 221, 179, 255), width=s * 2)
        draw.line((cx, cy - bh * 0.85, cx, cy - r * 0.72), fill=(250, 204, 21, 255), width=s * 2)
        draw.ellipse((cx - s * 3.5, cy - r * 0.78 - s * 3.5, cx + s * 3.5, cy - r * 0.78 + s * 3.5),
                     fill=(250, 204, 21, 255))
        eye_r = r * 0.13
        draw.ellipse((cx - r * 0.26 - eye_r, cy - r * 0.05 - eye_r, cx - r * 0.26 + eye_r, cy - r * 0.05 + eye_r),
                     fill=(20, 42, 54, 255))
        draw.ellipse((cx + r * 0.26 - eye_r, cy - r * 0.05 - eye_r, cx + r * 0.26 + eye_r, cy - r * 0.05 + eye_r),
                     fill=(20, 42, 54, 255))
        draw.rounded_rectangle((cx - r * 0.24, cy + r * 0.22, cx + r * 0.24, cy + r * 0.34),
                               radius=r * 0.06, fill=(45, 168, 134, 255))
        return img.resize((size, size), Image.Resampling.LANCZOS)

    meta = next((item for item in PRESET_AVATARS if item[0] == key), PRESET_AVATARS[0])
    _, _, bg_col, fg_col = meta
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(*bg_col, 255))
    # Subtle top-left gloss
    gloss = Image.new('RGBA', (dim, dim), (0, 0, 0, 0))
    ImageDraw.Draw(gloss).ellipse(
        (cx - r * 0.75, cy - r * 0.92, cx + r * 0.55, cy + r * 0.18),
        fill=(255, 255, 255, 28),
    )
    img = Image.alpha_composite(img, gloss)
    draw = ImageDraw.Draw(img)

    if key == 'billiard8':
        br = r * 0.74
        draw.ellipse((cx - br, cy - br, cx + br, cy + br), fill=(18, 22, 26, 255),
                     outline=(236, 244, 248, 210), width=max(2, s))
        ir = br * 0.48
        draw.ellipse((cx - ir, cy - ir, cx + ir, cy + ir), fill=(252, 252, 250, 255))
        draw.text((cx, cy), '8', font=_font(round(ir * 1.45)), anchor='mm', fill=(18, 22, 26, 255))
    elif key == 'cat':
        # Ears
        draw.polygon([(cx - r * 0.54, cy - r * 0.1), (cx - r * 0.44, cy - r * 0.68), (cx - r * 0.08, cy - r * 0.35)],
                     fill=(*fg_col, 255))
        draw.polygon([(cx + r * 0.54, cy - r * 0.1), (cx + r * 0.44, cy - r * 0.68), (cx + r * 0.08, cy - r * 0.35)],
                     fill=(*fg_col, 255))
        # Face
        draw.ellipse((cx - r * 0.56, cy - r * 0.44, cx + r * 0.56, cy + r * 0.56), fill=(*fg_col, 255))
        # Eyes & nose
        er = r * 0.09
        draw.ellipse((cx - r * 0.22 - er, cy - r * 0.05 - er, cx - r * 0.22 + er, cy - r * 0.05 + er), fill=(32, 30, 30, 255))
        draw.ellipse((cx + r * 0.22 - er, cy - r * 0.05 - er, cx + r * 0.22 + er, cy - r * 0.05 + er), fill=(32, 30, 30, 255))
        draw.polygon([(cx, cy + r * 0.15), (cx - r * 0.09, cy + r * 0.04), (cx + r * 0.09, cy + r * 0.04)],
                     fill=(228, 118, 124, 255))
    elif key == 'fox':
        draw.polygon([(cx - r * 0.58, cy - r * 0.08), (cx - r * 0.48, cy - r * 0.72), (cx - r * 0.08, cy - r * 0.32)],
                     fill=(242, 134, 62, 255))
        draw.polygon([(cx + r * 0.58, cy - r * 0.08), (cx + r * 0.48, cy - r * 0.72), (cx + r * 0.08, cy - r * 0.32)],
                     fill=(242, 134, 62, 255))
        draw.polygon([(cx - r * 0.58, cy - r * 0.1), (cx + r * 0.58, cy - r * 0.1), (cx, cy + r * 0.62)],
                     fill=(242, 134, 62, 255))
        draw.polygon([(cx - r * 0.36, cy + r * 0.08), (cx + r * 0.36, cy + r * 0.08), (cx, cy + r * 0.62)],
                     fill=(*fg_col, 255))
        er = r * 0.08
        draw.ellipse((cx - r * 0.2 - er, cy - r * 0.04 - er, cx - r * 0.2 + er, cy - r * 0.04 + er), fill=(26, 22, 20, 255))
        draw.ellipse((cx + r * 0.2 - er, cy - r * 0.04 - er, cx + r * 0.2 + er, cy - r * 0.04 + er), fill=(26, 22, 20, 255))
        draw.ellipse((cx - r * 0.09, cy + r * 0.44, cx + r * 0.09, cy + r * 0.60), fill=(26, 22, 20, 255))
    elif key == 'frog':
        # Pop-up eyes
        draw.ellipse((cx - r * 0.52, cy - r * 0.62, cx - r * 0.08, cy - r * 0.18), fill=(122, 214, 118, 255))
        draw.ellipse((cx + r * 0.08, cy - r * 0.62, cx + r * 0.52, cy - r * 0.18), fill=(122, 214, 118, 255))
        draw.ellipse((cx - r * 0.44, cy - r * 0.54, cx - r * 0.16, cy - r * 0.26), fill=(255, 255, 255, 255))
        draw.ellipse((cx + r * 0.16, cy - r * 0.54, cx + r * 0.44, cy - r * 0.26), fill=(255, 255, 255, 255))
        draw.ellipse((cx - r * 0.35, cy - r * 0.45, cx - r * 0.23, cy - r * 0.33), fill=(20, 26, 22, 255))
        draw.ellipse((cx + r * 0.23, cy - r * 0.45, cx + r * 0.35, cy - r * 0.33), fill=(20, 26, 22, 255))
        draw.ellipse((cx - r * 0.62, cy - r * 0.34, cx + r * 0.62, cy + r * 0.54), fill=(122, 214, 118, 255))
        draw.arc((cx - r * 0.34, cy - r * 0.02, cx + r * 0.34, cy + r * 0.36), 15, 165, fill=(28, 66, 36, 255), width=s * 2)
    elif key == 'bear':
        draw.ellipse((cx - r * 0.62, cy - r * 0.62, cx - r * 0.2, cy - r * 0.2), fill=(166, 114, 78, 255))
        draw.ellipse((cx + r * 0.2, cy - r * 0.62, cx + r * 0.62, cy - r * 0.2), fill=(166, 114, 78, 255))
        draw.ellipse((cx - r * 0.56, cy - r * 0.46, cx + r * 0.56, cy + r * 0.56), fill=(166, 114, 78, 255))
        draw.ellipse((cx - r * 0.26, cy + r * 0.02, cx + r * 0.26, cy + r * 0.42), fill=(*fg_col, 255))
        er = r * 0.08
        draw.ellipse((cx - r * 0.22 - er, cy - r * 0.08 - er, cx - r * 0.22 + er, cy - r * 0.08 + er), fill=(28, 20, 16, 255))
        draw.ellipse((cx + r * 0.22 - er, cy - r * 0.08 - er, cx + r * 0.22 + er, cy - r * 0.08 + er), fill=(28, 20, 16, 255))
        draw.ellipse((cx - r * 0.11, cy + r * 0.06, cx + r * 0.11, cy + r * 0.22), fill=(46, 30, 22, 255))
    elif key == 'star':
        pts = []
        for i in range(10):
            ang = math.radians(-90 + i * 36)
            rad = r * 0.66 if i % 2 == 0 else r * 0.3
            pts.append((cx + math.cos(ang) * rad, cy + math.sin(ang) * rad))
        draw.polygon(pts, fill=(*fg_col, 255))
    elif key == 'crown':
        pts = [
            (cx - r * 0.56, cy + r * 0.34),
            (cx - r * 0.62, cy - r * 0.24),
            (cx - r * 0.24, cy + r * 0.02),
            (cx, cy - r * 0.46),
            (cx + r * 0.24, cy + r * 0.02),
            (cx + r * 0.62, cy - r * 0.24),
            (cx + r * 0.56, cy + r * 0.34),
        ]
        draw.polygon(pts, fill=(*fg_col, 255))
        draw.rounded_rectangle((cx - r * 0.56, cy + r * 0.36, cx + r * 0.56, cy + r * 0.52),
                               radius=r * 0.06, fill=(*fg_col, 255))
    elif key == 'bolt':
        pts = [
            (cx + r * 0.14, cy - r * 0.64),
            (cx - r * 0.42, cy + r * 0.06),
            (cx - r * 0.02, cy + r * 0.06),
            (cx - r * 0.18, cy + r * 0.64),
            (cx + r * 0.44, cy - r * 0.08),
            (cx + r * 0.04, cy - r * 0.08),
        ]
        draw.polygon(pts, fill=(*fg_col, 255))

    return img.resize((size, size), Image.Resampling.LANCZOS)


def _decode_custom(token: str, size: int) -> Image.Image | None:
    try:
        raw = base64.b64decode(token[4:].encode('ascii'), validate=True)
        with Image.open(io.BytesIO(raw)) as img:
            rgba = img.convert('RGBA')
        side = min(rgba.width, rgba.height)
        left = (rgba.width - side) // 2
        top = (rgba.height - side) // 2
        return rgba.crop((left, top, left + side, top + side)).resize((size, size), Image.Resampling.LANCZOS)
    except Exception:
        return None


def _parse_hex_color(color: str | tuple[int, int, int] | None) -> tuple[int, int, int, int] | None:
    if color is None:
        return None
    if isinstance(color, tuple):
        if len(color) == 3:
            return (*color, 255)
        return color[:4]
    c = color.strip().lstrip('#')
    if len(c) == 6:
        return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), 255)
    return None


@lru_cache(maxsize=256)
def render_avatar(
    token: str = DEFAULT_AVATAR,
    size: int = 44,
    border_color: str | tuple[int, int, int] | None = None,
    border_width: int = 2,
    bg_hex: str | None = None,
) -> Image.Image:
    """Render a circular RGBA (or RGB if ``bg_hex`` set) avatar image with optional ring border."""
    size = max(16, int(size))
    clean = sanitize_avatar(token)
    if clean.startswith('b64:'):
        base = _decode_custom(clean, size)
        if base is None:
            base = _draw_preset('billiard8', size)
    else:
        base = _draw_preset(clean[7:], size)

    # Anti-aliased circular clip (3x mask downscaled)
    s = 3
    big_mask = Image.new('L', (size * s, size * s), 0)
    pad = max(0, border_width) * s
    ImageDraw.Draw(big_mask).ellipse((pad, pad, size * s - pad - 1, size * s - pad - 1), fill=255)
    mask = big_mask.resize((size, size), Image.Resampling.LANCZOS)

    out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    out.paste(base, (0, 0), mask)

    ring = _parse_hex_color(border_color)
    if ring is not None and border_width > 0:
        ring_big = Image.new('RGBA', (size * s, size * s), (0, 0, 0, 0))
        rdraw = ImageDraw.Draw(ring_big)
        w = max(1, border_width) * s
        rdraw.ellipse((w // 2, w // 2, size * s - w // 2 - 1, size * s - w // 2 - 1),
                      outline=ring, width=w)
        out = Image.alpha_composite(out, ring_big.resize((size, size), Image.Resampling.LANCZOS))

    if bg_hex is not None:
        bg_rgba = _parse_hex_color(bg_hex) or (14, 26, 24, 255)
        flat = Image.new('RGB', (size, size), bg_rgba[:3])
        flat.paste(out, (0, 0), out.getchannel('A'))
        return flat
    return out


def avatar_photo(
    token: str,
    size: int,
    master,
    *,
    border_color: str | None = None,
    border_width: int = 2,
    bg_hex: str | None = None,
) -> ImageTk.PhotoImage:
    """Create a Tk PhotoImage for a circular avatar composited onto ``bg_hex``."""
    img = render_avatar(token, size, border_color=border_color, border_width=border_width, bg_hex=bg_hex)
    return ImageTk.PhotoImage(img, master=master)
