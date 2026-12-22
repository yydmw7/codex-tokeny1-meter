"""Unit tests for the redesigned HUD view model, telemetry grouping, and Qt HUD."""
import ctypes
from ctypes import wintypes
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hud_model import (
    anchored_morph_position,
    build_hud_snapshot,
    clean_model_name,
    compact_tokens,
    cycle_view_mode,
    format_duration_ms,
    format_reset_countdown,
    hud_dimensions,
    quota_alert_level,
    recent_turn_history,
)
from telemetry import SessionTelemetry
from test_telemetry import amount, end, obj, raw, snap, start

HAS_PYSIDE6 = importlib.util.find_spec('PySide6') is not None


class HUDModelTests(unittest.TestCase):
    def test_formatting_helpers_keep_unknown_distinct_from_zero(self):
        self.assertEqual(compact_tokens(None), '—')
        self.assertEqual(compact_tokens(0), '0')
        self.assertEqual(compact_tokens(4220), '4.2K')
        self.assertEqual(compact_tokens(1_298_000), '1.30M')
        self.assertEqual(format_duration_ms(None), '—')
        self.assertEqual(format_duration_ms(0), '—')
        self.assertEqual(format_duration_ms(18400), '18.4s')
        self.assertEqual(format_duration_ms(12400, provisional=True), '~12.4s')
        self.assertEqual(format_duration_ms(84000), '1m 24s')
        self.assertEqual(format_reset_countdown(None), '')
        self.assertEqual(format_reset_countdown(1000, now=1000), '待刷新')
        self.assertEqual(format_reset_countdown(1000 + 7500, now=1000), '2小时05分后重置')
        self.assertEqual(format_reset_countdown(1000 + 90000, now=1000), '1天1小时后重置')
        self.assertEqual(clean_model_name('未知模型'), '')
        self.assertEqual(clean_model_name('gpt-5.4'), 'gpt-5.4')

    def test_quota_alert_levels(self):
        self.assertEqual(quota_alert_level(None), 'unknown')
        self.assertEqual(quota_alert_level(68), 'ok')
        self.assertEqual(quota_alert_level(25), 'warn')
        self.assertEqual(quota_alert_level(14.9), 'critical')
        self.assertEqual(quota_alert_level(0), 'critical')

    def test_grouped_snapshot_separates_current_turn_from_session_totals(self):
        t = SessionTelemetry(Path('unused'), 's1')
        t.consume(obj('turn_context', dict(model='gpt-5.4'), 0))
        t.consume(start('t1', 0))
        t.consume(raw('r1', 't1', 's1', 2, amount(i=5000, o=1000, c=4000, r=400)))
        t.consume(snap(amount(i=5000, o=1000, c=4000, r=400), 3))
        t.consume(end('t1', 20000, 20))
        t.consume(start('t2', 21))
        t.consume(raw('r2', 't2', 's1', 23, amount(i=12000, o=4200, c=9600, r=1800)))
        t.consume(snap(amount(i=1_256_000, o=42_000, c=1_000_000, r=18_000), 24))
        t.consume(end('t2', 100000, 55))

        perf = t.performance()
        recent = t.recent_average()
        snapshot = build_hud_snapshot(
            thread='s1',
            sessions=[dict(id='s1', name='重新设计统计插件 UI')],
            follow=True,
            loading=False,
            tail=t,
            rate=perf['tokens_per_second'],
            performance=perf,
            recent=recent,
            total=t.totals['total_tokens'],
            windows=[
                dict(window_minutes=300, remaining_percent=22, resets_at=2000 + 8100),
                dict(window_minutes=10080, remaining_percent=81, resets_at=2000 + 270000),
            ],
            now_wall=2000,
            now_mono=50,
        )

        # Header
        self.assertEqual(snapshot['header']['chat_title'], '重新设计统计插件 UI')
        self.assertEqual(snapshot['header']['model'], 'gpt-5.4')
        self.assertEqual(snapshot['header']['status_code'], 'calibrated')
        self.assertFalse(snapshot['header']['pulse'])

        # Group 1: Current turn ONLY (never mixed with session totals)
        self.assertEqual(snapshot['turn']['output_text'], '4.2K')
        self.assertEqual(snapshot['turn']['input_text'], '12.0K')
        self.assertEqual(snapshot['turn']['reasoning_badge'], '1.8K (43%)')
        self.assertEqual(snapshot['turn']['duration_text'], '1m 40s')
        self.assertEqual(snapshot['turn']['completed_turns'], 2)
        self.assertEqual(len(snapshot['turn']['sparkline']), 2)
        self.assertTrue(all(pt['valid'] for pt in snapshot['turn']['sparkline']))

        # Group 2: Session cumulative totals
        self.assertEqual(snapshot['session']['total_text'], '1.30M')
        self.assertEqual(snapshot['session']['input_text'], '1.26M')
        self.assertEqual(snapshot['session']['output_text'], '42.0K')
        self.assertEqual(snapshot['session']['cached_text'], '1.00M')
        self.assertEqual(snapshot['session']['cache_hit_text'], '79.6%')

        # Group 3: Account quotas with reset countdown & alert levels
        self.assertEqual(snapshot['quotas'][0]['alert_level'], 'warn')
        self.assertIn('小时', snapshot['quotas'][0]['reset_text'])
        self.assertEqual(snapshot['quotas'][1]['alert_level'], 'ok')
        self.assertEqual(snapshot['pill_secondary']['tone'], 'warn')
        self.assertIn('22%', snapshot['pill_secondary']['text'])

    def test_failed_turn_is_never_fabricated_in_sparkline(self):
        t = SessionTelemetry(Path('unused'), 's1')
        t.consume(start('t1', 0))
        t.consume(raw('r1', 't1', 's1', 1, amount(o=100)))
        t.consume(end('t1', 10000, 10))
        t.consume(start('t2', 11))
        t.consume(raw('r2', 't2', 's1', 12, amount(o=50)))
        t.consume(end('t2', 5000, 16, error={'message': 'aborted'}))
        points, count = recent_turn_history(t)
        self.assertEqual(count, 2)
        self.assertTrue(points[0]['valid'])
        self.assertFalse(points[1]['valid'])
        self.assertIsNone(points[1]['rate'])

    def test_feedback_banner_assigns_direct_click_actions(self):
        err = build_hud_snapshot(error='日志读取失败 · PermissionError', loading=True, now_mono=100)
        self.assertTrue(err['feedback']['visible'])
        self.assertEqual(err['feedback']['action'], 'retry')
        self.assertEqual(err['pill_secondary']['action'], 'retry')

        timeout = build_hud_snapshot(loading=True, loading_since=10, now_mono=30)
        self.assertTrue(timeout['feedback']['visible'])
        self.assertEqual(timeout['feedback']['level'], 'timeout')
        self.assertEqual(timeout['feedback']['action'], 'choose')

        dup = build_hud_snapshot(loading=True, loading_since=28, route_status='同名对话待识别 · 右键可手动固定', now_mono=30)
        self.assertTrue(dup['feedback']['visible'])
        self.assertEqual(dup['feedback']['action'], 'choose')
        unresolved = build_hud_snapshot(loading=True, loading_since=5, route_status='同名对话待识别 · 右键可手动固定', now_mono=30)
        self.assertEqual(unresolved['feedback']['message'], '同名对话待识别')
        self.assertEqual(unresolved['header']['status_label'], '待选对话')

    def test_anchored_morph_expands_inward_in_all_quadrants_and_negative_monitors(self):
        # Bottom-right dock: expands upward and leftward, right/bottom edges stay pinned!
        bounds = (0, 0, 1920, 1040)
        x, y = anchored_morph_position(1640, 960, 248, 42, 344, 340, bounds)
        self.assertEqual((x + 344, y + 340), (1640 + 248, 960 + 42))

        # Top-left dock: expands downward and rightward, top/left edges stay pinned!
        x, y = anchored_morph_position(30, 50, 248, 42, 344, 340, bounds)
        self.assertEqual((x, y), (30, 50))

        # Negative secondary monitor bottom-right
        neg = (-1920, 0, 0, 1040)
        x, y = anchored_morph_position(-280, 960, 248, 42, 344, 340, neg)
        self.assertEqual((x + 344, y + 340), (-32, 1002))
        self.assertGreaterEqual(x, -1920)
        self.assertLessEqual(x + 344, 0)

    def test_view_mode_cycle_and_dimensions(self):
        self.assertEqual(cycle_view_mode('auto'), 'compact')
        self.assertEqual(cycle_view_mode('compact'), 'expanded')
        self.assertEqual(cycle_view_mode('expanded'), 'auto')
        self.assertEqual(hud_dimensions('pill', 2, False), (264, 42))
        self.assertGreater(hud_dimensions('expanded', 2, True, True)[1], hud_dimensions('expanded', 0, False, False)[1])


@unittest.skipUnless(HAS_PYSIDE6, 'PySide6 not installed')
class QtHUDSmokeTests(unittest.TestCase):
    def test_wrapped_detail_content_and_feedback_fit_the_painted_card(self):
        from PySide6.QtGui import QFontMetricsF
        from PySide6.QtWidgets import QApplication
        from hud_qt import QtHUDWindow, WRAPPED_TEXT
        from PySide6.QtCore import QRectF

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            w = QtHUDWindow(home=root/'home', data=root/'data', start_services=False)
            try:
                w.view_mode = 'expanded'
                w.sessions = [dict(id='chat', name='核对统计刷新过程中的状态栏以及费用估算完整显示的情况')]
                w.thread = 'chat'
                snap = w.hud_snapshot()
                note = '更新失败，沿用缓存 · 128 条待定价 · 用量记录不完整 · 未记速度按标准档' * 3
                snap['cost'] = dict(turn='¥119.29', session='¥123,456,789.99（部分）', fx_date='2026-11-27', note=note)
                quota = dict(label='7 天额度', reset_text='', alert_level='ok', remaining_text='余 72%', remaining_percent=72)
                for count in (0, 1, 2):
                    for spark in ([], [dict(valid=True, rate=42)]*3):
                        for feedback in (False, True):
                            snap['quotas'] = [quota]*count
                            snap['turn']['sparkline'] = spark
                            snap['feedback'].update(visible=feedback, level='warning', action='retry', action_label='重读', message='正在重读')
                            w._sync_size_immediate(snap)
                            w.grab()
                            regions = {action: rect for rect, action, _ in w._hit_regions}
                            note_rect = regions['cost-note']
                            text_height = QFontMetricsF(w._font(9.5)).boundingRect(
                                QRectF(0, 0, note_rect.width(), 10000), WRAPPED_TEXT, note).height()
                            self.assertGreater(text_height, 14)
                            self.assertGreaterEqual(note_rect.height(), text_height)
                            last = regions['retry'] if feedback else note_rect
                            if feedback:
                                self.assertGreater(last.top(), note_rect.bottom())
                            self.assertGreaterEqual(w.logical_height-last.bottom(), 12)
                            title = snap['header']['full_title']
                            self.assertNotIn('…', title)
                            self.assertGreater(regions['chat-title'].width(), 300)
            finally:
                w.close()
                w.meter.db.close()

    def test_native_host_and_legacy_offsets_on_mixed_dpi_monitors(self):
        from PySide6.QtCore import QRect
        from hud_qt import _qt_host_frame
        from placement import OverlayPlacement

        screens = [
            SimpleNamespace(geometry=lambda: QRect(0, 0, 2048, 1152), devicePixelRatio=lambda: 1.25),
            SimpleNamespace(geometry=lambda: QRect(-1920, 0, 1920, 1080), devicePixelRatio=lambda: 1.0),
        ]
        frame = dict(x=0, y=0, width=2560, height=1380, work=[0, 0, 2560, 1380])
        logical = _qt_host_frame(frame, screens)
        placement = OverlayPlacement([1966, 589])
        self.assertEqual(logical['work'], [0, 0, 2048, 1104])
        self.assertEqual(placement.position(logical, 358, 57), (1573, 471))
        self.assertEqual(placement.move(logical, 1000, 600, 358, 57), (1000, 600))
        self.assertEqual(placement.current_offset(logical), [1250, 750])
        negative = dict(x=-1920, y=0, width=1920, height=1040, work=[-1920, 0, 0, 1040])
        self.assertEqual(_qt_host_frame(negative, screens), dict(negative, device_pixel_ratio=1))
        scaled_left = SimpleNamespace(geometry=lambda: QRect(-1920, 0, 1280, 720), devicePixelRatio=lambda: 1.5)
        self.assertEqual(_qt_host_frame(negative, [screens[0], scaled_left])['work'], [-1920, 0, -640, 693])

    def test_window_manager_close_stops_runtime(self):
        from PySide6.QtWidgets import QApplication, QWidget
        from hud_qt import QtHUDWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            window = QtHUDWindow(home=path/'home', data=path/'data', start_services=False)
            try:
                window.app_active, window.loading, window.rate = True, False, 42.2
                window.show_overlay()
                app.processEvents()
                QWidget.close(window)  # window manager bypasses the Python close() method
                self.assertTrue(window.closed)
                self.assertTrue(window.capture_stop.is_set())
                self.assertEqual(window.exit_code, 0)
            finally:
                window.close()
                window.meter.db.close()

    def test_qt_hud_renders_all_states_and_keeps_win32_noactivate_toolwindow(self):
        from PySide6.QtWidgets import QApplication
        from hud_qt import QtHUDWindow

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)
            w = QtHUDWindow(home=p / 'home', data=p / 'data', start_services=False)
            try:
                w.host = dict(hwnd=101, x=-4000, y=100, width=1800, height=1100, work=[-4000, 100, -2200, 1200])
                w.sessions = [dict(id='s1', name='重构统计浮窗 UI')]
                w.thread = 's1'
                w.loading = False
                w.app_active = True
                w.tail = SimpleNamespace(
                    active=False,
                    model='gpt-5.4',
                    observed_output=4220,
                    reasoning=1800,
                    read_warning=None,
                    totals={'input_tokens': 1_256_000, 'output_tokens': 42_000, 'cached_input_tokens': 1_000_000, 'total_tokens': 1_298_000},
                    turn_usage=lambda: {'input_tokens': 38500, 'output_tokens': 4220, 'reasoning_output_tokens': 1800},
                    turns={},
                    completed_performance=lambda _: {},
                )
                w.rate = 42.2
                w.performance = {'kind': 'completed_turn', 'duration_ms': 18400}
                w.recent = {'tokens_per_second': 36.8}
                w.total = 1_298_000
                w.windows = [dict(window_minutes=300, remaining_percent=68, resets_at=9999999999)]
                w.show_overlay()
                app.processEvents()

                # Verify Win32 non-intrusive overlay style flags (WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, no APPWINDOW)
                if os.name == 'nt':
                    user32 = ctypes.WinDLL('user32', use_last_error=True)
                    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
                    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
                    exstyle = user32.GetWindowLongPtrW(int(w.winId()), -20)
                    self.assertTrue(exstyle & 0x80)
                    self.assertTrue(exstyle & 0x08000000)
                    self.assertFalse(exstyle & 0x40000)

                for skin in ('obsidian', 'frosted', 'transparent', 'cream', 'forest'):
                    w.set_skin(skin)
                    for mode in ('auto', 'compact', 'expanded'):
                        w.set_view_mode(mode)
                        w._morph_anim.stop()
                        w._sync_size_immediate()
                        pix = w.grab()
                        self.assertFalse(pix.isNull())
                        self.assertGreater(pix.width(), 100)
                        self.assertGreater(pix.height(), 30)
            finally:
                w.meter.db.close()
                w.close()


if __name__ == '__main__':
    unittest.main()
