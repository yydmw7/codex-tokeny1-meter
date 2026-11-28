import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from composer import ComposerStrip, free_composer_slot
from placement import OverlayPlacement


def controls(left=260, right=700, top=730, height=28):
    return [{'role': 'permission', 'bounds': [left-82, top, left, top+height]},
            {'role': 'model', 'bounds': [right, top, right+120, top+height]}]


class ComposerLayoutTests(unittest.TestCase):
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
                    strip = ComposerStrip.fit(frame, 1)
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


class ComposerWindowTests(unittest.TestCase):
    def frame(self, gap):
        frame = dict(hwnd=77, pid=22, is_codex=True, x=-4400, y=0, width=1100, height=800,
                     work=[-4400,0,-3300,800], composer_controls=controls(-4140,-4140+gap))
        return dict(targets=1, foreground_pid=22, foreground_hwnd=77, frames=[frame])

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
        strip = ComposerStrip.fit(mapped, 1)
        self.assertEqual(strip.size, (212, 24))
        self.assertEqual((strip.x, strip.y), (-1576, 662))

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
                w.placement = OverlayPlacement([30, 45])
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
                w.close()
                w.meter.db.close()

    @unittest.skipUnless(os.name == 'nt', 'Windows Tk window')
    def test_tk_displays_total_only_in_the_wide_strip_and_restores_it_after_hover(self):
        from widget import Widget
        with tempfile.TemporaryDirectory() as folder, patch.object(Widget, 'start_background_services', return_value=False):
            root = Path(folder)
            w = Widget(home=root/'home', data=root/'data')
            try:
                w.follow = False
                def painted():
                    return [w.canvas.itemcget(item, 'text') for item in w.canvas.find_all() if w.canvas.type(item) == 'text']
                w.accept_frames(self.frame(440))
                self.assertIn('累计 —', painted())
                w.accept_frames(self.frame(155))
                self.assertEqual(painted(), ['-- tok/s'])
                w.hover = True
                w.draw()
                self.assertIn('对话累计', painted())
                w.hover = False
                w.accept_frames(self.frame(440))
                self.assertIn('累计 —', painted())
                w.accept_frames(self.frame(55))
                self.assertFalse(w.visible)
            finally:
                w.close()
                w.meter.db.close()
