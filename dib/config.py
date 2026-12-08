"""Product constants shared by the window, the single-instance guard and the build."""
from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlencode

from . import __version__

# Single source of truth for the release version. The build script reads it.
VERSION: str = __version__
VERSION_PARTS = tuple(int(part) for part in VERSION.split('.'))
if len(VERSION_PARTS) != 3 or any(part < 0 for part in VERSION_PARTS):
    raise RuntimeError(f'Invalid version: {VERSION!r}')

PRODUCT_NAME = '摸鱼台球'
PRODUCT_NAME_EN = 'MoyuBilliards'
INTERNAL_NAME = 'DesktopIconBilliards'
AUTHOR = '摸鱼大王'
# Shown next to the version, in the compact layouts, on the result window and faintly on the
# table, so screenshots and recordings of the game keep their source.
CREDIT = '作者: 摸鱼大王'
CREDIT_URL = ''
GITHUB_OWNER = 'HWC07666'
GITHUB_REPO = '-'
REPOSITORY_URL = f'https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}'
DOUYIN_CREDIT = '作者: 摸鱼大王'
DOUYIN_URL = ''
# Author credit printed on the shareable result card.
SITE_TEXT = '作者: 摸鱼大王'
WINDOW_TITLE = f'{PRODUCT_NAME} {VERSION}'

BASE = Path(__file__).resolve().parent.parent
ASSETS = BASE / 'assets'
ICON_PATH = ASSETS / 'desktop-icon-billiards.ico'

DEFAULT_UPDATE_URL = f'https://cdn.jsdelivr.net/gh/{GITHUB_OWNER}/{GITHUB_REPO}@main/update.json'
UPDATE_URL = os.environ.get('DIB_UPDATE_URL', DEFAULT_UPDATE_URL).strip()

# Origin of the ranking server (https, no path). Empty disables the ranking feature.
DEFAULT_RANK_URL = 'https://billiards-rank-api.liuxiaogang.com'
RANK_URL = os.environ.get('DIB_RANK_URL', DEFAULT_RANK_URL).strip()

# Separate app identity and a shared guard for the Explorer icon layer.
DESKTOP_GUARD = r'Local\MusicRhythmNativeV2'
MUTEX = r'Local\DesktopIconBilliards'
VERSION_PROPERTY = 'DesktopIconBilliards.Version'
EXE_PATTERN = r'DesktopIconBilliards-(\d+\.\d+\.\d+)-win-x64\.exe'

# Ctrl+Alt+X stops the game, restores the desktop and exits.
HOTKEY_ID = 0x5A32
HOTKEY_MODIFIERS = 0x4000 | 0x2 | 0x1  # MOD_NOREPEAT | MOD_CONTROL | MOD_ALT
HOTKEY_VK = 0x58  # X

# Default boss-hide hotkey: F12 hides the entire game and shows the real desktop; press again to restore.
HIDE_HOTKEY_ID = 0x5A33
HIDE_HOTKEY_MODIFIERS = 0
HIDE_HOTKEY_VK = 0x7B  # VK_F12
HIDE_HOTKEY_LABEL = 'F12'
