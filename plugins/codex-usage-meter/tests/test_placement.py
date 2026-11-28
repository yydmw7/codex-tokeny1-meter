"""Geometry regressions without creating windows or manipulating the desktop."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from placement import OverlayPlacement
from routing import dock_position


def frame(hwnd=1,**changes):
    result=dict(hwnd=hwnd,x=0,y=0,width=1920,height=1080,work=[0,0,1920,1040])
    result.update(changes)
    return result


class PlacementTests(unittest.TestCase):
    def test_default_matches_existing_dock_when_it_fits(self):
        p=OverlayPlacement();f=frame()
        self.assertEqual(p.position(f,344,338),dock_position(f,344,338))
        self.assertFalse(p.is_manual(f));self.assertIsNone(p.current_offset(f))

    def test_drag_survives_repeated_polling_and_host_moves(self):
        p=OverlayPlacement();f=frame(x=100,y=80,width=1200,height=850)
        self.assertEqual(p.move(f,240,200,344,338),(240,200))
        for _ in range(5):self.assertEqual(p.position(f,344,338),(240,200))
        f.update(x=160,y=120)
        self.assertEqual(p.position(f,344,338),(300,240))
        self.assertEqual(p.current_offset(f),[140,120]);self.assertTrue(p.is_manual(f))

    def test_native_hosts_keep_independent_positions(self):
        p=OverlayPlacement();a=frame(1);b=frame(2)
        p.move(a,100,200,344,338)
        self.assertFalse(p.is_manual(b))
        p.move(b,700,300,344,338)
        self.assertEqual(p.position(a,344,338),(100,200))
        self.assertEqual(p.position(b,344,338),(700,300))

    def test_restart_offset_is_relative_and_reset_overrides_default(self):
        p=OverlayPlacement([180,140]);a=frame(1,x=300,y=100,width=1200,height=850)
        b=frame(2)
        self.assertEqual(p.position(a,344,338),(480,240))
        p.reset(a)
        self.assertFalse(p.is_manual(a));self.assertTrue(p.is_manual(b))
        self.assertEqual(p.position(a,344,338),dock_position(a,344,338))

    def test_negative_monitor_coordinates_remain_valid(self):
        p=OverlayPlacement();f=frame(x=-1920,work=[-1920,0,0,1040])
        self.assertEqual(p.move(f,-1800,150,344,338),(-1800,150))
        self.assertEqual(p.position(f,344,338),(-1800,150))
        self.assertEqual(p.move(f,-5000,2000,344,338),(-1920,702))

    def test_temporary_resize_clamps_without_destroying_saved_offset(self):
        p=OverlayPlacement();f=frame()
        p.move(f,1400,650,344,338)
        smaller=frame(width=1000,height=700)
        self.assertEqual(p.position(smaller,344,338),(656,362))
        self.assertEqual(p.current_offset(smaller),[1400,650])
        self.assertEqual(p.position(f,344,338),(1400,650))

    def test_larger_mode_stays_inside_work_area_and_can_shrink_back(self):
        p=OverlayPlacement();f=frame()
        p.move(f,1600,880,244,132)
        self.assertEqual(p.position(f,344,416),(1576,624))
        self.assertEqual(p.position(f,244,132),(1600,880))

    def test_small_or_offscreen_host_falls_back_to_monitor(self):
        p=OverlayPlacement([500,500])
        tiny=frame(x=1800,y=950,width=100,height=50)
        self.assertEqual(p.position(tiny,344,338),(1576,702))
        outside=frame(x=2200,y=1500,width=500,height=500)
        self.assertEqual(p.position(outside,344,338),(1576,702))

    def test_invalid_preferences_and_geometry_do_not_crash(self):
        for invalid in ([True,2],[float('nan'),5],[float('inf'),0],'30,40',[3],{}):
            self.assertFalse(OverlayPlacement(invalid).is_manual(frame()))
        p=OverlayPlacement()
        bad=frame(hwnd=[],x='bad',y=float('nan'),work=[0,0,0,0])
        x,y=p.move(bad,float('nan'),None,344,338)
        self.assertEqual((x,y),(0,0))
        self.assertEqual(p.position(None,344,338),(0,0))

    def test_preference_readback_cannot_mutate_internal_position(self):
        p=OverlayPlacement([20,30]);f=frame()
        value=p.current_offset(f);value[0]=9999
        self.assertEqual(p.current_offset(f),[20,30])

    def test_monitor_too_small_keeps_top_left_controls_reachable(self):
        p=OverlayPlacement([500,500]);f=frame(width=100,height=80,work=[0,0,100,80])
        self.assertEqual(p.position(f,344,338),(0,0))


if __name__=='__main__':unittest.main()
