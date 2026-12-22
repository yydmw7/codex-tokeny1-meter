"""Visual & interaction verifier for both PySide6 Frosted-Glass HUD and Tk fallback.

Generates a high-DPI showcase sheet at dist/ui-preview.png rendered directly from
real HUD widgets against dark and light simulated desktop backdrops.
"""
import ctypes
from ctypes import wintypes
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont, ImageGrab

workspace = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(workspace / 'plugins/codex-usage-meter'))
from skins import read_preferences
from telemetry import SessionTelemetry
from transparent import DEFAULT_BG, KEY
from widget import Widget


def _sample_telemetry():
    t = SessionTelemetry(Path('unused'), 'demo-session')
    base = 1795000000
    rates = [
        ('t1', 0, 18000, 480, 180, 12000),
        ('t2', 20, 26000, 910, 320, 19000),
        ('t3', 50, 14000, 620, 210, 15000),
        ('t4', 70, 34000, 1080, 500, 24000),
        ('t5', 110, 22000, 690, 290, 21000),
        ('t6', 140, 100000, 4220, 1810, 38500),
    ]
    from datetime import datetime, timezone

    def iso(offset):
        return datetime.fromtimestamp(base + offset, timezone.utc).isoformat().replace('+00:00', 'Z')

    t.consume(dict(type='turn_context', timestamp=iso(0), payload=dict(model='gpt-6.3-astra')))
    for ident, sec, dur_ms, out_tok, reas_tok, in_tok in rates:
        t.consume(dict(type='event_msg', timestamp=iso(sec), payload=dict(type='task_started', turn_id=ident)))
        t.consume(dict(type='turn_context', timestamp=iso(sec), payload=dict(
            turn_id=ident, model='gpt-6.3-astra', effort='high')))
        t.consume(
            dict(
                type='token_usage_record',
                timestamp=iso(sec + 2),
                payload=dict(
                    thread_id='demo-session',
                    turn_id=ident,
                    response_id='resp-' + ident,
                    usage=dict(
                        input_tokens=in_tok,
                        cached_input_tokens=int(in_tok * 0.8),
                        output_tokens=out_tok,
                        reasoning_output_tokens=reas_tok,
                        total_tokens=in_tok + out_tok,
                    ),
                ),
            )
        )
        t.consume(
            dict(
                type='event_msg',
                timestamp=iso(sec + dur_ms // 1000),
                payload=dict(type='task_complete', turn_id=ident, duration_ms=dur_ms),
            )
        )
    t.totals = dict(
        input_tokens=1_256_000,
        cached_input_tokens=1_000_000,
        cache_write_input_tokens=0,
        output_tokens=42_000,
        reasoning_output_tokens=18_000,
        total_tokens=1_298_000,
    )
    return t


def _qt_grab_rgba(widget):
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage, QPainter

    dpr = 2.0
    img = QImage(round(widget.width * dpr), round(widget.height * dpr), QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.transparent)
    widget.render(img)
    raw = img.convertToFormat(QImage.Format_RGBA8888)
    buf = bytes(raw.constBits())
    return Image.frombuffer('RGBA', (raw.width(), raw.height()), buf, 'raw', 'RGBA', raw.bytesPerLine(), 1).copy()


def _make_grid_backdrop(w, h, dark=True):
    from PIL import ImageFilter

    bg = (14, 18, 27, 255) if dark else (231, 236, 244, 255)
    grid = (255, 255, 255, 10) if dark else (15, 23, 42, 12)
    img = Image.new('RGBA', (w, h), bg)
    # Soft ambient desktop glow blobs composited properly with alpha
    glow = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    if dark:
        gdraw.ellipse((-120, -100, 620, 540), fill=(56, 189, 248, 34))
        gdraw.ellipse((w - 580, h - 520, w + 140, h + 140), fill=(52, 211, 153, 28))
        gdraw.ellipse((w // 2 - 260, 280, w // 2 + 260, 820), fill=(99, 102, 241, 20))
    else:
        gdraw.ellipse((-100, -100, 560, 480), fill=(14, 165, 233, 26))
        gdraw.ellipse((w - 480, h - 480, w + 120, h + 120), fill=(16, 185, 129, 22))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=95))
    img = Image.alpha_composite(img, glow)

    grid_layer = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(grid_layer)
    for x in range(0, w, 36):
        draw.line([(x, 0), (x, h)], fill=grid, width=1)
    for y in range(0, h, 36):
        draw.line([(0, y), (w, y)], fill=grid, width=1)
    return Image.alpha_composite(img, grid_layer)


def verify_qt():
    from PySide6.QtWidgets import QApplication
    from hud_qt import QtHUDWindow

    app = QApplication.instance() or QApplication([])
    now = time.time()
    with tempfile.TemporaryDirectory() as folder:
        p = Path(folder)
        w = QtHUDWindow(home=p / 'home', data=p / 'data', start_services=False)
        try:
            w.host = dict(hwnd=101, x=-4000, y=100, width=1800, height=1100, work=[-4000, 100, -2200, 1200])
            w.sessions = [dict(id='demo-session', name='重构统计浮窗交互与外观')]
            w.thread = 'demo-session'
            w.app_active = True
            w.loading = False
            w.tail = _sample_telemetry()
            w.rate = 42.2
            w.performance = {'kind': 'completed_turn', 'duration_ms': 18400}
            w.recent = {'tokens_per_second': 36.8}
            w.total = 1_298_000
            normal_quota = [
                dict(window_minutes=300, remaining_percent=68, resets_at=now + 8070),
                dict(window_minutes=10080, remaining_percent=81, resets_at=now + 277200),
            ]
            low_quota = [
                dict(window_minutes=300, remaining_percent=12, resets_at=now + 3420),
                dict(window_minutes=10080, remaining_percent=26, resets_at=now + 172800),
            ]
            w.windows = normal_quota
            w.show_overlay()
            app.processEvents()

            user32 = ctypes.WinDLL('user32', use_last_error=True)
            user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            exstyle = user32.GetWindowLongPtrW(int(w.winId()), -20)
            assert exstyle & 0x80 and exstyle & 0x08000000 and not (exstyle & 0x40000), hex(exstyle)

            captures = {}

            def capture(key, skin, mode, hover=False, active=False, quota=None, error=None):
                w.set_skin(skin)
                w.error = error
                w.loading = False  # Exercise the warning banner with available statistics.
                w.tail.active = active
                w.performance = {
                    'kind': 'recorded_lower_bound' if active else 'completed_turn',
                    'duration_ms': 12400 if active else 18400,
                }
                w.rate = 54.8 if active else 42.2
                w.windows = quota if quota is not None else normal_quota
                w.hover = hover
                w.panel_open = False
                w.set_view_mode(mode)
                w._morph_anim.stop()
                w._toast_text = ''
                w._sync_size_immediate()
                app.processEvents()
                captures[key] = _qt_grab_rgba(w)

            capture('obsidian_pill_idle', 'obsidian', 'auto')
            capture('obsidian_pill_live', 'obsidian', 'auto', active=True)
            capture('obsidian_expanded', 'obsidian', 'expanded', hover=True)
            capture('obsidian_alert', 'obsidian', 'compact', hover=False, quota=low_quota, error='日志读取失败 · PermissionError')
            capture('obsidian_compact', 'obsidian', 'compact', hover=True)
            capture('forest_expanded', 'forest', 'expanded', hover=False)
            capture('frosted_pill', 'frosted', 'auto')
            capture('frosted_expanded', 'frosted', 'expanded', hover=True)
            capture('frosted_compact', 'frosted', 'compact', hover=False, quota=low_quota)

            # Compose high-DPI dark + light presentation canvas (2x retina, zero overlaps)
            below = 290 + max(captures[k].height for k in ('obsidian_expanded', 'frosted_expanded'))
            W, H = 2360, max(below + 80 + captures['obsidian_alert'].height, 590 + captures['forest_expanded'].height)
            split_x = 1560
            dark_panel = _make_grid_backdrop(split_x, H, dark=True)
            light_panel = _make_grid_backdrop(W - split_x, H, dark=False)
            sheet = Image.new('RGBA', (W, H))
            sheet.paste(dark_panel, (0, 0))
            sheet.paste(light_panel, (split_x, 0))
            draw = ImageDraw.Draw(sheet, 'RGBA')
            draw.line([(split_x, 0), (split_x, H)], fill=(148, 163, 184, 70), width=2)

            font_title = ImageFont.truetype(str(Path(os.environ['WINDIR']) / 'Fonts/msyhbd.ttc'), 26)
            font_sub = ImageFont.truetype(str(Path(os.environ['WINDIR']) / 'Fonts/msyh.ttc'), 19)

            def paste_card(key, label, x, y, dark=True):
                color = (203, 213, 225, 235) if dark else (51, 65, 85, 235)
                draw.text((x, y), label, font=font_sub, fill=color)
                img = captures[key]
                sheet.alpha_composite(img, (x, y + 32))

            from meter import VERSION
            draw.text((48, 28), f'Codex TokenY1 浮窗 HUD v{VERSION} · 暗色桌面预览', font=font_title, fill=(241, 245, 249, 255))
            paste_card('obsidian_pill_idle', '常驻极简胶囊 · 磨砂暗夜（静息默认态）', 48, 80, dark=True)
            paste_card('obsidian_pill_live', '常驻极简胶囊 · 实时生成脉冲态', 640, 80, dark=True)
            paste_card('obsidian_expanded', '悬停 / 点击展开 · 完整面板（本轮 / 累计分组 + 速率走势 + 重置倒计时）', 48, 218, dark=True)
            paste_card('obsidian_alert', '读取异常可点击重读横幅（直接左键触发重读）', 48, below, dark=True)
            paste_card('obsidian_compact', '双击切换 · 常驻精简速率卡', 804, 218, dark=True)
            paste_card('forest_expanded', '森林像素主题（保留复古点阵数字）', 804, 520, dark=True)

            draw.text((split_x + 48, 28), '浅色桌面 · 凝霜浅雾 & 低额度预警', font=font_title, fill=(15, 23, 42, 255))
            paste_card('frosted_pill', '常驻极简胶囊 · 凝霜浅雾', split_x + 48, 80, dark=False)
            paste_card('frosted_expanded', '悬停展开 · 凝霜浅雾完整面板', split_x + 48, 218, dark=False)
            paste_card('frosted_compact', '低额度红黄预警 · 精简速率卡', split_x + 48, below, dark=False)

            output = workspace / 'dist' / 'ui-preview.png'
            output.parent.mkdir(exist_ok=True)
            sheet.convert('RGB').save(output)
            return dict(qt_verified=True, qt_window_style=hex(exstyle), qt_cards=len(captures), preview=str(output))
        finally:
            w.meter.db.close()
            w.close()


def verify_tk_fallback():
    with tempfile.TemporaryDirectory() as folder:
        p = Path(folder)
        with patch('widget.threading.Thread'), patch('widget.IPCMonitor'), patch.object(Widget, 'lock_instance', return_value=True):
            w = Widget(home=p / 'home', data=p / 'data')
        try:
            for timer in w.root.tk.call('after', 'info'):
                w.root.after_cancel(timer)
            w.host = dict(hwnd=101, x=-4000, y=100, width=1800, height=1100, work=[-4000, 100, -2200, 1200])
            w.position(w.host)
            w.app_active = True
            w.loading = False
            w.tail = SimpleNamespace(
                active=False,
                model='gpt-5.4',
                observed_output=4220,
                reasoning=1800,
                read_warning=None,
                totals={'input_tokens': 1256000, 'output_tokens': 42000, 'cached_input_tokens': 1000000, 'total_tokens': 1298000},
                turn_usage=lambda: {'input_tokens': 38500, 'output_tokens': 4220, 'reasoning_output_tokens': 1800},
                turns={},
                completed_performance=lambda _: {},
            )
            w.rate = 42.2
            w.performance = {'kind': 'completed_turn', 'duration_ms': 18400}
            w.total = 1298000
            w.recent = {'tokens_per_second': 36.8}
            w.windows = [dict(window_minutes=300, remaining_percent=68), dict(window_minutes=10080, remaining_percent=81)]
            w.show_overlay()
            w.root.update()
            cases = 0
            for skin in ('obsidian', 'frosted', 'transparent', 'cream', 'forest'):
                w.set_skin(skin)
                for mode in ('full', 'compact', 'minimal'):
                    w.minimal = mode == 'minimal'
                    w.compact = mode == 'compact'
                    w.set_scale(1.0)
                    w.draw()
                    w.root.update_idletasks()
                    assert (w.root.winfo_width(), w.root.winfo_height()) == (w.width, w.height)
                    cases += 1
            w.thread = 'demo-session'
            w.tail = _sample_telemetry()
            w.set_view_mode('expanded')
            assert w.canvas.find_withtag('button-probe-open')
            w.probe_action('probe-open')
            assert w.canvas.find_withtag('button-probe-start') and w.canvas.find_withtag('button-probe-cancel')
            w.probe_action('probe-cancel')
            w.set_view_mode('compact')
            assert not w.canvas.find_withtag('button-probe-open')
            return dict(tk_fallback_cases=cases, tk_confirmation=True)
        finally:
            w.meter.db.close()
            w.close()


def main():
    summary = {}
    if importlib.util.find_spec('PySide6') is not None:
        summary.update(verify_qt())
    summary.update(verify_tk_fallback())
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == '__main__':
    main()
