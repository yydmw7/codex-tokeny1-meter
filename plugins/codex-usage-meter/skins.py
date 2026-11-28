"""Local appearance preferences and decorative speed motion, independent of telemetry."""
import json
import math
from pathlib import Path
from transparent import mix
from sizing import normalize_scale

SKINS={'transparent':'透明反色','cream':'奶油浅色','forest':'森林像素'}

def fixed_palette(skin):
    bg,fg=('#f7f2e8','#514742') if skin=='cream' else ('#20392f','#d4e5af')
    return dict(bg=bg,fg=fg,muted=mix(fg,bg,.81),faint=mix(fg,bg,.68),dim=mix(fg,bg,.18),
                accent='#885743' if skin=='cream' else '#a8cf9b')

def read_preferences(path):
    result=dict(skin='transparent',minimal=False,compact=False,pin=True,position=None,scale=1.0)
    try:
        value=json.loads(Path(path).read_text(encoding='utf-8'))
        if not isinstance(value,dict):return result
        if value.get('skin') in SKINS:result['skin']=value['skin']
        result['scale']=normalize_scale(value.get('scale',1.0))
        for key in ('minimal','compact','pin'):
            if type(value.get(key)) is bool:result[key]=value[key]
        pos=value.get('position')
        if isinstance(pos,list) and len(pos)==2 and all(type(n) is int and abs(n)<=100000 for n in pos):
            result['position']=pos
    except (OSError,ValueError,TypeError):pass
    return result

def write_preferences(path,skin,minimal,compact,pin=True,position=None,scale=1.0):
    if skin not in SKINS:raise ValueError('Unknown skin')
    path=Path(path);tmp=path.with_suffix('.tmp')
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp.write_text(json.dumps(dict(skin=skin,minimal=bool(minimal),compact=bool(compact),
                                   pin=bool(pin),position=position,scale=normalize_scale(scale))),encoding='utf-8')
    tmp.replace(path)

def motion_cells(rate,active,loading,seconds,count=32):
    """Decorative intensity, never inferred token counts. Completed turns are still."""
    if loading:
        head=int(seconds*8)%count
        return [max(0,1-((head-i)%count)/5) for i in range(count)]
    if not active:return [.16]*count
    if rate is None or not math.isfinite(rate) or rate<0:
        # A slow scanning highlight indicates waiting; no invented speed.
        head=int(seconds*4)%count
    else:head=int(seconds*min(28,3+math.sqrt(rate)*1.5))%count
    return [max(.08,1-((head-i)%count)/8) for i in range(count)]
