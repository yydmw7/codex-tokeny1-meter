"""Logical-to-pixel overlay sizing without changing pointer events or item tags."""
import math
import tkinter as tk


def _finite_number(value):
    if isinstance(value,bool) or not isinstance(value,(int,float)):return None
    try:return float(value) if math.isfinite(value) else None
    except (OverflowError,ValueError):return None


def normalize_scale(value):
    """Validate the saved/user scale; screen fitting may subsequently go below .75."""
    value=_finite_number(value)
    return min(2.0,max(.75,value)) if value is not None else 1.0


def effective_scale(preferred,base_width,base_height,frame=None):
    """Fit the requested logical size into a valid monitor work area, if available."""
    scale=normalize_scale(preferred)
    work=frame.get('work') if isinstance(frame,dict) else None
    if not isinstance(work,(list,tuple)) or len(work)!=4:return scale
    values=[_finite_number(value) for value in work]
    if any(value is None for value in values):return scale
    left,top,right,bottom=values
    width,height=_finite_number(base_width),_finite_number(base_height)
    available_width,available_height=right-left,bottom-top
    if (width is None or height is None or width<=0 or height<=0
            or not math.isfinite(available_width) or not math.isfinite(available_height)
            or available_width<=0 or available_height<=0):return scale
    return min(scale,available_width/width,available_height/height)


class ScaledCanvas(tk.Canvas):
    """Scale drawing commands only; Tk still reports pointer positions in pixels."""
    def __init__(self,*args,ui_scale=1.0,**kwargs):
        self.ui_scale=ui_scale
        super().__init__(*args,**kwargs)

    def _scale(self):
        value=_finite_number(self.ui_scale)
        return value if value is not None and value>0 else 1.0

    def _coords(self,coords):
        scale=self._scale()
        return tuple(round(value*scale) for value in coords)

    def _width(self,options):
        if 'width' in options:
            value=_finite_number(options['width'])
            if value is not None and value!=0:
                options['width']=max(1,round(value*self._scale()))
        return options

    def create_rectangle(self,*coords,**options):
        return super().create_rectangle(*self._coords(coords),**self._width(options))

    def create_oval(self,*coords,**options):
        return super().create_oval(*self._coords(coords),**self._width(options))

    def create_arc(self,*coords,**options):
        return super().create_arc(*self._coords(coords),**self._width(options))

    def create_line(self,*coords,**options):
        return super().create_line(*self._coords(coords),**self._width(options))

    def create_text(self,*coords,**options):
        font=options.get('font')
        if isinstance(font,tuple) and len(font)>=2:
            size=_finite_number(font[1])
            if size is not None and size<0:
                options['font']=(font[0],-max(1,round(-size*self._scale())),*font[2:])
        return super().create_text(*self._coords(coords),**self._width(options))
