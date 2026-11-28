"""Floating-window placement, independent of Tk and conversation routing."""
import math

from hud_model import anchored_morph_position
from routing import dock_position


def _integer(value, fallback):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            if math.isfinite(value):return round(value)
        except (OverflowError, ValueError):pass
    return fallback


def _offset(value):
    if not isinstance(value, (list, tuple)) or len(value)!=2:return None
    pair=tuple(_integer(v, None) for v in value)
    return pair if all(v is not None for v in pair) else None


def _frame(frame, width, height):
    frame=frame if isinstance(frame, dict) else {}
    left=_integer(frame.get('x'), 0);top=_integer(frame.get('y'), 0)
    width=max(1, _integer(width, 344));height=max(1, _integer(height, 338))
    host_width=max(1, _integer(frame.get('width'), width))
    host_height=max(1, _integer(frame.get('height'), height))
    work=frame.get('work')
    if isinstance(work, (list, tuple)) and len(work)==4:
        work=tuple(_integer(v, None) for v in work)
        if any(v is None for v in work) or work[2]<=work[0] or work[3]<=work[1]:work=None
    else:work=None
    if work is None:work=(left, top, left+host_width, top+host_height)
    return dict(x=left, y=top, width=host_width, height=host_height, work=work),width,height


def _axis_bounds(host_start, host_end, work_start, work_end, size):
    start=max(host_start, work_start);end=min(host_end, work_end)
    # When the host is too small or mostly offscreen, keep controls reachable
    # in the monitor work area instead of forcing the overlay outside it.
    if end-start<size:start,end=work_start,work_end
    return start,end


def _bounds(frame, width, height):
    left,top,right,bottom=frame['work']
    left,right=_axis_bounds(frame['x'],frame['x']+frame['width'],left,right,width)
    top,bottom=_axis_bounds(frame['y'],frame['y']+frame['height'],top,bottom,height)
    return left,top,right,bottom


def _clamp(frame, x, y, width, height):
    left,top,right,bottom=_bounds(frame,width,height)
    return min(max(x,left),max(left,right-width)),min(max(y,top),max(top,bottom-height))


class OverlayPlacement:
    """Store per-native-window offsets; do not lose them during temporary clamping.

    ``offset`` is the last persisted preference, used for previously unseen host
    windows. An explicit reset records ``None`` for that host, overriding the
    preference. Positions are relative to the host, so moving it carries the
    overlay with it. Neither display sampling nor resizing changes saved offsets.
    """
    def __init__(self, offset=None, reference_size=None):
        self.default_offset=_offset(offset)
        self.offsets={}
        size = _offset(reference_size)
        self.default_size = size if size and min(size) > 0 else None
        self.reference_sizes = {}

    @staticmethod
    def _key(frame):
        value=frame.get('hwnd') if isinstance(frame,dict) else None
        # Invalid/missing handles use one fallback slot, never an unhashable key.
        return value if isinstance(value,(int,str)) and not isinstance(value,bool) else None

    def current_offset(self, frame):
        value=self.offsets.get(self._key(frame),self.default_offset)
        return list(value) if value is not None else None

    def is_manual(self, frame):
        return self.current_offset(frame) is not None

    def reference_size(self, frame):
        return self.reference_sizes.get(self._key(frame), self.default_size)

    def anchored_position(self, frame, width, height, fallback_size):
        """Derive every displayed rectangle from the last drop, including during polling."""
        ratio = frame.get('device_pixel_ratio', 1)
        reference = self.reference_size(frame)
        if self.is_manual(frame) and reference:
            base = tuple(max(1, round(value / ratio)) for value in reference)
        else:
            base = fallback_size
            if self.is_manual(frame):
                # An older preference contained only an offset. Measure its original view once.
                self.reference_sizes[self._key(frame)] = tuple(round(value * ratio) for value in base)
        x, y = self.position(frame, *base)
        normalized, width, height = _frame(frame, width, height)
        bounds = _bounds(normalized, width, height)
        return anchored_morph_position(x, y, *base, width, height, bounds)

    def position(self, frame, width, height):
        offset=self.current_offset(frame)
        normalized,width,height=_frame(frame,width,height)
        if offset is None:x,y=dock_position(normalized,width,height)
        else:
            ratio = frame.get('device_pixel_ratio', 1) if isinstance(frame, dict) else 1
            x = normalized['x'] + round(offset[0] / ratio)
            y = normalized['y'] + round(offset[1] / ratio)
        return _clamp(normalized,x,y,width,height)

    def move(self, frame, x, y, width, height):
        normalized,width,height=_frame(frame,width,height)
        x=_integer(x,normalized['x']);y=_integer(y,normalized['y'])
        x,y=_clamp(normalized,x,y,width,height)
        # Persist native-pixel offsets so Tk, Qt and pre-HUD settings agree.
        ratio = frame.get('device_pixel_ratio', 1) if isinstance(frame, dict) else 1
        self.offsets[self._key(frame)]=(round((x-normalized['x'])*ratio),round((y-normalized['y'])*ratio))
        self.reference_sizes[self._key(frame)] = (round(width*ratio), round(height*ratio))
        return x,y

    def reset(self, frame):
        self.offsets[self._key(frame)]=None
        self.reference_sizes[self._key(frame)]=None
