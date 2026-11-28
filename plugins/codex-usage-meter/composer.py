"""Place the usage strip in unoccupied space on the native composer's button row."""
from dataclasses import dataclass
import math


def free_composer_slot(controls):
    """Return the widest clear rectangle between a single permission/model pair."""
    anchors = {}
    occupied = []
    for control in controls or ():
        rect = control.get('bounds') if isinstance(control, dict) else None
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            continue
        if not all(isinstance(n, (float, int)) and math.isfinite(n) for n in rect):
            continue
        if rect[2] <= rect[0] or rect[3] <= rect[1]:
            continue
        role = control.get('role')
        if role in ('permission', 'model'):
            if role in anchors:
                return None
            anchors[role] = rect
        else:
            occupied.append(rect)
    if len(anchors) != 2:
        return None
    permission, model = anchors['permission'], anchors['model']
    left, right = math.ceil(permission[2]), math.floor(model[0])
    top, bottom = math.ceil(max(permission[1], model[1])), math.floor(min(permission[3], model[3]))
    if left >= right or bottom - top < 0.6 * max(permission[3]-permission[1], model[3]-model[1]):
        return None

    gaps = []
    cursor = left
    for x1, y1, x2, y2 in sorted(occupied):
        if y2 <= top or y1 >= bottom or x2 <= cursor or x1 >= right:
            continue
        if x1 > cursor:
            gaps.append((cursor, math.floor(x1)))
        cursor = max(cursor, math.ceil(x2))
    if cursor < right:
        gaps.append((cursor, right))
    if not gaps:
        return None
    start, end = max(gaps, key=lambda gap: gap[1]-gap[0])
    return (start, top, end, bottom)


@dataclass(frozen=True)
class ComposerStrip:
    x: int
    y: int
    logical_width: int
    scale: float
    row_top: int
    row_bottom: int
    bounds: tuple

    height = 24
    wide = 212
    narrow = 106

    @classmethod
    def fit(cls, frame, preferred_scale):
        slot = frame.get('composer_slot') if frame else None
        if not slot:
            return None
        left, top, right, bottom = slot
        x, y = frame['x'], frame['y']
        host = (x, y, x + frame['width'], y + frame['height'])
        work = frame.get('work') or host
        bounds = (max(x, work[0]), max(y, work[1]), min(host[2], work[2]), min(host[3], work[3]))
        left, right = max(left, bounds[0]), min(right, bounds[2])
        if top < bounds[1] or bottom > bounds[3] or bottom <= top:
            return None
        # The measured button height follows both Windows DPI and the app's zoom.
        unit = (bottom - top) / 28
        scale = min(preferred_scale * unit, (bottom - top - 2 * unit) / cls.height)
        available = right - left - 2 * math.ceil(4 * unit)
        for width in (cls.wide, cls.narrow):
            if round(width * scale) <= available:
                return cls(round((left+right-width*scale)/2), round((top+bottom-cls.height*scale)/2),
                           width, scale, top, bottom, bounds)
        return None

    @property
    def size(self):
        return round(self.logical_width * self.scale), round(self.height * self.scale)

    def panel_scale(self, preferred, width, height):
        left, top, right, bottom = self.bounds
        space = max(self.row_top-top, bottom-self.row_bottom)
        return min(preferred, (right-left)/width, max(1, space)/height)

    def panel_position(self, width, height):
        left, top, right, _ = self.bounds
        center = self.x + self.size[0]/2
        x = max(left, min(round(center-width/2), right-width))
        y = self.row_top-height if self.row_top-top >= height else self.row_bottom
        return x, y

    def contains_anchor(self, x, y):
        # Keep the detail panel open as the pointer travels from the strip into it.
        return self.x <= x < self.x+self.size[0] and self.row_top <= y < self.row_bottom
