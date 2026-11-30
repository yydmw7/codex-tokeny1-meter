"""Navigation and measured rows for the in-panel conversation cost history."""
from dataclasses import dataclass
from time import localtime, strftime


PAGE_SIZE = 3
REQUEST_PAGE = 2
QUESTION_PAGE = 160


def effort_name(value):
    return {'xhigh': 'Extra High', 'extra_high': 'Extra High'}.get(value, value.title()) or '未记录'


def speed_name(tier):
    return {'standard': '标准档', 'fast': '快速档', 'ultrafast': '超快速档'}.get(tier, tier)


def _speed(tier, multiplier):
    if not tier:
        return '速度未记录（按 ×1 估算）' if multiplier else '速度未记录'
    return f"{speed_name(tier)} ×{multiplier}" if multiplier else f"{speed_name(tier)}倍率待定"


def _settings(entry):
    levels = ' / '.join(effort_name(item) for item in entry['efforts']) or '未记录'
    return f"思考 {levels} · " + ' / '.join(_speed(*pair) for pair in entry['speeds'])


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
    request_turn: str | None = None
    request_anchor: str | None = None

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

    def request_end(self, requests):
        if self.request_anchor is not None:
            for index, request in enumerate(requests):
                if request['id'] == self.request_anchor:
                    return index + 1
        return len(requests)

    def close_requests(self):
        self.request_turn = self.request_anchor = None

    def navigate(self, action, entries, *, current=None):
        if action.startswith('requests-'):
            parent = current if current is not None else self.selected
            row = next((r for r in entries if r['id'] == parent), None)
            if not row:
                return
            if action == 'requests-open-' + parent:
                self.request_turn = parent
                self.request_anchor = None
            elif self.request_turn == parent:
                requests = row.get('requests', ())
                end = self.request_end(requests)
                if action == 'requests-back':
                    self.close_requests()
                elif action == 'requests-latest':
                    self.request_anchor = None
                elif action == 'requests-first' and requests:
                    self.request_anchor = requests[(len(requests)-1) % REQUEST_PAGE]['id']
                elif action == 'requests-older' and end > REQUEST_PAGE:
                    self.request_anchor = requests[end-REQUEST_PAGE-1]['id']
                elif action == 'requests-newer':
                    self.request_anchor = requests[end+REQUEST_PAGE-1]['id'] if end+REQUEST_PAGE < len(requests) else None
            return
        self.close_requests()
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


class _Lines:
    def __init__(self, width, measure, top=0):
        self.width = width
        self.measure = measure
        self.cells = []
        self.y = top

    def columns(self, parts):
        height = max(18, *(self.measure(text, w-8)+5 for w, text, _, _, _ in parts))
        x = 0
        for w, text, ink, key, aligned in parts:
            self.cells.append(RoundCell(x, self.y, w, height, text, ink, 'cost-round-'+key if key else '', aligned))
            x += w
        self.y += height

    def line(self, left, right=None, *, action='', other='', tone='fg', right_tone='muted'):
        split = self.width * 55 // 100 if right is not None else self.width
        parts = [(split, left, tone, action, False)]
        if right is not None:
            parts.append((self.width-split, right, right_tone, other, True))
        self.columns(parts)

    def finish(self):
        return tuple(self.cells), self.y + 4


def round_layout(entries, count, browser, width, measure):
    rows = _Lines(width, measure)
    line = rows.line

    count_text = f'共 {count} 轮' + (' · 含未归属用量' if count < len(entries) else '')
    if not browser.opened:
        line('按轮次查看  ›', count_text, action='open', other='open', tone='accent')
        return rows.finish()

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
            rows.y += 3
            action = 'pick-' + row['id']
            question = row['question'] or '未记录用户问题'
            line(_round_label(row), row['amount']+'  ›', action=action, other=action, tone='muted', right_tone='accent')
            line(question[:47]+'…' if len(question)>48 else question, action=action)
            line(_settings(row), action=action, tone='muted')
        if start or end < len(entries):
            line('‹ 较新轮次' if end < len(entries) else '', '较早轮次 ›' if start else '',
                 action='newer' if end < len(entries) else '', other='older' if start else '', tone='accent', right_tone='accent')
    return rows.finish()


def request_layout(entry, browser, width, measure, top=0):
    rows = _Lines(width, measure, top)
    coverage = entry['request_coverage']
    count = entry['request_count']
    caption = f'已记录 {count} 次' if count else ('次数未知' if coverage == 'aggregate' else '等待记录')
    if browser.request_turn != entry['id']:
        action = 'requests-open-' + entry['id']
        rows.line('按请求查看  ›', caption, action=action, other=action, tone='accent')
        return rows.finish()

    rows.line('‹  单轮明细', f"{_round_label(entry)} · {entry['amount']}", action='requests-back', tone='accent')
    rows.line('模型请求', caption, right_tone='fg')
    if coverage == 'partial':
        rows.line('逐笔记录不完整，以下仅列可识别的请求。', tone='muted')
    if not count:
        text = '缺少逐笔记录，无法从累计用量还原请求次数和明细。' if coverage == 'aggregate' else '等待本轮请求用量落盘。'
        rows.line(text, tone='muted')
        return rows.finish()
    requests = entry.get('requests')
    if requests is None:
        rows.line('正在读取请求明细…', tone='muted')
        return rows.finish()
    end = browser.request_end(requests)
    start = max(0, end-REQUEST_PAGE)
    widths = (width//4, width*3//8, width-width//4-width*3//8)
    def table(values, tone):
        rows.columns([(w, value, tone, '', i > 0) for i, (w, value) in enumerate(zip(widths, values))])
    for item in reversed(requests[start:end]):
        rows.y += 4
        label = f"第 {item['number']} 次"
        if item['at'] is not None:
            label += ' · ' + strftime('%H:%M:%S', localtime(item['at']))
        rows.line(label, item['amount'], tone='fg', right_tone='accent')
        rows.line(' · '.join((item['model'] or '模型未记录', '思考 '+effort_name(item['effort']),
                              _speed(item['tier'], item['multiplier']))), tone='muted')
        table(('计费项', 'Token 数', '人民币'), 'muted')
        for name, value in zip(('普通输入', '缓存命中', '输出'), item['categories']):
            tokens = value['tokens']
            table((name, f'{tokens:,}' if tokens is not None else '待用量', value['amount']), 'fg')
        if item['surcharge'] and item['surcharge'].startswith(('¥', '<¥')):
            rows.line('已含速度档加价', item['surcharge'], tone='muted')
    if start or end < len(requests):
        rows.y += 4
        controls = [('最新', 'latest', end < len(requests)), ('‹ 较新', 'newer', end < len(requests)),
                    ('较早 ›', 'older', start > 0), ('最早', 'first', start > 0)]
        rows.columns([((i+1)*width//4-i*width//4, title, 'accent' if enabled else 'muted',
                       'requests-'+key if enabled else '', i >= 2) for i, (title, key, enabled) in enumerate(controls)])
    return rows.finish()
