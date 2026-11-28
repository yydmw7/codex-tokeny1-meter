"""Exercise only an isolated widget. Preview pixels come from its own Win32 canvas."""
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont, ImageGrab

workspace = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(workspace / 'plugins/codex-usage-meter'))
from widget import Widget
from skins import read_preferences
from transparent import DEFAULT_BG, KEY


def click(w, tag):
    item = w.canvas.find_withtag(tag)[0]
    l,t,r,b = w.canvas.coords(item)
    x,y = round((l+r)/2), round((t+b)/2)
    w.canvas.event_generate('<Motion>', x=x,y=y)
    assert tag in w.canvas.gettags('current'), (tag,w.canvas.gettags('current'))
    w.canvas.event_generate('<ButtonPress-1>', x=x,y=y)
    w.canvas.event_generate('<ButtonRelease-1>', x=x,y=y)
    w.root.update_idletasks()


def layout(w):
    w.draw()
    w.root.update_idletasks()
    assert (w.root.winfo_width(),w.root.winfo_height()) == (w.width,w.height)
    rects = []
    for item in w.canvas.find_all():
        if w.canvas.type(item) != 'text':continue
        bbox = w.canvas.bbox(item)
        label = w.canvas.itemcget(item, 'text')
        assert bbox[0]>=0 and bbox[1]>=0 and bbox[2]<=w.width and bbox[3]<=w.height, (label,bbox,w.width,w.height)
        for other,box in rects:
            ix = min(box[2],bbox[2])-max(box[0],bbox[0])
            iy = min(box[3],bbox[3])-max(box[1],bbox[1])
            assert ix<=1 or iy<=1,(label,other,bbox,box)
        rects.append((label,bbox))
    return [s for s,b in rects]


def screenshot(w):
    w.root.update()
    image = ImageGrab.grab(window=w.canvas.winfo_id()).convert('RGB')
    assert image.size == (w.width,w.height) and image.getbbox(), (image.size,w.width,w.height,image.getextrema())
    if w.transparent_body:
        # Composite the widget's chroma key over the same controlled sample it uses for ink.
        key = tuple(bytes.fromhex(KEY[1:]))
        bg = tuple(bytes.fromhex(DEFAULT_BG[1:]))
        image.putdata([bg if px == key else px for px in image.get_flattened_data()])
    return image


def sheet(images):
    base = Image.new('RGB',(988,500),'#e3e2dc')
    draw = ImageDraw.Draw(base)
    font = ImageFont.truetype(str(Path(os.environ['WINDIR']) / 'Fonts/msyh.ttc'),18)
    for title,mode,x,y in [('完整 · 奶油','full',24,18),('极简 · 透明','minimal',507,18),
                            ('折叠 · 森林','compact',507,242)]:
        draw.text((x,y),title,font=font,fill='#393a36')
        base.paste(images[mode],(x,y+33))
    output = workspace / 'dist' / 'ui-preview.png'
    output.parent.mkdir(exist_ok=True)
    base.save(output)


def main():
    with tempfile.TemporaryDirectory() as folder:
        p=Path(folder)
        with patch('widget.threading.Thread'),patch('widget.IPCMonitor'),patch.object(Widget,'lock_instance',return_value=True):
            w=Widget(home=p/'home',data=p/'data')
        try:
            for timer in w.root.tk.call('after','info'):w.root.after_cancel(timer)
            w.host=dict(hwnd=101,x=-4000,y=100,width=1800,height=1100,work=[-4000,100,-2200,1200])
            w.position(w.host);w.show_overlay();w.root.update()
            w.app_active=True;w.loading=False
            w.tail=SimpleNamespace(active=False,observed_output=4220,read_warning=None,
                                   totals={'input_tokens':1256000,'cached_input_tokens':1000000})
            w.rate=42.2;w.performance={'kind':'completed_turn'};w.total=1298000
            w.recent={'tokens_per_second':36.8}
            quota=[dict(window_minutes=300,remaining_percent=68),dict(window_minutes=10080,remaining_percent=81)]
            images={};cases=0
            for skin in ('transparent','cream','forest'):
                w.set_skin(skin)
                for mode in ('full','compact','minimal'):
                    w.minimal=mode=='minimal';w.compact=mode=='compact'
                    for scale in (.75,1,1.58,2):
                        w.set_scale(scale)
                        for w.hover in (False,True):
                            for state in ('ready','empty','error','wait','timeout','partial','warning'):
                                w.error='日志读取失败 · PermissionError' if state=='error' else None
                                w.tail.read_warning='日志格式异常 · 数据可能不完整' if state=='warning' else None
                                w.loading=state in ('error','timeout')
                                w.loading_since=0 if state=='timeout' else None
                                w.tail.active=state in ('wait','partial')
                                w.rate=None if state=='wait' else 12345 if state=='partial' else 42.2
                                w.performance['kind']='recorded_lower_bound' if state=='partial' else 'completed_turn'
                                w.windows=[] if state=='empty' else quota
                                labels=layout(w)
                                assert '近 2 轮均速' in labels
                                assert ('36.8 tok/s' in labels)==(not w.loading)
                                if state=='error':assert any('重读' in s for s in labels)
                                if state=='timeout':assert any('超时' in s for s in labels)
                                if state=='wait':assert w.speed_readout()=='--'
                                if state=='ready':assert w.motion_job is None
                                cases+=1
                    w.hover=False;w.rate=42.2;w.tail.active=False;w.loading=False
                    w.tail.read_warning=w.error=None;w.performance['kind']='completed_turn'
                    w.windows=quota;w.set_scale(1.5);layout(w)
                    if (skin,mode) in [('transparent','minimal'),('cream','full'),('forest','compact')]:
                        images[mode]=screenshot(w)
            sheet(images)
            # Dispatch from real Tk hit targets, including scaled buttons on transparent paint.
            w.set_skin('transparent');w.minimal=True;w.compact=False;w.hover=True;layout(w)
            commands=len(w.canvas._tclCommands or [])
            for i in range(100):
                w.rate=30+i/10
                w.draw()
            added=len(w.canvas._tclCommands or [])-commands
            assert added==0
            click(w,'button-mode');assert not w.minimal
            click(w,'button-theme');assert w.skin=='cream'
            click(w,'button-pin');assert not w.pin
            click(w,'button-fold');assert w.compact
            click(w,'button-mode');assert w.minimal
            w.hover=False;w.tail.active=True;layout(w)
            ids=w.canvas.find_withtag('speed-motion');assert ids and w.motion_job
            for _ in range(20):w.update_motion()
            assert ids==w.canvas.find_withtag('speed-motion')
            w.app_active=False;layout(w);assert w.motion_job is None
            w.tail.active=False;w.app_active=True;layout(w);assert w.motion_job is None
            # Both corners must still accept real bound resize events with P locked.
            w.hover=True;w.toggle_pin();layout(w);assert w.pin
            for tag,delta in [('resize-se',20),('resize-nw',-15)]:
                l,t,r,b=w.canvas.coords(w.canvas.find_withtag(tag)[0])
                x,y=round((l+r)/2),round((t+b)/2);gx,gy=w.root.winfo_x()+x,w.root.winfo_y()+y
                w.canvas.event_generate('<Motion>',x=x,y=y)
                w.canvas.event_generate('<ButtonPress-1>',x=x,y=y,rootx=gx,rooty=gy)
                assert w.resize_state
                before=w.scale
                w.canvas.event_generate('<B1-Motion>',x=x+delta,y=y+delta,rootx=gx+delta,rooty=gy+delta)
                w.canvas.event_generate('<ButtonRelease-1>',x=x+delta,y=y+delta,rootx=gx+delta,rooty=gy+delta)
                w.root.update_idletasks()
                assert w.resize_state is None and w.scale>before and read_preferences(w.preferences_path)['scale']==w.scale
            user32=ctypes.WinDLL('user32',use_last_error=True)
            user32.GetWindowLongPtrW.argtypes=[wintypes.HWND,ctypes.c_int]
            user32.GetWindowLongPtrW.restype=ctypes.c_ssize_t
            exstyle=user32.GetWindowLongPtrW(w.native_handle,-20)
            assert exstyle&0x80 and exstyle&0x08000000 and not exstyle&0x40000
            print(json.dumps(dict(layout_cases=cases,extra_callbacks_100_repaints=added,
                    reused_animation_items=len(ids),idle_timer=w.motion_job is not None,
                    buttons_and_resize=True,window_style=hex(exstyle))))
        finally:
            w.meter.db.close();w.close()

if __name__=='__main__':main()
