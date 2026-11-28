"""Navigation and measured rows for the in-panel conversation cost history."""
from dataclasses import dataclass


PAGE_SIZE = 3
QUESTION_PAGE = 160


def effort_name(value):
    return {'xhigh': 'Extra High', 'extra_high': 'Extra High'}.get(value, value.title()) or '未记录'


def speed_name(tier):
    return {'standard': '标准档', 'fast': '快速档', 'ultrafast': '超快速档'}.get(tier, tier)


def _settings(entry):
    levels = ' / '.join(effort_name(item) for item in entry['efforts']) or '未记录'
    speeds = []
    for tier, multiplier in entry['speeds']:
        if not tier:
            speeds.append('速度未记录（按 ×1 估算）' if multiplier else '速度未记录')
        else:
            speeds.append(f"{speed_name(tier)} ×{multiplier}" if multiplier else f"{speed_name(tier)}倍率待定")
    return f"思考 {levels} · " + ' / '.join(speeds)


def _round_label(row):
    if row['number'] is None:
        return '未归属用量'
    return f"第 {row['number']} 轮" + (' · 进行中' if row.get('active') else '')


@dataclass
class RoundBrowser:
    opened: bool = False
    anchor: str | None = None
    selected: str | None = None
    question_page: int = 0

    def page_end(self, entries):
        if self.anchor is not None:
            for index, entry in enumerate(entries):
                if entry['id'] == self.anchor:
                    return index + 1
        return len(entries)

    def selection(self, entries):
        if self.selected is not None:
            return next((row for row in entries if row['id'] == self.selected), None)
        return None

    def navigate(self, action, entries):
        if action == 'open':
            self.opened = True
        elif action == 'summary':
            self.opened = False
            self.anchor = self.selected = None
            self.question_page = 0
        elif not self.opened:
            return
        elif action == 'list':
            self.selected = None
            self.question_page = 0
        elif action in ('older', 'newer') and entries:
            end = self.page_end(entries)
            if action == 'older' and end > PAGE_SIZE:
                self.anchor = entries[end-PAGE_SIZE-1]['id']
            if action == 'newer':
                self.anchor = entries[end+PAGE_SIZE-1]['id'] if end+PAGE_SIZE < len(entries) else None
        elif action.startswith('pick-'):
            ident = action.removeprefix('pick-')
            end = self.page_end(entries)
            if any(row['id'] == ident for row in entries[max(0,end-PAGE_SIZE):end]):
                self.anchor = entries[end-1]['id']
                self.selected = ident
                self.question_page = 0
        elif action in ('text-prev', 'text-next'):
            row = self.selection(entries)
            if row:
                last = max(0, (len(row['question']) - 1) // QUESTION_PAGE)
                step = 1 if action == 'text-next' else -1
                self.question_page = max(0, min(last, self.question_page + step))


@dataclass(frozen=True)
class RoundCell:
    x: int
    y: int
    width: int
    height: int
    text: str
    tone: str
    action: str
    right: bool = False


def round_layout(entries, count, browser, width, measure):
    cells = []
    y = 0

    def line(left, right=None, *, action='', other='', tone='fg', right_tone='muted'):
        nonlocal y
        split = width * 55 // 100 if right is not None else width
        parts = [(0, split, left, tone, action, False)]
        if right is not None:
            parts.append((split, width-split, right, right_tone, other, True))
        height = max(18, *(measure(text, space-8)+5 for _, space, text, _, _, _ in parts))
        for x, w, text, ink, key, aligned in parts:
            cells.append(RoundCell(x, y, w, height, text, ink, 'cost-round-'+key if key else '', aligned))
        y += height

    count_text = f'共 {count} 轮' + (' · 含未归属用量' if count < len(entries) else '')
    if not browser.opened:
        line('按轮次查看  ›', count_text, action='open', other='open', tone='accent')
        return tuple(cells), y+4

    selected = browser.selection(entries)
    if selected:
        line('‹  轮次列表', f"{_round_label(selected)} · {selected['amount']}", action='list', tone='accent', right_tone='fg')
        question = selected['question'] or '未记录用户问题'
        last = (len(question)-1) // QUESTION_PAGE
        page = min(browser.question_page, last)
        line(question[page*QUESTION_PAGE:(page+1)*QUESTION_PAGE])
        if last:
            line(f'‹ 上一段  {page+1}/{last+1}' if page else f'问题  1/{last+1}',
                 '下一段 ›' if page < last else '', action='text-prev' if page else '',
                 other='text-next' if page < last else '', tone='accent' if page else 'muted', right_tone='accent')
        line(_settings(selected), tone='muted')
    else:
        end = browser.page_end(entries)
        start = max(0, end-PAGE_SIZE)
        line('‹  费用汇总', count_text, action='summary', tone='accent')
        if not entries:
            line('等待本地轮次记录', tone='muted')
        for row in reversed(entries[start:end]):
            y += 3
            action = 'pick-' + row['id']
            question = row['question'] or '未记录用户问题'
            line(_round_label(row), row['amount']+'  ›', action=action, other=action, tone='muted', right_tone='accent')
            line(question[:47]+'…' if len(question)>48 else question, action=action)
            line(_settings(row), action=action, tone='muted')
        if start or end < len(entries):
            line('‹ 较新轮次' if end < len(entries) else '', '较早轮次 ›' if start else '',
                 action='newer' if end < len(entries) else '', other='older' if start else '', tone='accent', right_tone='accent')
    return tuple(cells), y+4
