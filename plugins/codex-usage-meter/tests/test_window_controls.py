"""Interaction regressions using mock widgets; never operate the desktop."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from placement import OverlayPlacement
from widget import Widget


def event(x=410,y=220,widget=None):
    return SimpleNamespace(x_root=x,y_root=y,x=10,y=20,widget=widget)


class WindowControlTests(unittest.TestCase):
    def widget(self,pin=False):
        w=Widget.__new__(Widget)
        w.root=Mock();w.root.winfo_x.return_value=400;w.root.winfo_y.return_value=200
        w.canvas=Mock();w.canvas.gettags.return_value=();w.button_actions={}
        w.pin=pin;w.pin_var=Mock();w.drag_offset=None;w.manual=False
        w._press_origin=None;w._pressed_button=None;w._drag_moved=False
        w.resize_state=None;w.scale=1.0;w.render_scale=1.0;w.scale_var=Mock()
        w.logical_width=344;w.logical_height=338;w.width=344;w.height=338;w.placement=OverlayPlacement()
        w.host=dict(hwnd=99,x=100,y=50,width=1000,height=700,work=(0,0,1920,1080))
        w.save_preferences=Mock();w.draw=Mock();w.menu=Mock()
        return w

    def enable_scaled_redraw(self,w):
        # Exercise the real resize interaction without creating or repainting Tk items.
        def redraw():
            w.render_scale=w.scale
            w.width=round(w.logical_width*w.scale);w.height=round(w.logical_height*w.scale)
        w.draw.side_effect=redraw

    def test_locked_overlay_cannot_begin_or_continue_a_drag(self):
        w=self.widget(pin=True)
        w.drag_start(event());w.drag(event(600,400));w.drag_end()
        self.assertIsNone(w.drag_offset);self.assertFalse(w.manual)
        w.root.geometry.assert_not_called();w.save_preferences.assert_not_called()
        # A delayed motion event after a lock transition must also be harmless.
        w.drag_offset=(10,20);w.drag(event(600,400))
        w.root.geometry.assert_not_called()

    def test_pin_switch_unlocks_dragging_without_disabling_topmost(self):
        w=self.widget(pin=True)
        w.toggle_pin();self.assertFalse(w.pin);w.pin_var.set.assert_called_once_with(False)
        w.save_preferences.assert_called_once();w.root.attributes.assert_not_called()
        w.drag_start(event());w.drag(event(510,350))
        self.assertTrue(w.manual);w.root.geometry.assert_called_once_with('+500+330')

    def test_drag_release_saves_final_relative_position_once_and_releases_offset(self):
        w=self.widget()
        w.drag_start(event());w.drag(event(500,300));w.drag(event(510,350))
        self.assertEqual(w.placement.current_offset(w.host),[400,280])
        w.save_preferences.assert_not_called()
        w.drag_end(event(510,350));w.drag_end(event(510,350))
        self.assertIsNone(w.drag_offset);w.save_preferences.assert_called_once()
        w.canvas.configure.assert_called_with(cursor='')

    def test_control_button_press_cannot_start_a_drag(self):
        w=self.widget();w.canvas.gettags.return_value=('button-258',)
        w.drag_start(event());w.drag(event(600,400))
        self.assertIsNone(w.drag_offset);w.root.geometry.assert_not_called()
        self.assertIsNone(w.resize_state);w.canvas.grab_set.assert_not_called()

    def test_button_click_requires_release_over_the_same_control_without_dragging(self):
        w=self.widget(); action=Mock(); w.button_actions={'theme':action}
        w.canvas.gettags.return_value=('button-theme',)
        w.canvas.find_overlapping.return_value=(11,)
        w.drag_start(event());action.assert_not_called()
        w.drag(event(411,220));w.drag_end(event(411,220));action.assert_called_once()
        w.drag_start(event());w.drag(event(450,220));w.drag_end(event());action.assert_called_once()
        w.drag_start(event());w.canvas.gettags.return_value=('button-close',)
        w.drag_end(event());action.assert_called_once()
        w.save_preferences.assert_not_called()

    def test_release_uses_last_pointer_position_even_if_motion_was_coalesced(self):
        w=self.widget();w.drag_start(event());w.drag(event(500,300));w.drag_end(event(510,350))
        self.assertEqual(w.placement.current_offset(w.host),[400,280])

    def test_configure_events_never_change_manual_position_state(self):
        for manual in (False,True):
            with self.subTest(manual=manual):
                w=self.widget();w.manual=manual;w.last_position=(300,100);w.auto_position=(300,100)
                w.moved(event(widget=w.root))
                self.assertEqual(w.last_position,(400,200));self.assertEqual(w.manual,manual)
                w.save_preferences.assert_not_called()

    def test_child_configure_does_not_change_last_position(self):
        w=self.widget();w.last_position=(300,100)
        w.moved(event(widget=object()))
        self.assertEqual(w.last_position,(300,100))

    def test_enabling_conversation_follow_preserves_manual_placement(self):
        w=self.widget();w.follow=False;w.loading=False;w.load_target='previous'
        w.placement.move(w.host,500,330,w.width,w.height);w.manual=True
        w.enable_follow()
        self.assertTrue(w.follow);self.assertTrue(w.loading);self.assertIsNone(w.load_target)
        self.assertTrue(w.manual);self.assertEqual(w.placement.current_offset(w.host),[400,280])
        w.root.geometry.assert_not_called()

    def test_route_position_update_does_not_snap_window_during_drag(self):
        w=self.widget();w.drag_start(event())
        w.position(w.host)
        w.root.geometry.assert_not_called()

    def test_locked_overlay_can_resize_from_southeast_grip(self):
        w=self.widget(pin=True);self.enable_scaled_redraw(w)
        w.canvas.gettags.return_value=('resize-se',)
        w.drag_start(event(744,538))
        self.assertEqual(w.resize_state['corner'],'se');self.assertIsNone(w.drag_offset)
        w.canvas.grab_set.assert_called_once()
        w.drag(event(916,707))
        self.assertEqual(w.scale,1.5);self.assertEqual((w.width,w.height),(516,507))
        self.assertEqual(w.resize_state['position'],(400,200));self.assertTrue(w.pin)
        w.root.geometry.assert_called_once_with('516x507+400+200')
        w.root.attributes.assert_not_called()

    def test_northwest_resize_preserves_initial_bottom_right_anchor(self):
        w=self.widget();self.enable_scaled_redraw(w)
        w.root.winfo_x.return_value=500;w.root.winfo_y.return_value=300
        w.canvas.gettags.return_value=('resize-nw',)
        w.drag_start(event(510,320));initial_right=500+w.width;initial_bottom=300+w.height
        w.drag(event(338,151))
        x,y=w.resize_state['position']
        self.assertEqual(w.scale,1.5)
        self.assertEqual((x+w.width,y+w.height),(initial_right,initial_bottom))
        self.assertEqual((x,y),(328,131))
        # Continued motion must still anchor to the initial corner, without accumulating drift.
        w.drag(event(424,235.5));x,y=w.resize_state['position']
        self.assertEqual((x+w.width,y+w.height),(initial_right,initial_bottom))

    def test_route_position_update_does_not_dock_during_resize(self):
        w=self.widget();w.canvas.gettags.return_value=('resize-se',)
        w.drag_start(event(744,538));w.position(w.host)
        w.root.geometry.assert_not_called();self.assertIsNotNone(w.resize_state)

    def test_resize_release_persists_once_and_releases_capture(self):
        w=self.widget(pin=True);self.enable_scaled_redraw(w)
        w.canvas.gettags.return_value=('resize-se',)
        w.drag_start(event(744,538));w.drag(event(830,622.5));w.drag(event(916,707))
        w.save_preferences.assert_not_called();w.canvas.grab_release.assert_not_called()
        w.drag_end(event(916,707));w.drag_end(event(916,707))
        self.assertIsNone(w.resize_state);self.assertIsNone(w.drag_offset)
        w.save_preferences.assert_called_once();w.canvas.grab_release.assert_called_once()
        self.assertEqual(w.placement.current_offset(w.host),[300,150]);self.assertTrue(w.manual)
        w.canvas.configure.assert_called_with(cursor='')

    def test_menu_releases_grab_after_normal_dismissal(self):
        w=self.widget();w.context(event())
        w.menu.tk_popup.assert_called_once_with(410,220);w.menu.grab_release.assert_called_once()

    def test_menu_releases_grab_when_popup_raises(self):
        w=self.widget();w.menu.tk_popup.side_effect=RuntimeError('closed menu')
        with self.assertRaises(RuntimeError):w.context(event())
        w.menu.grab_release.assert_called_once()


if __name__=='__main__':unittest.main()
