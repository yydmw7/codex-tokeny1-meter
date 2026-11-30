"""Local appearance preferences, modern HUD glass themes, and speed motion."""
import json
import math
from pathlib import Path

from sizing import normalize_scale
from transparent import mix

SKINS = {
    'obsidian': '磨砂暗夜',
    'frosted': '凝霜浅雾',
    'transparent': '透明反色',
    'cream': '奶油暖纸',
    'forest': '森林像素',
}

DEFAULT_SKIN = 'obsidian'

VIEW_MODE_KEYS = ('auto', 'floating', 'compact', 'expanded')

# Rich theme definitions consumed by both PySide6 Acrylic HUD and Tk fallback.
HUD_THEMES = {
    'obsidian': dict(
        name='磨砂暗夜',
        dark=True,
        acrylic=True,
        acrylic_abgr=0xB8121620,
        bg='#141923',
        surface='#1b2230',
        surface_alpha=216,
        tile='#21293a',
        tile_alpha=155,
        border='#ffffff',
        border_alpha=30,
        inner_glow='#ffffff',
        inner_glow_alpha=18,
        fg='#f3f6fb',
        muted='#94a3b8',
        faint='#64748b',
        dim='#2a3345',
        accent='#38bdf8',
        live='#34d399',
        ok='#34d399',
        warn='#f59e0b',
        danger='#f87171',
        hover_bg='#ffffff',
        hover_alpha=26,
        tooltip_bg='#0b0f17',
        pixel_digits=False,
    ),
    'frosted': dict(
        name='凝霜浅雾',
        dark=False,
        acrylic=True,
        acrylic_abgr=0xC8F4F7FB,
        bg='#f4f7fb',
        surface='#f8fafd',
        surface_alpha=224,
        tile='#e7edf5',
        tile_alpha=175,
        border='#0f172a',
        border_alpha=24,
        inner_glow='#ffffff',
        inner_glow_alpha=160,
        fg='#0f172a',
        muted='#475569',
        faint='#64748b',
        dim='#d6dfeb',
        accent='#0284c7',
        live='#059669',
        ok='#059669',
        warn='#d97706',
        danger='#dc2626',
        hover_bg='#0f172a',
        hover_alpha=18,
        tooltip_bg='#1e293b',
        pixel_digits=False,
    ),
    'transparent': dict(
        name='透明反色',
        dark=True,
        acrylic=False,
        acrylic_abgr=0x00000000,
        bg='#211f1f',
        surface='#18191e',
        surface_alpha=150,
        tile='#24262e',
        tile_alpha=135,
        border='#ffffff',
        border_alpha=36,
        inner_glow='#ffffff',
        inner_glow_alpha=16,
        fg='#dee0e0',
        muted='#b2b6b8',
        faint='#8c9196',
        dim='#44474d',
        accent='#60a5fa',
        live='#34d399',
        ok='#34d399',
        warn='#fbbf24',
        danger='#f87171',
        hover_bg='#ffffff',
        hover_alpha=28,
        tooltip_bg='#111318',
        pixel_digits=False,
    ),
    'cream': dict(
        name='奶油暖纸',
        dark=False,
        acrylic=False,
        acrylic_abgr=0x00000000,
        bg='#f7f2e8',
        surface='#f7f2e8',
        surface_alpha=246,
        tile='#ece4d6',
        tile_alpha=235,
        border='#cbbba8',
        border_alpha=155,
        inner_glow='#fffdf8',
        inner_glow_alpha=190,
        fg='#453c38',
        muted='#72645d',
        faint='#918178',
        dim='#dcd2c5',
        accent='#9a5b3e',
        live='#3f8256',
        ok='#3f8256',
        warn='#c47a22',
        danger='#bd443c',
        hover_bg='#453c38',
        hover_alpha=20,
        tooltip_bg='#3b332f',
        pixel_digits=False,
    ),
    'forest': dict(
        name='森林像素',
        dark=True,
        acrylic=False,
        acrylic_abgr=0x00000000,
        bg='#1b3128',
        surface='#1b3128',
        surface_alpha=245,
        tile='#233f34',
        tile_alpha=235,
        border='#44715f',
        border_alpha=150,
        inner_glow='#a8cf9b',
        inner_glow_alpha=24,
        fg='#d7e9b2',
        muted='#9ebe98',
        faint='#789b79',
        dim='#315244',
        accent='#8fd68a',
        live='#6ee7b7',
        ok='#8fd68a',
        warn='#f5be4f',
        danger='#f27770',
        hover_bg='#d7e9b2',
        hover_alpha=24,
        tooltip_bg='#102019',
        pixel_digits=True,
    ),
}


def hud_theme(skin):
    """Return full theme token dictionary for the requested skin."""
    return dict(HUD_THEMES.get(skin, HUD_THEMES[DEFAULT_SKIN]))


def fixed_palette(skin):
    """Legacy Tk-compatible flat color dict for all non-transparent skins."""
    theme = HUD_THEMES.get(skin)
    if theme:
        return dict(
            bg=theme['bg'],
            fg=theme['fg'],
            muted=theme['muted'],
            faint=theme['faint'],
            dim=theme['dim'],
            accent=theme['accent'],
            tile=theme['tile'],
            live=theme['live'],
            ok=theme['ok'],
            warn=theme['warn'],
            danger=theme['danger'],
            border=mix(theme['fg'], theme['bg'], 0.22),
        )
    bg, fg = ('#f7f2e8', '#514742') if skin == 'cream' else ('#20392f', '#d4e5af')
    return dict(
        bg=bg,
        fg=fg,
        muted=mix(fg, bg, 0.81),
        faint=mix(fg, bg, 0.68),
        dim=mix(fg, bg, 0.18),
        accent='#885743' if skin == 'cream' else '#a8cf9b',
    )


def read_preferences(path):
    result = dict(
        skin=DEFAULT_SKIN,
        minimal=False,
        compact=False,
        pin=True,
        position=None,
        scale=1.0,
        view_mode='auto',
        hover_opens_panel=False,
    )
    try:
        value = json.loads(Path(path).read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            return result
        if value.get('skin') in SKINS:
            result['skin'] = value['skin']
        result['scale'] = normalize_scale(value.get('scale', 1.0))
        for key in ('minimal', 'compact', 'pin', 'hover_opens_panel'):
            if type(value.get(key)) is bool:
                result[key] = value[key]
        mode = value.get('view_mode')
        if mode in VIEW_MODE_KEYS:
            result['view_mode'] = mode
        elif 'minimal' in value or 'compact' in value:
            if result['minimal']:
                result['view_mode'] = 'auto'
            elif result['compact']:
                result['view_mode'] = 'compact'
            else:
                result['view_mode'] = 'auto'
        pos = value.get('position')
        if isinstance(pos, list) and len(pos) == 2 and all(type(n) is int and abs(n) <= 100000 for n in pos):
            result['position'] = pos
            size = value.get('position_size')
            if isinstance(size, list) and len(size) == 2 and all(type(n) is int and 0 < n <= 100000 for n in size):
                result['position_size'] = size
    except (OSError, ValueError, TypeError):
        pass
    return result


def write_preferences(path, skin, minimal, compact, pin=True, position=None, scale=1.0, view_mode='auto', position_size=None, hover_opens_panel=False):
    if skin not in SKINS:
        raise ValueError('Unknown skin')
    if view_mode not in VIEW_MODE_KEYS:
        view_mode = 'auto'
    path = Path(path)
    tmp = path.with_suffix('.tmp')
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(
        skin=skin,
        minimal=bool(minimal),
        compact=bool(compact),
        pin=bool(pin),
        position=position,
        scale=normalize_scale(scale),
        view_mode=view_mode,
        hover_opens_panel=bool(hover_opens_panel),
    )
    if position is not None and position_size:
        payload['position_size'] = list(position_size)
    tmp.write_text(json.dumps(payload), encoding='utf-8')
    tmp.replace(path)


def motion_cells(rate, active, loading, seconds, count=32):
    """Decorative intensity, never inferred token counts. Completed turns are still."""
    if loading:
        head = int(seconds * 8) % count
        return [max(0, 1 - ((head - i) % count) / 5) for i in range(count)]
    if not active:
        return [0.16] * count
    if rate is None or not math.isfinite(rate) or rate < 0:
        # A slow scanning highlight indicates waiting; no invented speed.
        head = int(seconds * 4) % count
    else:
        head = int(seconds * min(28, 3 + math.sqrt(rate) * 1.5)) % count
    return [max(0.08, 1 - ((head - i) % count) / 8) for i in range(count)]
