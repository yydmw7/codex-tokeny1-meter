"""Color-key transparency and sparse background sampling; no images or sockets."""
import ctypes
from ctypes import wintypes
import os
from statistics import median

KEY='#010203'
DEFAULT_BG='#211f1f'

def rgb(value):
    return tuple(int(value[i:i+2],16) for i in (1,3,5))

def hex_color(value):
    return '#'+''.join(f'{max(0,min(255,round(v))):02x}' for v in value)

def mix(foreground,background,amount):
    return hex_color([a*amount+b*(1-amount) for a,b in zip(rgb(foreground),rgb(background))])

def luminance(value):
    parts=[v/255 for v in rgb(value)]
    linear=[v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4 for v in parts]
    return sum(a*b for a,b in zip(linear,(.2126,.7152,.0722)))

def contrast(a,b):
    x,y=sorted((luminance(a),luminance(b)))
    return (y+.05)/(x+.05)

def palette(background):
    inverted=hex_color([255-v for v in rgb(background)])
    # Exact inversion approaches the original color around middle gray.
    # Preserve readable text there instead of showing gray on gray.
    primary=inverted
    if contrast(primary,background)<4.5:
        primary=max(('#000000','#ffffff'),key=lambda c:contrast(c,background))
    if primary==KEY:primary='#f7f7f7'
    return dict(bg=background,fg=primary,accent=primary,muted=mix(primary,background,.82),
                faint=mix(primary,background,.70),dim=mix(primary,background,.22))

def background_color(samples):
    colors=[c for c in samples if c is not None and c!=KEY]
    if len(colors)<3:return None
    return hex_color([median([rgb(c)[i] for c in colors]) for i in range(3)])

def sample_points(x,y,width,top,bottom):
    # These margins must remain unpainted in every draw state, including hover.
    ys=[top+int((bottom-top)*p) for p in (.2,.5,.8)]
    return [(x+offset,y+yy) for yy in ys for offset in (3,width-4)]

def content_height(compact,windows):
    if compact:return 114
    return 235 + (21 if len(windows) >= 2 else 0)

class DesktopColors:
    def __init__(self):
        self.available=os.name=='nt'
        if not self.available:return
        self.u=ctypes.WinDLL('user32',use_last_error=True)
        self.g=ctypes.WinDLL('gdi32',use_last_error=True)
        self.u.GetDC.argtypes=[wintypes.HWND];self.u.GetDC.restype=wintypes.HDC
        self.u.ReleaseDC.argtypes=[wintypes.HWND,wintypes.HDC]
        self.u.GetCursorPos.argtypes=[ctypes.POINTER(wintypes.POINT)]
        self.u.GetForegroundWindow.restype=wintypes.HWND
        self.u.GetAncestor.argtypes=[wintypes.HWND,wintypes.UINT];self.u.GetAncestor.restype=wintypes.HWND
        self.u.WindowFromPoint.argtypes=[wintypes.POINT];self.u.WindowFromPoint.restype=wintypes.HWND
        self.g.GetPixel.argtypes=[wintypes.HDC,ctypes.c_int,ctypes.c_int];self.g.GetPixel.restype=wintypes.DWORD

    def cursor(self):
        if not self.available:return None
        point=wintypes.POINT()
        return (point.x,point.y) if self.u.GetCursorPos(ctypes.byref(point)) else None

    def foreground(self):
        return int(self.u.GetForegroundWindow() or 0) if self.available else None

    def sample(self,points,allowed):
        if not self.available or self.foreground() not in allowed:return []
        dc=self.u.GetDC(None)
        if not dc:return []
        result=[]
        try:
            for x,y in points:
                hit=self.u.WindowFromPoint(wintypes.POINT(x,y))
                root=int(self.u.GetAncestor(hit,2) or 0)
                if root not in allowed:continue
                value=self.g.GetPixel(dc,x,y)
                if value!=0xffffffff:
                    result.append(hex_color((value&255,(value>>8)&255,(value>>16)&255)))
        finally:self.u.ReleaseDC(None,dc)
        return result
