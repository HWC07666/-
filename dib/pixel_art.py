"""Stardew-Valley-inspired 2D mosaic pixel art sprites for the Moyu fishing system.

All sprites are authored on crisp pixel grids and upscaled strictly with nearest-neighbor
filtering so every mosaic block stays razor-sharp.
"""
from __future__ import annotations

from functools import lru_cache

from PIL import Image, ImageDraw


def _from_grid(rows: tuple[str, ...], palette: dict[str, tuple[int, int, int, int]], scale: int = 4) -> Image.Image:
    h = len(rows)
    w = max(len(r) for r in rows)
    img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    px = img.load()
    for y, row in enumerate(rows):
        for x, ch in enumerate(row):
            col = palette.get(ch)
            if col is not None:
                px[x, y] = col
    if scale > 1:
        img = img.resize((w * scale, h * scale), Image.Resampling.NEAREST)
    return img


# Palette for the Straw-Hat Fisherman Overseer (Stardew Willy-inspired mosaic vibe)
_FISHERMAN_PAL = {
    '.': None,
    'k': (28, 22, 18, 255),      # dark pixel outline
    'h': (236, 198, 102, 255),   # straw hat light gold
    'H': (198, 152, 62, 255),    # straw hat shade
    'r': (196, 54, 48, 255),     # red hat band
    's': (242, 196, 154, 255),   # skin
    'S': (210, 158, 118, 255),   # skin shadow
    'b': (112, 74, 46, 255),     # beard / hair brown
    'B': (78, 48, 28, 255),      # dark beard shade
    'c': (52, 104, 156, 255),    # denim overalls blue
    'C': (34, 72, 116, 255),     # overalls shade
    't': (224, 214, 188, 255),   # undershirt cream
    'g': (180, 146, 86, 255),    # buckle gold
    'o': (84, 54, 34, 255),      # boots brown
    'w': (255, 255, 255, 255),   # eye white
    'e': (224, 38, 38, 255),     # alert red glare / exclamation
    'y': (255, 226, 72, 255),    # warning yellow
}

# 18x20 Straw-Hat Fisherman looking away (safe to slack off!)
_FISHERMAN_AWAY = (
    '......kkkkkk......',
    '.....khhhhhhk.....',
    '....khhHhhHhhk....',
    '...krrrrrrrrrrk...',
    '.kkhhhhhhhhhhhhkk.',
    'kHHHHHHHHHHHHHHHHk',
    '.kkkkkbbbbbbkkkkk.',
    '....kbbbbbbbbk....',
    '....kbbbbbbbbk....',
    '....kbbBBBBbbk....',
    '.....kBssssBk.....',
    '....kttccccttk....',
    '...ktccgcccgctk...',
    '...ktccccccccctk..',
    '...kskccccccksk...',
    '....kkccCCcckk....',
    '.....kcckkcck.....',
    '.....kCCkkCCk.....',
    '.....kookkook.....',
    '.....kkkkkkkk.....',
)

# 18x20 Straw-Hat Fisherman warning (turning head + yellow '!' above hat)
_FISHERMAN_WARNING = (
    '........kyk.......',
    '.......kkykk......',
    '......kkkykkk.....',
    '.....khhhhhhk.....',
    '....krrrrrrrrk....',
    '.kkhhhhhhhhhhhhkk.',
    'kHHHHHHHHHHHHHHHHk',
    '.kkkkbbssssbbkkkk.',
    '....kbskssskbk....',
    '....kbssssssbk....',
    '....kbbBbbBbbk....',
    '....kttccccttk....',
    '...ktccgcccgctk...',
    '...ktccccccccctk..',
    '...kskccccccksk...',
    '....kkccCCcckk....',
    '.....kcckkcck.....',
    '.....kCCkkCCk.....',
    '.....kookkook.....',
    '.....kkkkkkkk.....',
)

# 18x20 Straw-Hat Fisherman PEEKING right at the Golden Cat! (Red '!!' + wide sharp eyes)
_FISHERMAN_PEEK = (
    '......kek.kek.....',
    '......kek.kek.....',
    '......kkk.kkk.....',
    '.....khhhhhhk.....',
    '....krrrrrrrrk....',
    '.kkhhhhhhhhhhhhkk.',
    'kHHHHHHHHHHHHHHHHk',
    '.kkkkksssssskkkkk.',
    '....kswksswksS....',
    '....kseksssekS....',
    '....kbbBBBBbbk....',
    '....kttccccttk....',
    '...ktccgcccgctk...',
    '...ktccccccccctk..',
    '...kskccccccksk...',
    '....kkccCCcckk....',
    '.....kcckkcck.....',
    '.....kCCkkCCk.....',
    '.....kookkook.....',
    '.....kkkkkkkk.....',
)

# Palette for the Golden Shorthair Cat (金渐层小猫: warm golden-amber + cream belly + emerald eyes!)
_CAT_PAL = {
    '.': None,
    'k': (34, 24, 18, 255),      # outline
    'd': (146, 92, 42, 255),     # dark golden tabby tip / M-stripes
    'g': (228, 168, 82, 255),    # golden shorthair main fur
    'l': (246, 206, 128, 255),   # light golden highlight
    'c': (254, 242, 214, 255),   # creamy white chest & muzzle
    'p': (238, 148, 152, 255),   # cute pink nose & inner ear
    'e': (58, 198, 114, 255),    # emerald green cat eyes
    'w': (255, 255, 255, 255),   # eye glint / sweat
    'b': (102, 188, 248, 255),   # water splash / sweat drop
    'r': (148, 96, 52, 255),     # wooden mini fishing rod
    'x': (236, 76, 76, 255),     # panic red mark
}

# 18x16 Golden Shorthair Cat actively fishing (holding little rod, alert emerald eyes!)
_CAT_FISHING = (
    '...............krk',
    '..............krk.',
    '...kk......kk.krk.',
    '..kdkk....kkdkrk..',
    '..kdgdkkkkdgdkk...',
    '..kggldggdlggk....',
    '..kggllllllggk....',
    '..kgkekllkekgk....',
    '..kglccpccclgk....',
    '...kkcccccckk.krk.',
    '....kggccggk.krk..',
    '..kkggccccggkk....',
    '.kdgkggccggk......',
    '.kggkkcccckk......',
    '..kk.kckkck.......',
    '.....kkkkkk.......',
)

# 18x16 Golden Shorthair Cat pretending to be a good worker (closed happy eyes, paws tucked neatly!)
_CAT_PRETEND = (
    '..................',
    '..................',
    '...kk......kk.....',
    '..kdkk....kkdk....',
    '..kdgdkkkkdgdk....',
    '..kggldggdlggk....',
    '..kggllllllggk....',
    '..kglkkllkklgk....',
    '..kglccpccclgk....',
    '...kkcccccckk.....',
    '...kgggcccgggk....',
    '..kggggcccggggk...',
    '.kdgkggcccggk.....',
    '.kggkkcccccgk.....',
    '..kk.kcckkcck.....',
    '.....kkkkkkkk.....',
)

# 18x16 Golden Shorthair Cat CAUGHT! (puffed tail, X_X eyes, sweat drops!)
_CAT_CAUGHT = (
    '.kxk..........kxk.',
    '..kk..........kk..',
    '..kk........kk....',
    '.kdkk......kkdk...',
    '.kdgdkkkkkkdgdk...',
    '.kggldggggdlggk...',
    '.kgkckllllkckgk.kb',
    '.kglkklppklklgk.kb',
    '.kgglccccccclgk...',
    '..kkcccccccckk....',
    '.kdkggccccggkdk...',
    'kdgkggccccggkgdk..',
    'kggkggggggggkggk..',
    '.kk.kckkkkck.kk...',
    '....kk....kk......',
    '..................',
)

# 12x9 Pixel Fish for the Stardew Catch Bar
_FISH_PAL = {
    '.': None,
    'k': (24, 34, 48, 255),
    'o': (248, 152, 52, 255),
    'y': (255, 212, 92, 255),
    'r': (224, 88, 54, 255),
    'w': (255, 255, 255, 255),
}
_PIXEL_FISH = (
    '....kkkk....',
    '..kkoooook.k',
    '.kooyyyyookk',
    'kowkyyyyrook',
    'kooyyyyyrrok',
    '.kooyyyoookk',
    '..kkoooook.k',
    '....kkkk....',
)

# 12x12 Pixel Flower (Sanguosha red/pink rose)
_FLOWER_PAL = {
    '.': None,
    'k': (38, 20, 26, 255),
    'r': (236, 58, 92, 255),
    'p': (255, 134, 162, 255),
    'y': (255, 218, 92, 255),
    'g': (64, 178, 92, 255),
    'd': (38, 126, 62, 255),
}
_PIXEL_FLOWER = (
    '....kkkk....',
    '..kkpprrkk..',
    '.kppprrrrrk.',
    '.kprryyrrpk.',
    '.krrryyrrrk.',
    '..kkrrrrkk..',
    '....kkkk....',
    '..kk.kg.kk..',
    '.kggkkgkggk.',
    '..kddkgddk..',
    '....kggk....',
    '.....kk.....',
)

# 12x12 Pixel Egg
_EGG_PAL = {
    '.': None,
    'k': (54, 42, 34, 255),
    'w': (252, 248, 238, 255),
    'c': (238, 224, 198, 255),
    's': (212, 192, 158, 255),
}
_PIXEL_EGG = (
    '....kkkk....',
    '...kwwwwk...',
    '..kwwwwwck..',
    '..kwwwwcck..',
    '.kwwwwwccsk.',
    '.kwwwwccssk.',
    '.kwwwwccssk.',
    '.kwwwccsssk.',
    '..kccssssk..',
    '..kksssskk..',
    '...kkkkkk...',
    '............',
)


@lru_cache(maxsize=32)
def fisherman_sprite(pose: str = 'away', scale: int = 4) -> Image.Image:
    grid = {
        'away': _FISHERMAN_AWAY,
        'warning': _FISHERMAN_WARNING,
        'peeking': _FISHERMAN_PEEK,
    }.get(pose, _FISHERMAN_AWAY)
    return _from_grid(grid, _FISHERMAN_PAL, scale=scale)


@lru_cache(maxsize=32)
def golden_cat_sprite(pose: str = 'fishing', scale: int = 4) -> Image.Image:
    grid = {
        'fishing': _CAT_FISHING,
        'pretend': _CAT_PRETEND,
        'caught': _CAT_CAUGHT,
    }.get(pose, _CAT_FISHING)
    return _from_grid(grid, _CAT_PAL, scale=scale)


@lru_cache(maxsize=16)
def pixel_fish_sprite(scale: int = 3) -> Image.Image:
    return _from_grid(_PIXEL_FISH, _FISH_PAL, scale=scale)


@lru_cache(maxsize=16)
def pixel_flower_sprite(scale: int = 2) -> Image.Image:
    return _from_grid(_PIXEL_FLOWER, _FLOWER_PAL, scale=scale)


@lru_cache(maxsize=16)
def pixel_egg_sprite(scale: int = 2) -> Image.Image:
    return _from_grid(_PIXEL_EGG, _EGG_PAL, scale=scale)


@lru_cache(maxsize=16)
def pixel_pond_scene(width: int = 320, height: int = 160, pixel_size: int = 4) -> Image.Image:
    """Render a cozy Stardew-style 2D pixel-art pond + wooden pier background."""
    gw = max(20, width // pixel_size)
    gh = max(16, height // pixel_size)
    img = Image.new('RGB', (gw, gh), (28, 72, 92))
    draw = ImageDraw.Draw(img)

    # Sky & distant forest treeline
    horizon = int(gh * 0.34)
    draw.rectangle((0, 0, gw, horizon), fill=(96, 174, 210))
    draw.rectangle((0, int(horizon * 0.55), gw, horizon), fill=(134, 200, 224))
    # Fluffy pixel clouds
    for cx, cy in ((gw // 5, 3), (int(gw * 0.72), 4)):
        draw.rectangle((cx - 5, cy, cx + 5, cy + 2), fill=(240, 248, 252))
        draw.rectangle((cx - 3, cy - 1, cx + 3, cy), fill=(248, 252, 255))
    # Distant pine hills
    for x in range(0, gw, 5):
        h = 3 + ((x * 7) % 4)
        draw.rectangle((x, horizon - h, x + 4, horizon), fill=(48, 114, 72))
        draw.rectangle((x + 1, horizon - h - 1, x + 3, horizon - h), fill=(64, 138, 86))

    # Grassy bank strip
    bank_y = horizon + 4
    draw.rectangle((0, horizon, gw, bank_y), fill=(76, 154, 78))
    for x in range(1, gw, 4):
        draw.point((x, horizon + 1), fill=(108, 186, 94))
        draw.point((x + 2, horizon + 2), fill=(58, 126, 62))

    # Shimmering Stardew pond water
    draw.rectangle((0, bank_y, gw, gh), fill=(42, 122, 158))
    draw.rectangle((0, bank_y, gw, bank_y + 2), fill=(34, 96, 130))
    for y in range(bank_y + 4, gh - 2, 4):
        for x in range((y * 3) % 7, gw - 4, 11):
            draw.rectangle((x, y, x + 3, y), fill=(88, 174, 206))
    # Lily pads
    for lx, ly in ((int(gw * 0.14), gh - 8), (int(gw * 0.84), gh - 10), (int(gw * 0.56), gh - 6)):
        draw.rectangle((lx - 2, ly - 1, lx + 2, ly + 1), fill=(68, 162, 82))
        draw.point((lx, ly), fill=(242, 138, 164))

    # Wooden pier on left (for Fisherman) & right (for Golden Cat)
    pier_y = bank_y + 5
    draw.rectangle((0, pier_y, int(gw * 0.36), pier_y + 6), fill=(156, 108, 62))
    draw.rectangle((int(gw * 0.62), pier_y, gw, pier_y + 6), fill=(156, 108, 62))
    for px_x in range(0, gw, 4):
        if px_x < int(gw * 0.36) or px_x >= int(gw * 0.62):
            draw.line((px_x, pier_y, px_x, pier_y + 6), fill=(116, 74, 38))
    # Pier support posts
    for post_x in (int(gw * 0.32), int(gw * 0.65)):
        draw.rectangle((post_x, pier_y + 6, post_x + 2, pier_y + 11), fill=(94, 58, 30))

    return img.resize((width, height), Image.Resampling.NEAREST)
