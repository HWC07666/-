"""Drawing helpers for the table, the balls, the pockets and the cue.

Every function returns Pillow ``RGBA`` images that are blitted as per-pixel
alpha layered windows by the shell.
"""
import math

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .eight_ball import MODE_8BALL_LAN, MODE_CLASSIC, ball_color, ball_group


def _credit_font(size):
    try:
        return ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', size)
    except OSError:
        return ImageFont.load_default(size)


def _bold_number_font(size):
    for path in ('C:/Windows/Fonts/segoeuib.ttf', 'C:/Windows/Fonts/arialbd.ttf', 'C:/Windows/Fonts/msyhbd.ttc'):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return _credit_font(size)


def round_actions_layout(table):
    """Button drawing and hit testing share the same desktop-client rectangles."""
    size = max(12, min(22, round(table.height / 40)))
    mode = getattr(table, 'mode', MODE_CLASSIC)
    if mode == MODE_8BALL_LAN:
        specs = (('again', '再来一局'), ('leave_room', '离开房间'), ('change_mode', '更换模式'))
    elif mode != MODE_CLASSIC:
        specs = (('again', '再来一局'), ('change_mode', '更换模式'), ('standby', '返回待机'))
    else:
        specs = (('again', '再来一局'), ('quit', '退出游戏'))
    count = len(specs)
    width = size * (7 if count >= 3 else 8)
    height, gap = size * 3, size
    total_w = width * count + gap * (count - 1)
    left, top, right, bottom = table.bounds
    x = round((left + right - total_w) / 2)
    y = round((top + bottom - height) / 2)
    rows = tuple(
        (action, label, (x + i * (width + gap), y, x + i * (width + gap) + width, y + height))
        for i, (action, label) in enumerate(specs)
    )
    return size, rows


def round_actions_art(table, hovered=None, pressed=None, headline=''):
    size, rows = round_actions_layout(table)
    bx0, by0 = rows[0][2][:2]
    bx1, by1 = rows[-1][2][2], rows[-1][2][3]
    font = _credit_font(size)
    banner_h = 0
    banner_w = bx1 - bx0
    banner_font = None
    if headline:
        banner_font = _credit_font(max(14, round(size * 1.15)))
        measure = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
        box = measure.textbbox((0, 0), headline, font=banner_font)
        text_w = box[2] - box[0]
        text_h = box[3] - box[1]
        banner_w = max(banner_w, text_w + size * 3)
        banner_h = text_h + size * 2
    gap = size if headline else 0
    ox = round((bx0 + bx1 - banner_w) / 2)
    oy = by0 - banner_h - gap
    frame = Image.new('RGBA', (banner_w, (by1 - by0) + banner_h + gap))
    draw = ImageDraw.Draw(frame)
    if headline and banner_font is not None:
        draw.rounded_rectangle(
            (0, 0, banner_w - 1, banner_h - 1),
            radius=size // 2,
            fill=(14, 28, 25, 244),
            outline=(242, 202, 135, 235),
            width=2,
        )
        draw.text((banner_w / 2, banner_h / 2), headline, font=banner_font, anchor='mm', fill=(246, 224, 166, 255))
    for action, text, (left, top, right, bottom) in rows:
        if action == 'again':
            fill = (105, 221, 179) if hovered != action else (134, 239, 199)
            color = (12, 39, 31)
        else:
            fill = (25, 49, 43) if hovered != action else (40, 71, 62)
            color = (231, 248, 240)
        if pressed == action:
            fill = tuple(round(channel * .85) for channel in fill)
        draw.rounded_rectangle((left - ox, top - oy, right - ox - 1, bottom - oy - 1),
                               radius=size // 2, fill=(*fill, 248), outline=(107, 165, 143, 230))
        draw.text(((left + right) / 2 - ox, (top + bottom) / 2 - oy), text,
                  font=font, anchor='mm', fill=color)
    return frame, ox, oy


def credit_layout(table, credit):
    """Share the text positions and hit rectangles in desktop coordinates."""
    left, top, right, bottom = table.bounds
    font = _credit_font(round(max(11, table.height / 66)))
    margin = table.work_area[3] - bottom if table.desktop else 0
    lines = credit.splitlines()
    cx = left + table.width * .75
    cy = bottom + max(14, margin * .46)
    draw = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    boxes = [draw.textbbox((0, 0), line, font=font, anchor='mm', stroke_width=1) for line in lines]
    heights = [box[3] - box[1] + 6 for box in boxes]
    total = sum(heights) + 2 * (len(lines) - 1)
    cursor = bottom + (margin - total) / 2
    rows = []
    for index, line in enumerate(lines):
        y = cy if len(lines) == 1 else cursor + 3 - boxes[index][1]
        rect = draw.textbbox((cx, y), line, font=font, anchor='mm', stroke_width=1)
        rows.append((line, cx, y, (rect[0] - 3, rect[1] - 3, rect[2] + 3, rect[3] + 3)))
        cursor += heights[index] + 2
    return font, rows


def table_art(table, wallpaper=None, credit=None, pockets=True):
    """Draw the table frame and pockets; returns ``(frame, origin_x, origin_y)``.

    ``credit`` is a short source line drawn faintly in the margin below the table, between two
    pockets, so recordings of the game keep their origin.
    """
    left, top, right, bottom = table.bounds
    width = right - left
    height = bottom - top
    pad = math.ceil(table.pocket_radius) + 5
    origin_x, origin_y = left - pad, top - pad
    minimal = table.desktop and table.manual
    if table.desktop:
        origin_x, origin_y, outer_right, outer_bottom = table.work_area
        frame = Image.new('RGBA', (outer_right - origin_x, outer_bottom - origin_y),
                          (8, 26, 25, 40 if minimal else 57))
    else:
        frame = Image.new('RGBA', (width + 2 * pad + 1, height + 2 * pad + 1))
    draw = ImageDraw.Draw(frame)
    rail = max(9, min(22, pad // 2))
    x0 = left - origin_x
    y0 = top - origin_y
    if not minimal:
        draw.rounded_rectangle((x0 - rail, y0 - rail, x0 + width + rail, y0 + height + rail), radius=rail * 2,
                               fill=(75, 51, 38, 178 if table.desktop else 238),
                               outline=(202, 149, 91, 200 if table.desktop else 244), width=3)
    felt = (0, 0, 0, 0) if table.desktop else (14, 82, 63, 156)
    if wallpaper is not None:
        blur = wallpaper.filter(ImageFilter.GaussianBlur(radius=max(10, height / 55)))
        frame.paste(blur.crop((x0, y0, x0 + width + 1, y0 + height + 1)), (x0, y0))
        felt = None
    draw.rectangle((x0, y0, x0 + width, y0 + height), fill=felt,
                   outline=(105, 221, 179, 184) if minimal else (61, 155, 120, 168 if table.desktop else 238),
                   width=3 if minimal else 5)
    # Leave the pocket openings clear so the rail never crosses a basket's mouth.
    for px, py in table.pockets:
        x, y, r = px - origin_x, py - origin_y, table.pocket_radius
        draw.ellipse((x - r, y - r, x + r, y + r), fill=(0, 0, 0, 0))
    if pockets:
        r = round(table.pocket_radius)
        for px, py in table.pockets:
            x, y = px - origin_x, py - origin_y
            draw.ellipse((x - r, y - r, x + r, y + r),
                         fill=(11, 22, 21, 100 if minimal else 248),
                         outline=(105, 221, 179, 105) if minimal else (153, 116, 77, 255),
                         width=2 if minimal else 3)
            inset = r * .23
            draw.ellipse((x - r + inset, y - r + inset, x + r - inset, y + r - inset),
                         fill=(4, 10, 11, 120 if minimal else 255))
    if credit:
        font, rows = credit_layout(table, credit)
        for line, cx, cy, _ in rows:
            draw.text((cx - origin_x, cy - origin_y), line, font=font, anchor='mm',
                      fill=(255, 255, 255, 140), stroke_width=1, stroke_fill=(0, 0, 0, 90))
    return frame, origin_x, origin_y


def pocket_art(table, source):
    """Place the native Shell recycle-bin artwork at the six pocket centres."""
    pad = max(math.ceil(table.pocket_radius), math.ceil(max(source.size) / 2)) + 5
    left, top, right, bottom = table.bounds
    ox, oy = left - pad, top - pad
    frame = Image.new('RGBA', (right - left + 2 * pad + 1, bottom - top + 2 * pad + 1))
    bounds = source.getchannel('A').getbbox()
    if not bounds:
        raise RuntimeError('Windows 返回了空的回收站图标')
    # Keep the Shell image's native desktop size and transparent margins.
    icon = source
    for px, py in table.pockets:
        frame.alpha_composite(icon, (round(px - ox - icon.width / 2),
                                     round(py - oy - icon.height / 2)))
    return frame, ox, oy



def charge_art(percent, font, falling=False):
    """Compact power meter with a full track, percentage and cycle direction."""
    percent = max(0, min(100, percent))
    pad = max(4, font.size // 2)
    width, height = font.size * 10, font.size * 3
    frame = Image.new('RGBA', (width, height))
    draw = ImageDraw.Draw(frame)
    draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=pad,
                           fill=(13, 25, 23, 244), outline=(74, 105, 94, 220))
    label_y = pad + font.size // 2
    draw.text((pad, label_y), '力度', font=font, anchor='lm', fill=(222, 238, 231))
    draw.text((width - pad, label_y), f'{percent}%', font=font, anchor='rm', fill=(133, 242, 198))
    # A drawn chevron avoids depending on arrow glyphs in the selected font.
    cx, cy = width // 2, label_y
    direction = 1 if falling else -1
    span = max(2, font.size // 5)
    draw.line(((cx - span, cy - direction * span), (cx, cy + direction * span),
               (cx + span, cy - direction * span)), fill=(133, 242, 198), width=2)
    left, right = pad, width - pad - 1
    bottom = height - pad - 1
    top = bottom - pad + 1
    draw.rounded_rectangle((left, top, right, bottom), radius=pad // 2,
                           fill=(49, 76, 70), outline=(71, 99, 89))
    fill_width = round((right - left + 1) * percent / 100)
    if fill_width:
        draw.rounded_rectangle((left, top, left + fill_width - 1, bottom),
                               radius=min(pad, fill_width) // 2, fill=(111, 239, 185))
    return frame


# Bright strokes with a dark casing on dark felt, deep strokes with a white casing on bright
# wallpapers. The casing keeps the dashes readable whatever the background does.
GUIDE_DARK = {'incoming': (240, 252, 247, 245), 'white': (150, 205, 255, 250), 'target': (108, 245, 183, 250),
              'illegal': (255, 108, 108, 250), 'casing': (4, 14, 13, 190)}
GUIDE_LIGHT = {'incoming': (26, 42, 48, 245), 'white': (10, 70, 168, 250), 'target': (0, 118, 68, 250),
               'illegal': (204, 28, 36, 250), 'casing': (255, 255, 255, 215)}
BRIGHT_BACKGROUND = 150
GUIDE_SCALE = 2
DASH, GAP = 12, 8


def guide_palette(luma, start, end):
    """Pick the light or dark palette from the wallpaper brightness along one guide line."""
    if luma is None:
        return GUIDE_DARK
    samples = [luma(start[0] + (end[0] - start[0]) * t / 4, start[1] + (end[1] - start[1]) * t / 4)
               for t in range(5)]
    samples = [value for value in samples if value is not None]
    if samples and sum(samples) / len(samples) > BRIGHT_BACKGROUND:
        return GUIDE_LIGHT
    return GUIDE_DARK


def guide_art(lines, circles=(), luma=None):
    """Draw the aiming preview; returns ``(frame, origin_x, origin_y)``.

    ``lines`` are ``(role, start, end)`` dashed paths. ``circles`` are ``(role, centre, radius)``
    collision circles, drawn faintly: ``ghost`` is the cue ball at the moment of contact and
    ``target`` the ball it will hit. ``luma(x, y)`` returns the wallpaper brightness (0-255)
    under a point, or ``None``, and selects a palette that contrasts with it.
    """
    xs = [point[0] for _, start, end in lines for point in (start, end)]
    ys = [point[1] for _, start, end in lines for point in (start, end)]
    for _, (cx, cy), radius in circles:
        xs += [cx - radius, cx + radius]
        ys += [cy - radius, cy + radius]
    pad = 9
    left, top = min(xs) - pad, min(ys) - pad
    width = math.ceil((max(xs) - left + pad) / 64) * 64
    height = math.ceil((max(ys) - top + pad) / 64) * 64
    s = GUIDE_SCALE  # draw enlarged and shrink back: Pillow lines have no anti-aliasing
    frame = Image.new('RGBA', (width * s, height * s))
    draw = ImageDraw.Draw(frame)
    for role, (cx, cy), radius in circles:
        palette = guide_palette(luma, (cx, cy), (cx, cy))
        box = ((cx - left - radius) * s, (cy - top - radius) * s, (cx - left + radius) * s, (cy - top + radius) * s)
        if role == 'ghost':
            core = palette['white']
        elif role == 'illegal_target':
            core = palette['illegal']
        else:
            core = palette['target']
        if role in ('target', 'illegal_target'):
            draw.ellipse(box, fill=core[:3] + (42 if role == 'illegal_target' else 26,))
        draw.ellipse(box, outline=palette['casing'][:3] + (110,), width=round(4.5 * s))
        draw.ellipse(box, outline=core[:3] + (150 if role == 'ghost' else 175 if role == 'illegal_target' else 125,),
                     width=round(1.8 * s))
    strokes = []
    for role, start, end in lines:
        length = math.dist(start, end)
        if length < 1:
            continue
        palette = guide_palette(luma, start, end)
        x, y = (start[0] - left) * s, (start[1] - top) * s
        dx, dy = (end[0] - start[0]) / length, (end[1] - start[1]) / length
        usable = max(0., length - 5)
        dashes = []
        offset = 0.
        while offset < max(1., usable):
            stop = min(usable, offset + DASH)
            dashes.append(((x + dx * offset * s, y + dy * offset * s), (x + dx * stop * s, y + dy * stop * s)))
            offset += DASH + GAP
        strokes.append((palette, palette[role], dashes, ((end[0] - left) * s, (end[1] - top) * s)))
    # Casings first, then the strokes, so crossing lines never cover each other's outline.
    for palette, _, dashes, _ in strokes:
        for a, b in dashes:
            draw.line((a, b), fill=palette['casing'], width=round(5.5 * s))
    for palette, color, dashes, tip in strokes:
        for a, b in dashes:
            draw.line((a, b), fill=color, width=round(2.6 * s))
        r = 5 * s
        draw.ellipse((tip[0] - r - s, tip[1] - r - s, tip[0] + r + s, tip[1] + r + s),
                     outline=palette['casing'], width=round(2 * s))
        draw.ellipse((tip[0] - r, tip[1] - r, tip[0] + r, tip[1] + r), outline=color, width=round(2.2 * s))
    return frame.reduce(s), left, top


def white_art(radius, shaded=False, texture=None):
    """Draw the cue ball, optionally shaded as a lit sphere."""
    side = max(3, math.ceil(radius * 2) + 4)
    frame = Image.new('RGBA', (side * 3, side * 3))
    if shaded or texture is not None:
        texture_pixels = texture.load() if texture is not None else None
        center = (side * 3 - 1) / 2
        r = max(1, radius * 3)
        pixels = []
        for py in range(side * 3):
            y = (py - center) / r
            for px in range(side * 3):
                x = (px - center) / r
                z2 = 1 - x * x - y * y
                if z2 < 0:
                    pixels.append((0, 0, 0, 0))
                    continue
                z = math.sqrt(z2)
                light = max(0, -.46 * x - .49 * y + .74 * z)
                shine = math.exp(-((x + .34) ** 2 + (y + .40) ** 2) / .038)
                value = min(255, round(157 + 96 * light + 32 * shine))
                if texture_pixels is None:
                    pixels.append((value, min(255, value + 4), min(255, value + 9), 255))
                else:
                    tx = round((x + 1) * .5 * (texture.width - 1))
                    ty = round((y + 1) * .5 * (texture.height - 1))
                    color = texture_pixels[tx, ty]
                    factor = .78 + .22 * light
                    pixels.append((*[min(255, round(c * factor + 20 * shine)) for c in color[:3]], 255))
        frame.putdata(pixels)
        return frame.resize((side, side), Image.Resampling.LANCZOS)
    draw = ImageDraw.Draw(frame)
    draw.ellipse((5, 5, side * 3 - 6, side * 3 - 6), fill=(246, 249, 250, 255), outline=(134, 155, 169, 255), width=3)
    draw.ellipse((side * .65, side * .55, side * 1.15, side * 1.05), fill=(255, 255, 255, 255))
    return frame.resize((side, side), Image.Resampling.LANCZOS)


def pocket_particles(frame, index, fade):
    """Draw the ripple and the few sparks that accompany an icon sinking into a pocket."""
    frame = frame.copy()
    draw = ImageDraw.Draw(frame)
    center = frame.width / 2
    glow = math.sin(math.pi * fade) ** .65  # 0 at both ends, strongest mid-way
    radius = 10 + fade * 32
    draw.ellipse((center - radius, center - radius, center + radius, center + radius),
                 outline=(173, 255, 221, round(150 * glow)), width=2)
    for i in range(6):
        angle = i * math.tau / 6 + index * .61
        distance = fade * (12 + i % 3 * 7)
        x = center + math.cos(angle) * distance
        y = center + math.sin(angle) * distance
        size = max(.7, (1 - fade) * (2 + i % 2))
        draw.ellipse((x - size, y - size, x + size, y + size), fill=(173, 255, 221, round(210 * glow)))
    return frame


def cue_art(cue, thickness=1, owner='default'):
    """Draw a cue from ``(tip, tail)``; returns ``(frame, offset_x, offset_y)``."""
    tip, tail = cue
    side = math.ceil(math.dist(tip, tail)) + 18
    x = round((tip[0] + tail[0] - side) / 2)
    y = round((tip[1] + tail[1] - side) / 2)
    start = (tail[0] - x, tail[1] - y)
    end = (tip[0] - x, tip[1] - y)
    grip = (start[0] + (end[0] - start[0]) * .37, start[1] + (end[1] - start[1]) * .37)
    frame = Image.new('RGBA', (side, side))
    draw = ImageDraw.Draw(frame)
    if owner == 'self':
        grip_color = (42, 176, 112, 255)
        tip_color = (74, 222, 128, 255)
    elif owner == 'opponent':
        grip_color = (224, 178, 34, 255)
        tip_color = (250, 204, 21, 255)
    else:
        grip_color = (127, 79, 48, 255)
        tip_color = (126, 207, 228, 255)
    draw.line((start, end), fill=(60, 37, 22, 220), width=round(7 * thickness))
    draw.line((start, end), fill=(239, 193, 126, 255), width=round(4 * thickness))
    draw.line((start, grip), fill=grip_color, width=round(5 * thickness))
    r = 2 * thickness
    draw.ellipse((end[0] - r, end[1] - r, end[0] + r, end[1] + r), fill=tip_color)
    return frame, x, y


SELF_GREEN = (74, 222, 128, 255)
OPPONENT_YELLOW = (250, 204, 21, 255)
DANMAKU_PALETTE = (
    (248, 250, 252, 255),
    (125, 211, 252, 255),
    (253, 186, 116, 255),
    (249, 168, 212, 255),
    (196, 181, 253, 255),
)


def danmaku_sprite(sender, text, color, font_size, *, is_spectator=True):
    """Pre-render one outlined bullet comment sprite for smooth right-to-left scrolling."""
    font = _credit_font(font_size)
    tag = f'[观战] {sender}: ' if is_spectator else f'{sender}: '
    full = f'{tag}{text}'
    measure = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    box = measure.textbbox((0, 0), full, font=font, stroke_width=2)
    pad_x = 10
    pad_y = 4
    w = max(8, math.ceil(box[2] - box[0]) + pad_x * 2)
    h = max(8, math.ceil(box[3] - box[1]) + pad_y * 2)
    frame = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(frame)
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2, fill=(10, 20, 18, 145))
    tx = pad_x - box[0]
    ty = pad_y - box[1]
    tag_w = measure.textlength(tag, font=font)
    tag_color = (148, 235, 200, 255) if is_spectator else OPPONENT_YELLOW
    draw.text((tx, ty), tag, font=font, fill=tag_color, stroke_width=2, stroke_fill=(6, 14, 12, 235))
    draw.text((tx + tag_w, ty), text, font=font, fill=color, stroke_width=2, stroke_fill=(6, 14, 12, 235))
    return frame


def danmaku_strip_art(width, lane_height, lanes, items):
    """Composite active scrolling danmaku sprites onto the top-of-felt transparent strip."""
    strip_w = max(1, int(width))
    strip_h = max(1, int(lane_height * lanes))
    frame = Image.new('RGBA', (strip_w, strip_h), (0, 0, 0, 0))
    for item in items:
        sprite = item['sprite']
        x = round(item['x'])
        y = item['lane'] * lane_height + max(0, (lane_height - sprite.height) // 2)
        if x + sprite.width <= 0 or x >= strip_w:
            continue
        src_x0 = max(0, -x)
        src_x1 = min(sprite.width, strip_w - x)
        if src_x1 <= src_x0:
            continue
        cropped = sprite if (src_x0 == 0 and src_x1 == sprite.width) else sprite.crop((src_x0, 0, src_x1, sprite.height))
        frame.alpha_composite(cropped, (max(0, x), y))
    return frame


def turn_banner_art(table, self_name, opponent_name, is_self_turn, tag_text='', waiting_text='',
                    *, spectating=False, spectator_count=0):
    """Render an on-table turn HUD pill showing green (self) vs yellow (opponent) nicknames."""
    left, top, right, bottom = table.bounds
    work_left, work_top, work_right, work_bottom = table.work_area
    margin = max(24, work_bottom - bottom)
    font_size = max(12, min(18, round(table.height / 52)))
    main_font = _credit_font(font_size)
    sub_font = _credit_font(max(10, round(font_size * .82)))

    active_name = self_name if is_self_turn else opponent_name
    active_color = SELF_GREEN if is_self_turn else OPPONENT_YELLOW
    prefix = '观战 · ' if spectating else ''
    turn_label = waiting_text if waiting_text else (
        f'{prefix}{active_name} 的回合' + (f' · {tag_text}' if tag_text else '')
    )

    measure = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    dot_space = font_size + 8
    w_turn = measure.textlength(turn_label, font=main_font)
    vs_sep = '  |  '
    w_sep = measure.textlength(vs_sep, font=sub_font)
    w_self = measure.textlength(self_name, font=sub_font)
    w_vs = measure.textlength(' vs ', font=sub_font)
    w_opp = measure.textlength(opponent_name, font=sub_font)
    spec_suffix = f'  · 观战 {spectator_count}人' if spectator_count > 0 else ''
    w_spec = measure.textlength(spec_suffix, font=sub_font) if spec_suffix else 0

    pad_x = max(12, round(font_size * .9))
    pad_y = max(6, round(font_size * .45))
    total_w = math.ceil(pad_x * 2 + dot_space + w_turn + w_sep + w_self + w_vs + w_opp + w_spec)
    total_h = math.ceil(font_size * 1.45 + pad_y * 2)

    frame = Image.new('RGBA', (total_w, total_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(frame)
    draw.rounded_rectangle(
        (0, 0, total_w - 1, total_h - 1),
        radius=total_h // 2,
        fill=(12, 26, 23, 238),
        outline=(*active_color[:3], 235),
        width=2,
    )
    cy = total_h / 2
    dot_r = max(4, font_size * .32)
    dot_cx = pad_x + dot_r
    draw.ellipse((dot_cx - dot_r, cy - dot_r, dot_cx + dot_r, cy + dot_r), fill=active_color)

    cursor = pad_x + dot_space
    draw.text((cursor, cy), turn_label, font=main_font, anchor='lm', fill=active_color)
    cursor += w_turn
    draw.text((cursor, cy), vs_sep, font=sub_font, anchor='lm', fill=(120, 155, 145, 210))
    cursor += w_sep
    draw.text((cursor, cy), self_name, font=sub_font, anchor='lm', fill=SELF_GREEN)
    cursor += w_self
    draw.text((cursor, cy), ' vs ', font=sub_font, anchor='lm', fill=(155, 180, 172, 210))
    cursor += w_vs
    draw.text((cursor, cy), opponent_name, font=sub_font, anchor='lm', fill=OPPONENT_YELLOW)
    if spec_suffix:
        cursor += w_opp
        draw.text((cursor, cy), spec_suffix, font=sub_font, anchor='lm', fill=(160, 210, 198, 225))

    # Sit cleanly in the bottom-left margin between the bottom-left and bottom-middle pockets.
    cx = left + table.width * .25
    ox = round(max(work_left + 8, min(work_right - total_w - 8, cx - total_w / 2)))
    oy = round(min(work_bottom - total_h - 4, bottom + max(6, (margin - total_h) / 2)))
    return frame, ox, oy


def eight_ball_art(source_icon, number, radius):
    """Render a desktop icon inside a standard solid (1-7), 8-ball (8), or stripe (9-15) sphere."""
    side = max(16, math.ceil(radius * 2))
    scale = 3
    size = side * scale
    cx = cy = size / 2
    r = radius * scale - scale
    color = ball_color(number)
    group = ball_group(number)

    ball = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(ball)
    box = (cx - r, cy - r, cx + r, cy + r)

    if group == 'stripe':
        # Bright ivory sphere with a bold horizontal colored band across the middle.
        draw.ellipse(box, fill=(246, 248, 250, 255))
        band = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        bdraw = ImageDraw.Draw(band)
        band_half = r * .46
        bdraw.rectangle((0, cy - band_half, size, cy + band_half), fill=(*color, 255))
        # Subtle darker edge lines on the stripe so it stays super crisp when spinning.
        edge_color = tuple(max(0, round(c * .72)) for c in color)
        bdraw.line((0, cy - band_half, size, cy - band_half), fill=(*edge_color, 230), width=max(2, scale))
        bdraw.line((0, cy + band_half, size, cy + band_half), fill=(*edge_color, 230), width=max(2, scale))
        mask = Image.new('L', (size, size), 0)
        ImageDraw.Draw(mask).ellipse(box, fill=255)
        clipped = Image.new('RGBA', (size, size), (0, 0, 0, 0))
        clipped.paste(band, (0, 0), mask)
        ball = Image.alpha_composite(ball, clipped)
        draw = ImageDraw.Draw(ball)
    elif group == 'eight':
        draw.ellipse(box, fill=(18, 22, 26, 255))
        inner_r = r * .88
        draw.ellipse((cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r),
                     outline=(235, 242, 248, 170), width=max(2, round(scale * .8)))
    else:
        # Solid (1..7): rich uniform color body with a crisp slightly darker inner bevel.
        draw.ellipse(box, fill=(*color, 255))

    # Subtle glossy highlight at top-left (alpha-composited so it never punches through the sphere).
    gloss = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(gloss)
    hl_r = r * .34
    hx, hy = cx - r * .32, cy - r * .34
    gdraw.ellipse((hx - hl_r, hy - hl_r * .72, hx + hl_r, hy + hl_r * .72),
                  fill=(255, 255, 255, 68 if group != 'stripe' else 90))
    # Embed the user's desktop icon cleanly inside the center of the ball.
    if source_icon is not None:
        med_r = r * (.46 if group == 'stripe' else .43)
        med_fill = (255, 255, 255, 210) if group == 'stripe' else (255, 255, 255, 165) if group == 'eight' else (255, 255, 255, 175)
        gdraw.ellipse((cx - med_r, cy - med_r, cx + med_r, cy + med_r), fill=med_fill)
    ball = Image.alpha_composite(ball, gloss)
    draw = ImageDraw.Draw(ball)
    if source_icon is not None:
        icon_frac = .50 if group == 'stripe' else .52
        target_px = max(8, round(r * 2 * icon_frac))
        icon = source_icon.copy()
        icon.thumbnail((target_px, target_px), Image.Resampling.LANCZOS)
        ball.alpha_composite(icon, (round(cx - icon.width / 2), round(cy - icon.height / 2)))
        draw = ImageDraw.Draw(ball)

    # Crisp standard number pill at the bottom of the ball so 1-7 / 8 / 9-15 are instantly readable.
    badge_r = max(6 * scale, r * .33)
    bx, by = cx, cy + r * .52
    badge_outline = (20, 24, 29, 235) if group != 'stripe' else (*color, 245)
    draw.ellipse((bx - badge_r, by - badge_r, bx + badge_r, by + badge_r),
                 fill=(252, 253, 255, 245), outline=badge_outline, width=max(2, round(scale * .8)))
    font_size = max(10, round(badge_r * (1.28 if number < 10 else 1.06)))
    num_font = _bold_number_font(font_size)
    draw.text((bx, by), str(number), font=num_font, anchor='mm', fill=(15, 18, 22, 255))

    # Outer rim outline for crisp contrast against any desktop wallpaper.
    rim_color = (240, 246, 250, 215) if group == 'eight' else (18, 26, 24, 215)
    draw.ellipse(box, outline=rim_color, width=max(2, round(scale * 1.15)))

    # Clip everything strictly to the sphere circle.
    final_mask = Image.new('L', (size, size), 0)
    ImageDraw.Draw(final_mask).ellipse((cx - r - scale * .5, cy - r - scale * .5,
                                        cx + r + scale * .5, cy + r + scale * .5), fill=255)
    out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    out.paste(ball, (0, 0), final_mask)
    return out.resize((side, side), Image.Resampling.LANCZOS)


def ball_in_hand_art(radius, valid=True):
    """Ghost cue-ball indicator drawn under the cursor while placing a free ball."""
    pad = 8
    side = max(16, math.ceil((radius + pad) * 2))
    scale = 2
    size = side * scale
    c = size / 2
    r = radius * scale
    frame = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(frame)
    ring = (105, 235, 180, 235) if valid else (255, 102, 102, 235)
    fill = (242, 248, 250, 175) if valid else (255, 190, 190, 130)
    outer_r = r + 4 * scale
    draw.ellipse((c - outer_r, c - outer_r, c + outer_r, c + outer_r), outline=ring, width=round(2.5 * scale))
    draw.ellipse((c - r, c - r, c + r, c + r), fill=fill, outline=(255, 255, 255, 220), width=scale)
    if not valid:
        span = r * .45
        draw.line((c - span, c - span, c + span, c + span), fill=(215, 36, 44, 240), width=round(2.5 * scale))
        draw.line((c + span, c - span, c - span, c + span), fill=(215, 36, 44, 240), width=round(2.5 * scale))
    return frame.resize((side, side), Image.Resampling.LANCZOS)


def speech_bubble_art(
    sender: str,
    text: str,
    accent_color,
    *,
    direction: str = 'up',
    scale_progress: float = 1.0,
    alpha_mul: float = 1.0,
    max_text_width: int = 250,
    font_size: int = 15,
):
    """Render an anti-aliased speech bubble expanding from a player's avatar toward the felt center.

    ``direction='up'`` places the tail at the bottom-left (expanding upward from bottom HUD);
    ``direction='right'`` places the tail at the left-middle (expanding rightward from left HUD).
    Returns ``(image, tail_offset_x, tail_offset_y)`` where ``tail_offset_*`` is the tail tip
    position inside the returned RGBA image so the caller can pin the tip right next to the avatar.
    """
    sender = (sender or '').strip()[:16]
    text = ' '.join((text or '').splitlines()).strip()[:60]
    if not text:
        return Image.new('RGBA', (2, 2), (0, 0, 0, 0)), 1, 1

    name_font = _credit_font(max(11, round(font_size * 0.78)))
    body_font = _credit_font(max(13, font_size))
    measure = ImageDraw.Draw(Image.new('RGBA', (1, 1)))

    # Word/char wrap for mixed Chinese + English text
    lines: list[str] = []
    cur = ''
    for ch in text:
        if cur and measure.textlength(cur + ch, font=body_font) > max_text_width:
            lines.append(cur)
            cur = ch
            if len(lines) >= 3:
                break
        else:
            cur += ch
    if cur and len(lines) < 3:
        lines.append(cur)
    elif cur and lines:
        last = lines[-1]
        while last and measure.textlength(last + '…', font=body_font) > max_text_width:
            last = last[:-1]
        lines[-1] = last + '…'

    pad_x = 14
    pad_y = 10
    line_gap = 4
    name_h = (name_font.size + 4) if sender else 0
    line_h = body_font.size + line_gap
    body_w = max((measure.textlength(ln, font=body_font) for ln in lines), default=40)
    name_w = measure.textlength(sender, font=name_font) if sender else 0
    box_w = max(84, math.ceil(max(body_w, name_w) + pad_x * 2))
    box_h = max(40, math.ceil(pad_y * 2 + name_h + len(lines) * line_h - line_gap))

    tail = 11
    margin = 4
    if direction == 'right':
        full_w = box_w + tail + margin * 2
        full_h = box_h + margin * 2
        bx0, by0 = margin + tail, margin
        tip_x, tip_y = margin, full_h / 2
        tail_pts = [(tip_x, tip_y), (bx0 + 2, tip_y - 8), (bx0 + 2, tip_y + 8)]
    else:  # 'up'
        full_w = box_w + margin * 2
        full_h = box_h + tail + margin * 2
        bx0, by0 = margin, margin
        tail_cx = min(bx0 + box_w - 22, max(bx0 + 22, bx0 + 34))
        tip_x, tip_y = tail_cx, full_h - margin
        tail_pts = [(tip_x, tip_y), (tail_cx - 8, by0 + box_h - 2), (tail_cx + 8, by0 + box_h - 2)]

    s = 2
    hi = Image.new('RGBA', (full_w * s, full_h * s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(hi)
    fill = (14, 30, 27, 240)
    outline = (*accent_color[:3], 240)
    radius = min(14, box_h // 2) * s

    # Soft drop shadow
    draw.rounded_rectangle(
        (bx0 * s + 2, by0 * s + 3, (bx0 + box_w) * s + 2, (by0 + box_h) * s + 3),
        radius=radius, fill=(0, 0, 0, 95),
    )
    # Bubble body + tail outline & fill
    draw.polygon([(px * s, py * s) for px, py in tail_pts], fill=outline)
    draw.rounded_rectangle(
        (bx0 * s, by0 * s, (bx0 + box_w) * s, (by0 + box_h) * s),
        radius=radius, fill=fill, outline=outline, width=2 * s,
    )
    # Re-fill tail interior seamlessly over border seam
    if direction == 'right':
        inner_tail = [(tip_x + 2.5, tip_y), (bx0 + 3, tip_y - 6.2), (bx0 + 3, tip_y + 6.2)]
    else:
        inner_tail = [(tip_x, tip_y - 2.5), (tip_x - 6.2, by0 + box_h - 3), (tip_x + 6.2, by0 + box_h - 3)]
    draw.polygon([(px * s, py * s) for px, py in inner_tail], fill=fill)

    base = hi.resize((full_w, full_h), Image.Resampling.LANCZOS)
    tdraw = ImageDraw.Draw(base)
    tx = bx0 + pad_x
    ty = by0 + pad_y
    if sender:
        tdraw.text((tx, ty), sender, font=name_font, anchor='lt', fill=(*accent_color[:3], 245))
        ty += name_h
    for ln in lines:
        tdraw.text((tx, ty), ln, font=body_font, anchor='lt', fill=(242, 250, 246, 255))
        ty += line_h

    # Animate pop-out expansion from the tail tip toward the center of the felt
    sc = max(0.18, min(1.0, float(scale_progress)))
    if sc < 0.995:
        sw = max(2, round(full_w * sc))
        sh = max(2, round(full_h * sc))
        base = base.resize((sw, sh), Image.Resampling.BICUBIC)
        tip_x *= sc
        tip_y *= sc

    am = max(0.0, min(1.0, float(alpha_mul)))
    if am < 0.995:
        base.putalpha(base.getchannel('A').point([round(v * am) for v in range(256)]))

    return base, round(tip_x), round(tip_y)


def sticker_bubble_shell(
    sender: str,
    st_w: int,
    st_h: int,
    accent_color,
    *,
    direction: str = 'up',
):
    """Pre-render the static bubble shell (shadow, border, tail, sender name) once per sticker bubble."""
    sender = (sender or '').strip()[:16]
    name_font = _credit_font(12)
    measure = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    name_w = measure.textlength(sender, font=name_font) if sender else 0
    name_h = (name_font.size + 6) if sender else 0

    max_s = 110
    if st_w > max_s or st_h > max_s:
        ratio = max_s / max(1, max(st_w, st_h))
        st_w, st_h = max(1, round(st_w * ratio)), max(1, round(st_h * ratio))

    pad_x, pad_y = 12, 10
    box_w = max(84, math.ceil(max(st_w, name_w) + pad_x * 2))
    box_h = max(72, math.ceil(pad_y * 2 + name_h + st_h))

    tail = 11
    margin = 4
    if direction == 'right':
        full_w = box_w + tail + margin * 2
        full_h = box_h + margin * 2
        bx0, by0 = margin + tail, margin
        tip_x, tip_y = margin, full_h / 2
        tail_pts = [(tip_x, tip_y), (bx0 + 2, tip_y - 8), (bx0 + 2, tip_y + 8)]
        inner_tail = [(tip_x + 2.5, tip_y), (bx0 + 3, tip_y - 6.2), (bx0 + 3, tip_y + 6.2)]
    else:
        full_w = box_w + margin * 2
        full_h = box_h + tail + margin * 2
        bx0, by0 = margin, margin
        tail_cx = min(bx0 + box_w - 22, max(bx0 + 22, bx0 + 34))
        tip_x, tip_y = tail_cx, full_h - margin
        tail_pts = [(tip_x, tip_y), (tail_cx - 8, by0 + box_h - 2), (tail_cx + 8, by0 + box_h - 2)]
        inner_tail = [(tip_x, tip_y - 2.5), (tip_x - 6.2, by0 + box_h - 3), (tip_x + 6.2, by0 + box_h - 3)]

    s = 2
    hi = Image.new('RGBA', (full_w * s, full_h * s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(hi)
    fill = (14, 30, 27, 238)
    outline = (*accent_color[:3], 240)
    radius = 14 * s
    draw.rounded_rectangle(
        (bx0 * s + 2, by0 * s + 3, (bx0 + box_w) * s + 2, (by0 + box_h) * s + 3),
        radius=radius, fill=(0, 0, 0, 95),
    )
    draw.polygon([(px * s, py * s) for px, py in tail_pts], fill=outline)
    draw.rounded_rectangle(
        (bx0 * s, by0 * s, (bx0 + box_w) * s, (by0 + box_h) * s),
        radius=radius, fill=fill, outline=outline, width=2 * s,
    )
    draw.polygon([(px * s, py * s) for px, py in inner_tail], fill=fill)

    base = hi.resize((full_w, full_h), Image.Resampling.LANCZOS)
    tdraw = ImageDraw.Draw(base)
    if sender:
        tdraw.text((bx0 + pad_x, by0 + pad_y - 1), sender, font=name_font, anchor='lt', fill=(*accent_color[:3], 245))
    sx = bx0 + (box_w - st_w) // 2
    sy = by0 + pad_y + name_h
    return base, sx, sy, st_w, st_h, float(tip_x), float(tip_y)


def compose_sticker_bubble(
    shell,
    sticker_image: Image.Image,
    *,
    scale_progress: float = 1.0,
    alpha_mul: float = 1.0,
):
    """Fast-composite a GIF/static sticker frame onto a pre-rendered bubble shell."""
    base_shell, sx, sy, st_w, st_h, tip_x, tip_y = shell
    base = base_shell.copy()
    st = sticker_image if sticker_image.mode == 'RGBA' else sticker_image.convert('RGBA')
    if (st.width, st.height) != (st_w, st_h):
        st = st.resize((st_w, st_h), Image.Resampling.BILINEAR)
    base.alpha_composite(st, (sx, sy))

    sc = max(0.18, min(1.0, float(scale_progress)))
    if sc < 0.995:
        base = base.resize((max(2, round(base.width * sc)), max(2, round(base.height * sc))), Image.Resampling.BILINEAR)
        tip_x *= sc
        tip_y *= sc
    am = max(0.0, min(1.0, float(alpha_mul)))
    if am < 0.995:
        base.putalpha(base.getchannel('A').point([round(v * am) for v in range(256)]))
    return base, round(tip_x), round(tip_y)


def sticker_bubble_art(
    sender: str,
    sticker_image: Image.Image,
    accent_color,
    *,
    direction: str = 'up',
    scale_progress: float = 1.0,
    alpha_mul: float = 1.0,
):
    """Render a speech bubble carrying a static or animated sticker frame from a player's avatar."""
    st = sticker_image if sticker_image.mode == 'RGBA' else sticker_image.convert('RGBA')
    shell = sticker_bubble_shell(sender, st.width, st.height, accent_color, direction=direction)
    return compose_sticker_bubble(shell, st, scale_progress=scale_progress, alpha_mul=alpha_mul)


def sticker_danmaku_sprite(sender: str, sticker_image: Image.Image, color, font_size: int = 18):
    """Render a compact pill with sender tag + sticker thumbnail for spectator danmaku."""
    font = _credit_font(max(13, font_size - 2))
    label = f'[观战] {sender}: '
    measure = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    lw = math.ceil(measure.textlength(label, font=font))
    st = sticker_image.convert('RGBA')
    thumb_h = max(28, min(38, font_size + 14))
    ratio = thumb_h / max(1, st.height)
    st = st.resize((max(1, round(st.width * ratio)), thumb_h), Image.Resampling.LANCZOS)
    pad_x, pad_y = 12, 4
    w = lw + st.width + pad_x * 2 + 4
    h = max(font.size + 12, st.height + pad_y * 2)
    img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=h // 2,
                           fill=(12, 24, 22, 215), outline=(*color[:3], 210), width=2)
    draw.text((pad_x, h / 2), label, font=font, anchor='lm', fill=(*color[:3], 255))
    img.alpha_composite(st, (pad_x + lw + 2, (h - st.height) // 2))
    return img


def gift_effect_art(kind: str, progress: float, sender_name: str = '') -> Image.Image:
    """Render one Sanguosha-inspired flower-bloom or egg-smash RGBA frame (``progress`` in 0..1)."""
    p = max(0.0, min(1.0, float(progress)))
    size = 196
    s = 2
    dim = size * s
    cx = cy = dim / 2
    hi = Image.new('RGBA', (dim, dim), (0, 0, 0, 0))
    draw = ImageDraw.Draw(hi)

    fade = 1.0 if p < 0.78 else max(0.0, (1.0 - p) / 0.22)

    if kind == 'flower':
        # Phase 1 (0..0.28): fly in from top-right arc; Phase 2 (0.28..1.0): lush multi-layer bloom + sparkles!
        if p < 0.28:
            t = p / 0.28
            ease = 1.0 - (1.0 - t) ** 2
            fx = cx + (1.0 - ease) * 72 * s
            fy = cy - (1.0 - ease) * 58 * s - math.sin(math.pi * t) * 26 * s
            bud_r = (10 + 8 * ease) * s
            draw.ellipse((fx - bud_r, fy - bud_r, fx + bud_r, fy + bud_r),
                         fill=(238, 62, 102, 255), outline=(255, 200, 214, 240), width=2 * s)
            # Little green calyx leaves trailing behind
            draw.polygon([(fx + bud_r * 0.5, fy + bud_r * 0.5),
                          (fx + bud_r * 1.4, fy + bud_r * 0.1),
                          (fx + bud_r * 1.0, fy + bud_r * 1.2)], fill=(68, 186, 102, 235))
        else:
            bt = min(1.0, (p - 0.28) / 0.34)
            bloom = 1.0 - (1.0 - bt) ** 3  # smooth elastic bloom out
            rot = (p - 0.28) * 1.4

            # Warm golden-rose radial aura ring
            aura_r = (26 + 52 * bloom) * s
            aura_a = round(max(0, (1.0 - bt * 0.65) * 145) * fade)
            draw.ellipse((cx - aura_r, cy - aura_r, cx + aura_r, cy + aura_r),
                         fill=(255, 132, 168, aura_a // 2), outline=(255, 224, 134, aura_a), width=3 * s)

            # Green leaves behind petals
            for i in range(4):
                ang = rot * 0.3 + i * (math.pi / 2) + 0.4
                lx = cx + math.cos(ang) * 34 * bloom * s
                ly = cy + math.sin(ang) * 34 * bloom * s
                lr = 16 * bloom * s
                draw.ellipse((lx - lr, ly - lr * 0.65, lx + lr, ly + lr * 0.65),
                             fill=(56, 168, 88, round(235 * fade)))

            # Outer crimson petals (7)
            for i in range(7):
                ang = rot + i * (2 * math.pi / 7)
                dist = (8 + 26 * bloom) * s
                px = cx + math.cos(ang) * dist
                py = cy + math.sin(ang) * dist
                pr = (10 + 16 * bloom) * s
                draw.ellipse((px - pr, py - pr, px + pr, py + pr),
                             fill=(232, 46, 90, round(248 * fade)),
                             outline=(255, 168, 192, round(220 * fade)), width=2 * s)

            # Inner soft-pink petals (6)
            for i in range(6):
                ang = -rot * 0.8 + i * (2 * math.pi / 6)
                dist = (5 + 15 * bloom) * s
                px = cx + math.cos(ang) * dist
                py = cy + math.sin(ang) * dist
                pr = (7 + 11 * bloom) * s
                draw.ellipse((px - pr, py - pr, px + pr, py + pr),
                             fill=(255, 126, 162, round(250 * fade)))

            # Golden glowing flower core
            cr = (7 + 7 * bloom) * s
            draw.ellipse((cx - cr, cy - cr, cx + cr, cy + cr),
                         fill=(255, 218, 84, round(255 * fade)),
                         outline=(255, 248, 200, round(240 * fade)), width=2 * s)

            # Floating petal confetti & golden sparkles expanding outward
            drift = max(0.0, (p - 0.30) / 0.70)
            for i in range(10):
                ang = i * (2 * math.pi / 10) + 0.25
                dist = (32 + 56 * drift) * s
                sx = cx + math.cos(ang) * dist
                sy = cy + math.sin(ang) * dist + drift * drift * 18 * s
                if i % 2 == 0:
                    # Golden 4-point sparkle
                    sr = (4.5 - 2.0 * drift) * s
                    a = round(245 * fade)
                    draw.polygon([(sx, sy - sr), (sx + sr * 0.38, sy - sr * 0.38),
                                  (sx + sr, sy), (sx + sr * 0.38, sy + sr * 0.38),
                                  (sx, sy + sr), (sx - sr * 0.38, sy + sr * 0.38),
                                  (sx - sr, sy), (sx - sr * 0.38, sy - sr * 0.38)],
                                 fill=(255, 232, 118, a))
                else:
                    pr = 4.2 * s
                    draw.ellipse((sx - pr, sy - pr * 0.6, sx + pr, sy + pr * 0.6),
                                 fill=(255, 146, 178, round(225 * fade)))
    else:
        # Sanguosha Egg Throw + Smash + Dripping Yolk!
        if p < 0.24:
            t = p / 0.24
            ease = t * t
            ex = cx + (1.0 - ease) * 78 * s
            ey = cy - (1.0 - ease) * 52 * s - math.sin(math.pi * t) * 28 * s
            ew, eh = 16 * s, 21 * s
            draw.ellipse((ex - ew, ey - eh, ex + ew, ey + eh),
                         fill=(252, 244, 224, 255), outline=(146, 118, 86, 255), width=2 * s)
            draw.ellipse((ex - ew * 0.45, ey - eh * 0.52, ex, ey - eh * 0.12),
                         fill=(255, 255, 255, 180))
        else:
            st = min(1.0, (p - 0.24) / 0.22)
            splat = 1.0 - (1.0 - st) ** 3
            drip_t = max(0.0, (p - 0.36) / 0.64)
            drip = drip_t * drip_t * 36 * s

            # Brief comic smash shockwave star right on impact
            if p < 0.48:
                burst_a = round(max(0.0, 1.0 - (p - 0.24) / 0.24) * 235)
                pts = []
                for i in range(16):
                    ang = i * (2 * math.pi / 16)
                    rad = (54 * splat if i % 2 == 0 else 28 * splat) * s
                    pts.append((cx + math.cos(ang) * rad, cy + math.sin(ang) * rad))
                draw.polygon(pts, fill=(255, 242, 160, burst_a // 2), outline=(255, 224, 92, burst_a))

            # Glossy translucent egg white splatter blobs + gravity drips
            white_col = (248, 246, 234, round(226 * fade))
            white_out = (206, 198, 174, round(200 * fade))
            for ox, oy, rx, ry in (
                (0, 0, 38, 32), (-24, -14, 18, 15), (26, -10, 19, 14),
                (-28, 16, 16, 14), (22, 18, 17, 15), (4, -26, 14, 12),
            ):
                bx = cx + ox * splat * s
                by = cy + oy * splat * s + drip * 0.35
                draw.ellipse((bx - rx * splat * s, by - ry * splat * s,
                              bx + rx * splat * s, by + ry * splat * s),
                             fill=white_col, outline=white_out, width=s)

            # Dripping tendrils sliding downward
            for dx_off, length_mul, rad in ((-18, 0.9, 6.5), (0, 1.25, 8.0), (16, 0.78, 5.5)):
                tx = cx + dx_off * s
                ty0 = cy + 16 * splat * s
                ty1 = ty0 + drip * length_mul
                draw.rounded_rectangle((tx - rad * s, ty0, tx + rad * s, ty1 + rad * s),
                                       radius=rad * s, fill=white_col)

            # Rich golden-orange broken yolk center + yolk drip
            yolk_col = (255, 188, 26, round(252 * fade))
            yolk_hi = (255, 232, 120, round(220 * fade))
            yolk_y = cy + drip * 0.45
            yr = 21 * splat * s
            draw.ellipse((cx - yr, yolk_y - yr * 0.92, cx + yr, yolk_y + yr * 1.05),
                         fill=yolk_col, outline=(222, 134, 12, round(235 * fade)), width=2 * s)
            draw.rounded_rectangle((cx - 5 * s, yolk_y + yr * 0.5, cx + 5 * s, yolk_y + yr + drip * 0.85),
                                   radius=5 * s, fill=yolk_col)
            # Gloss highlight on yolk
            draw.ellipse((cx - yr * 0.52, yolk_y - yr * 0.52, cx - yr * 0.08, yolk_y - yr * 0.14),
                         fill=yolk_hi)

            # Broken eggshell shards tumbling outward and down
            shard_t = min(1.0, (p - 0.24) / 0.52)
            for i, (ang, spd) in enumerate(((-2.5, 48), (-0.7, 52), (0.6, 44), (2.4, 50), (-1.5, 42))):
                shx = cx + math.cos(ang) * (18 + spd * shard_t) * s
                shy = cy + math.sin(ang) * (16 + spd * shard_t) * s + shard_t * shard_t * 36 * s
                sz = 8.5 * s
                draw.polygon([(shx, shy - sz), (shx + sz * 0.9, shy + sz * 0.3), (shx - sz * 0.7, shy + sz * 0.7)],
                             fill=(252, 246, 230, round(240 * fade)),
                             outline=(140, 114, 84, round(220 * fade)))

    out = hi.resize((size, size), Image.Resampling.LANCZOS)

    # Compact floating caption pill at bottom once impact/bloom happens
    if sender_name and p >= 0.26:
        tag = f'{sender_name} 送花 🌸' if kind == 'flower' else f'{sender_name} 砸蛋 🥚'
        font = _credit_font(12)
        td = ImageDraw.Draw(out)
        tw = math.ceil(td.textlength(tag, font=font))
        pw, ph = min(size - 8, tw + 16), 22
        px0 = (size - pw) // 2
        py0 = size - ph - 4
        bg_a = round(220 * fade)
        fg_col = (255, 168, 194, round(255 * fade)) if kind == 'flower' else (255, 214, 92, round(255 * fade))
        td.rounded_rectangle((px0, py0, px0 + pw, py0 + ph), radius=ph // 2,
                             fill=(14, 24, 22, bg_a), outline=fg_col, width=1)
        td.text((size / 2, py0 + ph / 2), tag, font=font, anchor='mm', fill=fg_col)

    return out


def spin_toast_art(sx: float, sy: float, label: str, *, alpha_mul: float = 1.0) -> Image.Image:
    """Render a compact floating cue-ball hit-point diagram + Chinese spin label for keyboard adjustments."""
    s = 2
    ball_d = 38
    font = _credit_font(14)
    sub_font = _credit_font(10)
    measure = ImageDraw.Draw(Image.new('RGBA', (1, 1)))
    lw = math.ceil(measure.textlength(label, font=font))
    hint = '↑↓←→调塞 · 空格回中'
    hw = math.ceil(measure.textlength(hint, font=sub_font))
    pad_x, pad_y = 12, 8
    w = pad_x * 2 + ball_d + 10 + max(lw, hw)
    h = max(ball_d + pad_y * 2, 54)

    hi = Image.new('RGBA', (w * s, h * s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(hi)
    is_center = (abs(sx) < 0.12 and abs(sy) < 0.12)
    outline = (105, 221, 179, 235) if is_center else (242, 184, 128, 240)
    draw.rounded_rectangle((1, 1, w * s - 2, h * s - 2), radius=14 * s,
                           fill=(14, 28, 25, 236), outline=outline, width=2 * s)

    # Mini white cue ball with crosshair + hit-point dot
    cx = (pad_x + ball_d / 2) * s
    cy = (h / 2) * s
    r = (ball_d / 2 - 2) * s
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(242, 247, 250, 255),
                 outline=(122, 156, 146, 255), width=2 * s)
    draw.line((cx - r * 0.65, cy, cx + r * 0.65, cy), fill=(182, 202, 196, 220), width=s)
    draw.line((cx, cy - r * 0.65, cx, cy + r * 0.65), fill=(182, 202, 196, 220), width=s)
    dot_x = cx + sx * r * 0.88
    dot_y = cy - sy * r * 0.88
    dr = 4.6 * s
    dot_col = (59, 130, 246, 255) if is_center else (239, 68, 68, 255)
    draw.ellipse((dot_x - dr, dot_y - dr, dot_x + dr, dot_y + dr),
                 fill=dot_col, outline=(255, 255, 255, 255), width=round(1.5 * s))

    out = hi.resize((w, h), Image.Resampling.LANCZOS)
    td = ImageDraw.Draw(out)
    tx = pad_x + ball_d + 10
    td.text((tx, h * 0.34), label, font=font, anchor='lm',
            fill=(105, 221, 179, 255) if is_center else (242, 184, 128, 255))
    td.text((tx, h * 0.72), hint, font=sub_font, anchor='lm', fill=(154, 182, 174, 220))

    am = max(0.0, min(1.0, float(alpha_mul)))
    if am < 0.995:
        out.putalpha(out.getchannel('A').point([round(v * am) for v in range(256)]))
    return out
