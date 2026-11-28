"""Scaling regressions; mocked Canvas methods never create a desktop window."""
from pathlib import Path
import sys
import tkinter as tk
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from sizing import ScaledCanvas,effective_scale,normalize_scale


class ScaleTests(unittest.TestCase):
    def test_preference_limits_and_numeric_values(self):
        for value,expected in ((.5,.75),(.75,.75),(1,1.0),(1.25,1.25),(2,2.0),(20,2.0),(-1,.75)):
            with self.subTest(value=value):self.assertEqual(normalize_scale(value),expected)

    def test_invalid_preferences_use_default(self):
        for value in (True,False,None,'1.5',[],{},float('nan'),float('inf'),-float('inf'),10**1000):
            with self.subTest(value=value):self.assertEqual(normalize_scale(value),1.0)

    def test_monitor_bounds_limit_both_axes_and_keep_small_screen_reachable(self):
        self.assertEqual(effective_scale(2,344,416,dict(work=[0,0,688,832])),2)
        self.assertEqual(effective_scale(2,344,416,dict(work=[0,0,516,1000])),1.5)
        self.assertEqual(effective_scale(2,344,416,dict(work=[0,0,1000,520])),1.25)
        self.assertEqual(effective_scale(1,344,416,dict(work=[0,0,172,208])),.5)

    def test_work_area_can_be_on_a_negative_coordinate_monitor(self):
        self.assertEqual(effective_scale(2,344,416,dict(work=[-516,-100,0,900])),1.5)

    def test_missing_or_invalid_bounds_do_not_apply_a_limit(self):
        for frame in (None,{},dict(width=10,height=10),dict(work=None),dict(work='0,0,10,10'),
                      dict(work=[0,0,10]),dict(work=[0,0,0,10]),dict(work=[10,0,0,10]),
                      dict(work=[0,True,10,10]),dict(work=[0,0,float('inf'),10])):
            with self.subTest(frame=frame):self.assertEqual(effective_scale(1.75,344,416,frame),1.75)

    def test_invalid_logical_dimensions_cannot_divide_by_zero(self):
        for dimensions in ((0,416),(344,0),(-1,10),(True,10),(None,10),(float('nan'),10)):
            with self.subTest(dimensions=dimensions):
                self.assertEqual(effective_scale(1.25,*dimensions,dict(work=[0,0,100,100])),1.25)


class CanvasTests(unittest.TestCase):
    def canvas(self,scale):
        canvas=ScaledCanvas.__new__(ScaledCanvas);canvas.ui_scale=scale
        return canvas

    def test_default_constructor_does_not_pass_scale_option_to_tk(self):
        with patch.object(tk.Canvas,'__init__',return_value=None) as init:
            canvas=ScaledCanvas(bg='#000000')
            self.assertEqual(canvas.ui_scale,1.0);init.assert_called_once_with(bg='#000000')

    def test_rectangle_scales_pixel_points_and_outline_and_preserves_tags(self):
        canvas=self.canvas(1.5);tags=('button-1','speed-motion')
        with patch.object(tk.Canvas,'create_rectangle',autospec=True,return_value=7) as create:
            self.assertEqual(canvas.create_rectangle(1,2,7,8,width=2,tags=tags,fill='#fff'),7)
            create.assert_called_once_with(canvas,2,3,10,12,width=3,tags=tags,fill='#fff')

    def test_line_scaling_keeps_visible_strokes_and_explicit_zero(self):
        canvas=self.canvas(.25)
        with patch.object(tk.Canvas,'create_line',autospec=True) as create:
            canvas.create_line(-8,4,20,12,width=1,tags='line')
            create.assert_called_once_with(canvas,-2,1,5,3,width=1,tags='line')
            create.reset_mock();canvas.create_line(4,8,12,16,width=0)
            create.assert_called_once_with(canvas,1,2,3,4,width=0)

    def test_text_scales_negative_pixel_font_and_wrap_width(self):
        canvas=self.canvas(1.5);font=('SimSun',-12,'bold')
        with patch.object(tk.Canvas,'create_text',autospec=True) as create:
            canvas.create_text(10,20,text='用量',font=font,width=140,anchor='nw',tags=('label',))
            create.assert_called_once_with(canvas,15,30,text='用量',font=('SimSun',-18,'bold'),
                                          width=210,anchor='nw',tags=('label',))
        self.assertEqual(font,('SimSun',-12,'bold'))

    def test_tiny_scale_keeps_font_legible_and_unwrapped_width_zero(self):
        canvas=self.canvas(.01)
        with patch.object(tk.Canvas,'create_text',autospec=True) as create:
            canvas.create_text(10,20,font=('SimSun',-12),width=0)
            create.assert_called_once_with(canvas,0,0,font=('SimSun',-1),width=0)

    def test_point_fonts_and_named_fonts_keep_their_semantics(self):
        canvas=self.canvas(2)
        for font in (('Arial',12,'italic'),'TkDefaultFont'):
            with self.subTest(font=font),patch.object(tk.Canvas,'create_text',autospec=True) as create:
                canvas.create_text(10,20,font=font)
                create.assert_called_once_with(canvas,20,40,font=font)

    def test_animation_commands_use_current_scale_without_recreating_canvas(self):
        canvas=self.canvas(1)
        with patch.object(tk.Canvas,'create_rectangle',autospec=True) as create:
            canvas.create_rectangle(17,88,20,91,tags=('speed-motion',),outline='')
            canvas.ui_scale=2
            canvas.create_rectangle(17,88,20,91,tags=('speed-motion',),outline='')
            self.assertEqual(create.call_args_list[0].args,(canvas,17,88,20,91))
            self.assertEqual(create.call_args_list[1].args,(canvas,34,176,40,182))
            self.assertEqual(create.call_args_list[1].kwargs,dict(tags=('speed-motion',),outline=''))


if __name__=='__main__':unittest.main()
