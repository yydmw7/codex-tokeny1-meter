import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from composer import ComposerStrip, composer_inks, free_composer_slot
from placement import OverlayPlacement


def controls(left=260, right=700, top=730, height=28):
    return [{'role': 'permission', 'bounds': [left-82, top, left, top+height]},
            {'role': 'model', 'bounds': [right, top, right+120, top+height]}]


class ComposerLayoutTests(unittest.TestCase):
    def test_strip_ink_matches_the_sampled_dark_toolbar_and_adapts_to_light(self):
        self.assertEqual(composer_inks('#2e2e2e'), ('#fcfcfc', '#949494'))
        self.assertEqual(composer_inks('#ffffff')[0], '#0d0d0d')

    def test_occupied_buttons_split_the_slot_and_an_ambiguous_pair_is_rejected(self):
        row = controls()
        blocked = [{'role': 'occupied', 'bounds': [300, 731, 425, 755]},
                   {'role': 'occupied', 'bounds': [390, 735, 460, 760]},
                   {'role': 'occupied', 'bounds': [470, 680, 600, 720]}]
        self.assertEqual(free_composer_slot(row+blocked), (460, 730, 700, 758))
        self.assertIsNone(free_composer_slot(row+[{'role': 'occupied', 'bounds': [258, 731, 704, 754]}]))
        self.assertIsNone(free_composer_slot(row+row))
        self.assertIsNone(free_composer_slot(row[:1]))
        self.assertIsNone(free_composer_slot([row[0], controls(top=768)[1]]))

    def test_fractional_zoom_and_offsets_fit_both_readouts_or_hide(self):
        for factor in (.8, 1, 1.25, 1.5, 2):
            for gap, expected in [(460, ComposerStrip.wide), (150, ComposerStrip.narrow), (49, None)]:
                with self.subTest(factor=factor, gap=gap):
                    slot = tuple(round(n*factor) for n in (-900, 720, -900+gap, 748))
                    frame = dict(x=-2400, y=-200, width=3000, height=2050, work=[-2400,-200,600,1850], composer_slot=slot)
                    strip = ComposerStrip.fit(frame)
                    if expected is None:
                        self.assertIsNone(strip)
                        continue
                    self.assertEqual(strip.logical_width, expected)
                    w, h = strip.size
                    self.assertTrue(slot[0] < strip.x < strip.x+w < slot[2])
                    self.assertTrue(slot[1] <= strip.y < strip.y+h <= slot[3])
                    _, y = strip.panel_position(350, 450)
                    self.assertEqual(y+450, slot[1])
                    self.assertTrue(strip.contains_anchor(strip.x+1, strip.row_top))

    def test_native_context_ring_can_turn_a_marginal_gap_into_speed_only(self):
        row = controls(100, 333)
        frame = dict(x=0, y=0, width=800, height=800, work=[0,0,800,800])
        frame['composer_slot'] = free_composer_slot(row)
        self.assertEqual(ComposerStrip.fit(frame).logical_width, ComposerStrip.wide)
        row.append({'role': 'occupied', 'bounds': [307, 735, 328, 756]})
        frame['composer_slot'] = free_composer_slot(row)
        strip = ComposerStrip.fit(frame)
        self.assertEqual(strip.logical_width, ComposerStrip.narrow)
        self.assertLess(strip.x + strip.size[0], 307)


class ComposerWindowTests(unittest.TestCase):
    def close_qt_window(self, app, window):
        from PySide6.QtCore import QEvent
        # These fixtures share QApplication with the later native menu tests.
        window.close()
        window.meter.db.close()
        window.deleteLater()
        app.sendPostedEvents(window, QEvent.DeferredDelete)

    @unittest.skipUnless(importlib.util.find_spec('PySide6'), 'Qt HUD requires PySide6')
    def test_inline_updates_paint_only_when_visible_text_changes_and_do_not_pulse(self):
        from PySide6.QtWidgets import QApplication
        from hud_qt import QtHUDWindow
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            w = QtHUDWindow(home=root/'home', data=root/'data', start_services=False)
            try:
                w.follow = False
                w.loading = False
                w.rate = 12.3
                w.accept_frames(self.frame(440))
                app.processEvents()
                snap = w.hud_snapshot()
                snap['header']['pulse'] = True
                with patch.object(w, 'hud_snapshot', return_value=snap), patch.object(w, 'update') as repaint:
                    w.draw()
                    repaint.reset_mock()
                    for _ in range(5):
                        w.draw()
                    repaint.assert_not_called()
                    self.assertFalse(w._pulse_timer.isActive())
                    # Sidebar collapse moves the row while the reading stays the same.
                    moved = self.frame(440)
                    moved['frames'][0]['composer_controls'] = controls(-4270, -3830)
                    old_x = w.x()
                    w.accept_frames(moved)
                    self.assertEqual(w.x(), old_x - 130)
                    repaint.assert_called_once()
                    repaint.reset_mock()
                    w.accept_frames(moved)
                    repaint.assert_not_called()
                    snap['composer'] = ('37.9 tok/s', '')
                    w.draw()
                    repaint.assert_called_once()
            finally:
                self.close_qt_window(app, w)

    def frame(self, gap):
        frame = dict(hwnd=77, pid=22, is_codex=True, x=-4400, y=0, width=1100, height=800,
                     work=[-4400,0,-3300,800], composer_controls=controls(-4140,-4140+gap))
        return dict(targets=1, foreground_pid=22, foreground_hwnd=77, frames=[frame])

    @unittest.skipUnless(importlib.util.find_spec('PySide6'), 'Qt HUD requires PySide6')
    def test_native_strip_keeps_the_toolbar_surface_and_uses_neutral_text_on_both_themes(self):
        from types import SimpleNamespace
        from PySide6.QtGui import QColor, QImage, QPainter
        from PySide6.QtWidgets import QApplication
        from hud_qt import QtHUDWindow
        app = QApplication.instance() or QApplication([])
        strip = ComposerStrip.fit(dict(x=0, y=0, width=500, height=100, composer_slot=(20,60,460,88)))
        snap = dict(composer=('38.6 tok/s', '累计 1.24M'))
        for bg in ('#2e2e2e', '#fafafa'):
            sample = QImage(*strip.size, QImage.Format_RGB32)
            sample.fill(QColor(bg))
            p = QPainter(sample)
            p.setRenderHint(QPainter.Antialiasing)
            try:
                QtHUDWindow._paint_composer_strip(SimpleNamespace(composer_strip=strip, composer_background=bg),
                                                  p, *strip.size, snap)
            finally:
                p.end()
            ink = {sample.pixelColor(x,y).name() for x in range(sample.width()) for y in range(sample.height())}
            primary, secondary = composer_inks(bg)
            self.assertTrue({primary, secondary}.issubset(ink))
            self.assertTrue(all(sample.pixelColor(x,y).name() == bg
                                for x in range(55) for y in range(sample.height())))
            self.assertTrue(all(sample.pixelColor(x,0).name() == bg for x in range(sample.width())))
            self.assertTrue(all(sample.pixelColor(0,y).name() == bg for y in range(sample.height())))

    @unittest.skipUnless(importlib.util.find_spec('PySide6'), 'Qt HUD requires PySide6')
    def test_qt_waits_for_current_generation_and_hides_when_data_disappears(self):
        from PySide6.QtWidgets import QApplication
        from hud_qt import QtHUDWindow
        from telemetry import SessionTelemetry
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            w = QtHUDWindow(home=Path(folder)/'home', data=Path(folder)/'data', start_services=False)
            try:
                w.follow, w.thread, w.load_target = False, 'chat', 'chat'
                w.fetch_prices = False
                w.accept_frames(self.frame(440))
                tail = SessionTelemetry('unused', 'chat')
                tail.totals = dict(total_tokens=200, input_tokens=180, cached_input_tokens=0, output_tokens=20)
                w.q.put(('loaded', (w.epoch - 1, 'chat', tail)))
                w.pump_queue()
                self.assertFalse(w.isVisible())
                w.q.put(('loaded', (w.epoch, 'chat', tail)))
                w.pump_queue()
                self.assertTrue(w.isVisible())
                self.assertEqual(w._paint_snapshot['composer'], ('累计 200', ''))
                tail.totals = None
                w.q.put(('polled', (w.epoch, tail)))
                w.pump_queue()
                self.assertFalse(w.isVisible())
                w.rate, w.total = float('nan'), -1
                w.draw()
                self.assertFalse(w.isVisible())
            finally:
                self.close_qt_window(app, w)

    @unittest.skipUnless(importlib.util.find_spec('PySide6'), 'Qt HUD requires PySide6')
    def test_qt_hides_empty_loading_and_reconnecting_windows_until_data_arrives(self):
        from PySide6.QtWidgets import QApplication
        from hud_qt import QtHUDWindow
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            w = QtHUDWindow(home=Path(folder)/'home', data=Path(folder)/'data', start_services=False)
            try:
                for gap in (440, 155, None):
                    frame = self.frame(gap or 440)
                    if gap is None:
                        del frame['frames'][0]['composer_controls']
                    frame['frames'][0]['headers'] = ['甲']
                    w.thread = w.load_target = w.confirmed_thread = 'a'
                    w.sessions = [dict(id='a', name='甲'), dict(id='b', name='乙')]
                    w.loading, w.rate, w.total = True, None, None
                    w.ipc = dict(connected=True, ids=['a'])
                    with patch.object(w, '_ui_show', wraps=w._ui_show) as show:
                        w.accept_frames(frame)
                        w.loading = False
                        w.draw()
                        app.processEvents()
                        show.assert_not_called()
                        self.assertFalse(w.isVisible())
                        w.total = 0
                        w.draw()
                        self.assertTrue(w.isVisible())
                        self.assertEqual(w._paint_snapshot['composer'], ('累计 0', ''))
                        w.rate, w.total = 38.6, 1_240_000
                        w.draw()
                        show.assert_called_once()
                        self.assertEqual(w._paint_snapshot['composer'], ('38.6 tok/s', '累计 1.24M'))
                    w.accept_ipc(dict(connected=False, ids=[]))
                    w.draw()
                    self.assertFalse(w.isVisible())
                    self.assertFalse(w._pulse_timer.isActive())
                    w.accept_ipc(dict(connected=True, ids=['a']))
                    w.draw()
                    self.assertTrue(w.isVisible())
                    frame['frames'][0]['headers'] = ['乙']
                    w.accept_frames(frame)
                    self.assertFalse(w.isVisible())
                    w.proposed = None
            finally:
                self.close_qt_window(app, w)

    @unittest.skipUnless(importlib.util.find_spec('PySide6'), 'Qt HUD requires PySide6')
    def test_screen_mapping_translates_the_row_with_the_host_on_a_scaled_left_monitor(self):
        from types import SimpleNamespace
        from PySide6.QtCore import QRect
        from hud_qt import _qt_host_frame
        screen = SimpleNamespace(geometry=lambda: QRect(-1920, 0, 1280, 720), devicePixelRatio=lambda: 1.5)
        frame = dict(x=-1920, y=0, width=1920, height=1080, work=[-1920,0,0,1080],
                     composer_slot=(-1470, 990, -1020, 1032))
        mapped = _qt_host_frame(frame, [screen])
        self.assertEqual(mapped['composer_slot'], (-1620, 660, -1320, 688))
        strip = ComposerStrip.fit(mapped)
        self.assertEqual(strip.size, (212, 24))
        self.assertEqual((strip.x, strip.y), (-1536, 662))

    @unittest.skipUnless(importlib.util.find_spec('PySide6'), 'Qt HUD requires PySide6')
    def test_qt_changes_width_hides_recovers_and_restores_the_manual_float(self):
        from PySide6.QtWidgets import QApplication
        from hud_qt import QtHUDWindow
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            w = QtHUDWindow(home=root/'home', data=root/'data', start_services=False)
            try:
                w.follow = False
                w.loading, w.rate = False, 38.6
                w.placement = OverlayPlacement([30, 45])
                w.set_hover_opens_panel(True)
                for gap, width in [(440, 212), (155, 106)]:
                    w.accept_frames(self.frame(gap))
                    self.assertTrue(w.visible)
                    self.assertEqual(w.geometry().width(), width)
                    strip = w.geometry()
                    w.hover = True
                    w._commit_hover_expand()
                    self.assertLess(w.geometry().bottom(), strip.top())
                    with patch('hud_qt.QCursor') as cursor:
                        cursor.pos.return_value = strip.center()
                        self.assertTrue(w._pointer_inside())
                    w.hover = False
                    w._commit_hover_collapse()
                    self.assertEqual(w.geometry(), strip)
                w.accept_frames(self.frame(55))
                self.assertFalse(w.visible)
                w.accept_frames(self.frame(440))
                self.assertTrue(w.visible)
                w.set_view_mode('floating')
                w._sync_size_immediate()
                self.assertIsNone(w.composer_strip)
                self.assertEqual(w.x(), -4370)
                self.assertEqual(w.y(), 45)
                app.processEvents()
            finally:
                self.close_qt_window(app, w)

    @unittest.skipUnless(os.name == 'nt', 'Windows Tk window')
    def test_tk_hides_until_measured_and_uses_available_values_in_both_widths(self):
        from widget import Widget
        with tempfile.TemporaryDirectory() as folder, patch.object(Widget, 'start_background_services', return_value=False):
            root = Path(folder)
            w = Widget(home=root/'home', data=root/'data')
            try:
                w.follow = False
                w.loading = False
                def painted():
                    return [w.canvas.itemcget(item, 'text') for item in w.canvas.find_all()
                            if w.canvas.type(item) == 'text' and w.canvas.itemcget(item,'text')]
                w.accept_frames(self.frame(440))
                self.assertEqual(w.root.state(), 'withdrawn')
                self.assertFalse(painted())
                w.rate, w.total = 0, 1_240_000
                w.draw()
                self.assertTrue(w.visible)
                self.assertIn('累计 1.24M', painted())
                moved = self.frame(440)
                moved['frames'][0]['composer_controls'] = controls(-4270, -3830)
                with patch.object(w.canvas, 'itemconfigure', wraps=w.canvas.itemconfigure) as repaint:
                    w.accept_frames(moved)
                    self.assertTrue(repaint.called)
                    repaint.reset_mock()
                    w.accept_frames(moved)
                    repaint.assert_not_called()
                self.assertIn('累计 1.24M', painted())
                w.accept_frames(self.frame(155))
                self.assertEqual(painted(), ['0.0 tok/s'])
                before = w.canvas.find_all()
                snap = w.hud_snapshot()
                snap['composer'] = ('41.2 tok/s', '')
                w._draw_composer_strip(w.composer_strip, snap)
                self.assertEqual(before, w.canvas.find_all())
                self.assertEqual(painted(), ['41.2 tok/s'])
                w.hover = True
                w.draw()
                self.assertEqual(painted(), ['0.0 tok/s'])
                w.loading = True
                w.draw()
                self.assertFalse(w.visible)
                self.assertEqual(w.root.state(), 'withdrawn')
                w.loading = False
                w.rate = None
                w.draw()
                self.assertTrue(w.visible)
                self.assertEqual(painted(), ['累计 1.24M'])
                w.rate = 41.2
                w.draw()
                self.assertTrue(all('button-expand' in w.canvas.gettags(i) for i in w.canvas.find_all()))
                w.button_actions['expand']()
                self.assertIn('对话累计', painted())
                w.hover = False
                w.draw()
                self.assertIn('费用估算 · 人民币', painted())
                w.button_actions['collapse']()
                w.accept_frames(self.frame(440))
                self.assertIn('累计 1.24M', painted())
                snap = w.hud_snapshot()
                note = '更新失败，沿用缓存 · 128 条待定价 · 用量记录不完整 · 未记速度按标准档' * 3
                snap['cost'] = dict(turn='¥37.28', session='¥123,456,789.99（部分）', fx_date='2026-11-27', note=note)
                with patch.object(w, 'hud_snapshot', return_value=snap):
                    w.set_panel_open(True)
                    for scale in (.75, 1, 1.5):
                        w.set_scale(scale)
                        item = next(i for i in w.canvas.find_all()
                                    if w.canvas.type(i) == 'text' and w.canvas.itemcget(i,'text') == note)
                        box = w.canvas.bbox(item)
                        self.assertLessEqual(box[2], w.width)
                        self.assertLessEqual(box[3], w.height-round(8*w.render_scale))
                w.accept_frames(self.frame(55))
                self.assertFalse(w.visible)
            finally:
                w.close()
                w.meter.db.close()
