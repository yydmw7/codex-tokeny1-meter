"""Pure-Python HUD view model, telemetry grouping, and anchor geometry.

No Qt or Tkinter imports here so display logic stays fast, deterministic,
and fully testable in headless CI environments.
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from routing import needs_chat_selection
from round_history import effort_name, request_layout, round_layout, speed_name


VIEW_MODES = {
    'auto': '输入栏统计条',
    'floating': '独立悬浮胶囊',
    'compact': '常驻精简速率卡',
    'expanded': '常驻完整面板',
}

DETAIL_WIDTH = 348


def compact_tokens(value):
    """Format a token count compactly while keeping None distinct from 0."""
    if value is None:
        return '—'
    try:
        n = float(value)
    except (TypeError, ValueError):
        return '—'
    if not math.isfinite(n) or n < 0:
        return '—'
    if n >= 1e9:
        return f'{n / 1e9:.2f}B'
    if n >= 1e6:
        return f'{n / 1e6:.2f}M'
    if n >= 1000:
        return f'{n / 1e3:.1f}K'
    return str(int(round(n)))


def format_duration_ms(ms, provisional=False):
    """Format turn duration in ms cleanly; never fabricate missing durations."""
    if ms is None or isinstance(ms, bool):
        return '—'
    try:
        value = float(ms)
    except (TypeError, ValueError):
        return '—'
    if not math.isfinite(value) or value <= 0:
        return '—'
    prefix = '~' if provisional else ''
    seconds = value / 1000.0
    if seconds < 60:
        return f'{prefix}{seconds:.1f}s'
    total_sec = int(round(seconds))
    if total_sec < 3600:
        mins, secs = divmod(total_sec, 60)
        return f'{prefix}{mins}m {secs:02d}s'
    hours, rem = divmod(total_sec, 3600)
    mins = rem // 60
    return f'{prefix}{hours}h {mins:02d}m'


def format_reset_countdown(ts, now=None):
    """Format quota reset countdown; return empty string if timestamp is absent."""
    if not ts or isinstance(ts, bool):
        return ''
    try:
        target = float(ts)
    except (TypeError, ValueError):
        return ''
    if not math.isfinite(target):
        return ''
    now = time.time() if now is None else now
    left = int(target - now)
    if left <= 0:
        return '待刷新'
    if left >= 86400:
        days = left // 86400
        hours = (left % 86400) // 3600
        return f'{days}天{hours}小时后重置'
    if left >= 3600:
        hours = left // 3600
        mins = (left % 3600) // 60
        return f'{hours}小时{mins:02d}分后重置'
    mins, secs = divmod(left, 60)
    return f'{mins:02d}:{secs:02d}后重置'


def clean_model_name(raw):
    if not isinstance(raw, str):
        return ''
    name = raw.strip()
    if not name or name in ('未知模型', 'unknown', 'None'):
        return ''
    match = re.fullmatch(r'gpt-([0-9]+(?:\.[0-9]+)?)-(astra|sol|terra|luna)', name, re.I)
    return f'GPT-{match[1]} {match[2].title()}' if match else name


def model_badge(tail, cost, loading):
    if not tail or loading:
        return ''
    current = (cost or {}).get('current')
    if not current or cost.get('turn_id') != getattr(tail, 'turn', None):
        return clean_model_name(getattr(tail, 'model', ''))
    name = clean_model_name(current['model'])
    if not name:
        return ''
    parts = [name]
    if current['effort']:
        parts.append(effort_name(current['effort']))
    if current['tier'] and current['tier'] != 'standard':
        parts.append(speed_name(current['tier']))
    return ' · '.join(parts)


def truncate_text(text, limit=18):
    if not text:
        return ''
    text = ' '.join(str(text).split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + '…'


def resolve_chat_title(thread, sessions, follow=True, limit=22):
    if thread and sessions:
        for row in sessions:
            if row.get('id') == thread and row.get('name'):
                name = ' '.join(str(row['name']).split())
                return truncate_text(name, limit) if limit is not None else name
    if thread:
        return f'对话 {str(thread)[:8]}'
    return '自动跟随对话' if follow else '未选择对话'


def quota_alert_level(remaining_percent):
    if remaining_percent is None or isinstance(remaining_percent, bool):
        return 'unknown'
    try:
        val = float(remaining_percent)
    except (TypeError, ValueError):
        return 'unknown'
    if not math.isfinite(val):
        return 'unknown'
    if val < 15:
        return 'critical'
    if val < 30:
        return 'warn'
    return 'ok'


def recent_turn_history(tail, limit=8):
    """Extract verified completed-turn throughput history without fabricating gaps."""
    turns = getattr(tail, 'turns', None)
    completed_fn = getattr(tail, 'completed_performance', None)
    if not isinstance(turns, dict) or not callable(completed_fn):
        return [], 0
    completed = [
        (ident, row)
        for ident, row in turns.items()
        if isinstance(row, dict) and row.get('complete')
    ]
    completed.sort(
        key=lambda item: (
            item[1].get('end') if item[1].get('end') is not None else item[1].get('start') or 0,
            item[1].get('start') or 0,
            str(item[0]),
        )
    )
    total_completed = len(completed)
    points = []
    for ident, _ in completed[-limit:]:
        perf = completed_fn(ident)
        rate = perf.get('tokens_per_second') if isinstance(perf, dict) else None
        valid = isinstance(rate, (int, float)) and not isinstance(rate, bool) and math.isfinite(rate) and rate >= 0
        points.append(
            dict(
                turn_id=ident,
                rate=float(rate) if valid else None,
                output_tokens=perf.get('output_tokens', 0) if isinstance(perf, dict) else 0,
                duration_ms=perf.get('duration_ms') if isinstance(perf, dict) else None,
                valid=valid,
            )
        )
    return points, total_completed


def format_speed_readout(rate, loading, performance_kind):
    if loading or rate is None:
        return '--'
    try:
        val = float(rate)
    except (TypeError, ValueError):
        return '--'
    if not math.isfinite(val) or val < 0:
        return '--'
    number = compact_tokens(val) if val >= 10000 else f'{val:.1f}'
    prefix = '~' if performance_kind == 'recorded_lower_bound' else ''
    return prefix + number


def format_recent_average(recent, loading):
    if loading:
        return '—', '—'
    recent = recent if isinstance(recent, dict) else {}
    rate = recent.get('tokens_per_second')
    if rate is not None and isinstance(rate, (int, float)) and not isinstance(rate, bool) and math.isfinite(rate):
        short = compact_tokens(rate) if rate >= 10000 else f'{rate:.1f}'
        return f'{short} tok/s', short
    if recent.get('reason') == 'invalid_turn_sample':
        return '记录不完整', '--'
    done = int(recent.get('completed_turns') or 0)
    return f'待满 2 轮（{done}/2）', f'{done}/2轮'


def classify_feedback(error, notice, loading, loading_since, route_status, tail, rate, now=None):
    """Build structured feedback banner + direct click action metadata."""
    now = time.monotonic() if now is None else now
    if error:
        if str(error).endswith('FileNotFoundError'):
            msg = '暂未找到对话日志，正在重试'
        elif str(error).endswith('PermissionError'):
            msg = '暂时无法打开日志，正在重试'
        else:
            msg = '日志读取失败，正在重试'
        return dict(visible=True, level='error', message=msg, action='retry', action_label='重读')
    if notice:
        return dict(visible=True, level='warning', message=str(notice), action='retry', action_label='重读')
    if loading:
        if needs_chat_selection(route_status):
            return dict(
                visible=True,
                level='warning',
                message=route_status.replace(' · 右键可手动固定', ''),
                action='choose',
                action_label='选对话',
            )
        if loading_since is not None and now - loading_since >= 15:
            return dict(
                visible=True,
                level='timeout',
                message='读取超时，可重读或手动选对话',
                action='choose',
                action_label='选对话',
            )
        return dict(visible=False, level=None, message=None, action=None, action_label='')
    read_warning = getattr(tail, 'read_warning', None) if tail else None
    if read_warning:
        return dict(visible=True, level='warning', message=str(read_warning), action='retry', action_label='重读')
    if rate is None and not (tail and getattr(tail, 'active', False)):
        return dict(
            visible=True,
            level='info',
            message='本轮缺少有效用量或正式耗时',
            action='retry',
            action_label='重读',
        )
    return dict(visible=False, level=None, message=None, action=None, action_label='')


def classify_status(error, notice, loading, feedback, tail, rate, performance_kind):
    if error or notice:
        return 'error', '读取异常', 'danger'
    if loading:
        if feedback.get('level') == 'warning' and feedback.get('action') == 'choose':
            return 'loading', '待选对话', 'warn'
        if feedback.get('level') == 'timeout':
            return 'timeout', '读取超时', 'warn'
        return 'loading', '', 'info'
    if tail and getattr(tail, 'read_warning', None):
        return 'warning', '记录不全', 'warn'
    if rate is None:
        if tail and getattr(tail, 'active', False):
            return 'waiting', '等待落盘', 'live'
        return 'unknown', '速度未知', 'muted'
    if performance_kind == 'recorded_lower_bound':
        return 'running', '生成中', 'live'
    return 'calibrated', '已校准', 'ok'


def build_hud_snapshot(
    *,
    thread=None,
    sessions=None,
    follow=True,
    loading=False,
    loading_since=None,
    error=None,
    notice=None,
    route_status='',
    tail=None,
    rate=None,
    performance=None,
    recent=None,
    total=None,
    windows=None,
    quota_caption='本地快照',
    cost=None,
    now_wall=None,
    now_mono=None,
):
    """Build the complete, grouped display snapshot consumed by Qt and Tk renderers."""
    now_wall = time.time() if now_wall is None else now_wall
    now_mono = time.monotonic() if now_mono is None else now_mono
    perf = performance if isinstance(performance, dict) else {}
    perf_kind = perf.get('kind')
    active = bool(tail and getattr(tail, 'active', False))

    feedback = classify_feedback(error, notice, loading, loading_since, route_status, tail, rate, now=now_mono)
    status_code, status_label, status_tone = classify_status(
        error, notice, loading, feedback, tail, rate, perf_kind
    )
    pulse = bool(loading or active)

    chat_title = resolve_chat_title(thread, sessions or [], follow=follow, limit=None)
    model_name = model_badge(tail, cost, loading)

    speed_value = format_speed_readout(rate, loading, perf_kind)
    avg_full, avg_short = format_recent_average(recent, loading)
    provisional = perf_kind == 'recorded_lower_bound'

    duration_ms = None if loading else perf.get('duration_ms')
    duration_text = format_duration_ms(duration_ms, provisional=provisional)

    # Current-turn structured usage (strictly scoped to the current turn!)
    turn_output = None
    turn_reasoning = None
    turn_input = None
    if tail and not loading:
        turn_output = getattr(tail, 'observed_output', None)
        turn_usage_fn = getattr(tail, 'turn_usage', None)
        if turn_output is not None and callable(turn_usage_fn):
            tu = turn_usage_fn() or {}
            turn_reasoning = tu.get('reasoning_output_tokens', 0)
            turn_input = tu.get('input_tokens')
        elif turn_output is not None:
            turn_reasoning = getattr(tail, 'reasoning', None)

    reasoning_percent = None
    if turn_output and turn_output > 0 and turn_reasoning is not None:
        reasoning_percent = round(100.0 * turn_reasoning / turn_output)

    if turn_output is None:
        reasoning_badge = '—'
    elif turn_reasoning is None:
        reasoning_badge = '—'
    elif turn_reasoning > 0 and reasoning_percent is not None:
        reasoning_badge = f'{compact_tokens(turn_reasoning)} ({reasoning_percent}%)'
    else:
        reasoning_badge = '0'

    sparkline, completed_turns = recent_turn_history(tail, limit=8) if (tail and not loading) else ([], 0)

    # Session cumulative totals (strictly scoped to the entire conversation!)
    totals = (getattr(tail, 'totals', None) or {}) if (tail and not loading) else {}
    sess_total = total if not loading else None
    if sess_total is None and totals:
        sess_total = totals.get('total_tokens')
    sess_input = totals.get('input_tokens') if totals else None
    sess_output = totals.get('output_tokens') if totals else None
    sess_cached = totals.get('cached_input_tokens') if totals else None

    cache_hit_percent = None
    if isinstance(sess_input, (int, float)) and sess_input > 0 and isinstance(sess_cached, (int, float)):
        cache_hit_percent = round(100.0 * max(0.0, min(sess_cached, sess_input)) / sess_input, 1)
    cache_hit_text = f'{cache_hit_percent:.1f}%' if cache_hit_percent is not None else '—'

    # Account quotas with reset countdown & alert colors
    quota_items = []
    if not loading and windows:
        for row in list(windows)[:2]:
            minutes = row.get('window_minutes')
            rem = row.get('remaining_percent')
            resets_at = row.get('resets_at')
            if minutes and minutes >= 1440:
                days = minutes / 1440
                win_label = f'{days:g} 天额度'
                short_label = f'{days:g}d'
            elif minutes:
                hours = minutes / 60
                win_label = f'{hours:g} 小时额度'
                short_label = f'{hours:g}h'
            else:
                win_label = '账户额度'
                short_label = '额度'
            alert = quota_alert_level(rem)
            rem_text = '未知' if rem is None else f'余 {rem:g}%'
            quota_items.append(
                dict(
                    label=win_label,
                    short_label=short_label,
                    window_minutes=minutes,
                    remaining_percent=rem,
                    remaining_text=rem_text,
                    reset_text=format_reset_countdown(resets_at, now=now_wall),
                    alert_level=alert,
                )
            )

    valid_quotas = [q for q in quota_items if q['remaining_percent'] is not None]
    lowest_quota = min(valid_quotas, key=lambda q: q['remaining_percent']) if valid_quotas else None

    # Smart secondary chip for the ultra-compact Pill HUD
    if feedback['visible'] and feedback['level'] in ('error', 'timeout'):
        pill_secondary = dict(
            text=status_label,
            tone='danger' if feedback['level'] == 'error' else 'warn',
            action=feedback['action'],
        )
    elif active and duration_text != '—':
        extra = f' · {compact_tokens(turn_output)}' if turn_output is not None else ''
        pill_secondary = dict(text=f'{duration_text}{extra}', tone='live', action=None)
    elif lowest_quota and lowest_quota['alert_level'] in ('critical', 'warn'):
        pill_secondary = dict(
            text=f"{lowest_quota['short_label']} 余{lowest_quota['remaining_percent']:g}%",
            tone='danger' if lowest_quota['alert_level'] == 'critical' else 'warn',
            action=None,
        )
    elif avg_short not in ('—', '--') and not avg_short.endswith('轮'):
        pill_secondary = dict(text=f'均 {avg_short}', tone='muted', action=None)
    elif lowest_quota:
        pill_secondary = dict(text=lowest_quota['remaining_text'], tone='muted', action=None)
    else:
        pill_secondary = dict(text=status_label, tone=status_tone, action=None)

    return dict(
        cost=cost if cost and not loading else dict(turn='—', session='—', fx_date=None, note=''),
        header=dict(
            chat_title=truncate_text(chat_title, 22),
            full_title=chat_title,
            thread_short=str(thread)[:8] if thread else '',
            model=model_name,
            follow=bool(follow),
            status_code=status_code,
            status_label=status_label,
            status_tone=status_tone,
            pulse=pulse,
        ),
        turn=dict(
            active=active,
            provisional=provisional,
            speed_value=speed_value,
            speed_numeric=None if loading else rate,
            speed_unit='tok/s',
            recent_avg_value=avg_full,
            recent_avg_short=avg_short,
            recent_avg_numeric=None if loading else (recent or {}).get('tokens_per_second'),
            duration_ms=duration_ms,
            duration_text=duration_text,
            output_tokens=turn_output,
            output_text=compact_tokens(turn_output),
            reasoning_tokens=turn_reasoning,
            reasoning_text=compact_tokens(turn_reasoning),
            reasoning_percent=reasoning_percent,
            reasoning_badge=reasoning_badge,
            input_tokens=turn_input,
            input_text=compact_tokens(turn_input),
            completed_turns=completed_turns,
            sparkline=sparkline,
        ),
        session=dict(
            label='历史累计' if getattr(tail, 'forked_from', None) else '对话累计',
            total_tokens=sess_total,
            total_text=compact_tokens(sess_total),
            input_tokens=sess_input,
            input_text=compact_tokens(sess_input),
            output_tokens=sess_output,
            output_text=compact_tokens(sess_output),
            cached_tokens=sess_cached,
            cached_text=compact_tokens(sess_cached),
            cache_hit_percent=cache_hit_percent,
            cache_hit_text=cache_hit_text,
        ),
        quotas=quota_items,
        lowest_quota=lowest_quota,
        quota_caption=quota_caption,
        quota_empty_text='等待读取额度' if loading else '暂无有效额度快照',
        feedback=feedback,
        pill_secondary=pill_secondary,
    )


@dataclass(frozen=True)
class CostDetail:
    widths: tuple
    rows: tuple
    notes: tuple
    height: int
    round_cells: tuple = ()
    round_height: int = 0


def cost_buttons(cost, scope):
    return [(key, f"{'▾' if scope == key else '▸'} {name}  {cost[key]}")
            for key, name in (('turn', '本轮'), ('session', '本对话'))]


def cost_detail_layout(cost, scope, width, measure, browser=None):
    """Both HUDs measure and paint these same rows using their own native fonts."""
    widths = (width // 4, width * 3 // 8, width - width // 4 - width * 3 // 8)
    if not scope:
        return CostDetail(widths, (), (), 0)
    detail = cost.get('breakdown', {}).get(scope) or {}
    entries = detail.get('categories') or []
    cells, notes = [], []
    round_cells, round_height = (), 0
    if browser is not None and 'rounds' in cost:
        rounds = cost['rounds']
        if scope == 'turn':
            selected = next((row for row in rounds if row['id'] == cost.get('turn_id')), None)
        else:
            selected = browser.selection(rounds) if browser.opened else None
        if selected and browser.request_turn == selected['id']:
            round_cells, round_height = request_layout(selected, browser, width, measure)
            return CostDetail(widths, (), (), round_height+6, round_cells, round_height)
        if scope == 'session':
            round_cells, round_height = round_layout(rounds, cost.get('round_count', len(rounds)), browser, width, measure)
            if browser.opened:
                if not selected:
                    return CostDetail(widths, (), (), round_height+6, round_cells, round_height)
                entries = selected['categories']
                detail = dict(speeds=selected.get('premiums', ()), efforts=[])
        if selected and 'request_count' in selected:
            link, round_height = request_layout(selected, browser, width, measure, top=round_height)
            round_cells += link
    if not entries or all(entry['tokens'] is None for entry in entries):
        notes.append('等待用量记录')
    else:
        cells.append(('计费项', 'Token 数', '人民币'))
        for label, entry in zip(('普通输入', '缓存命中', '输出'), entries):
            cells.append((label, f"{entry['tokens']:,}", entry['amount']))
        for speed in detail['speeds']:
            tier = speed_name(speed['tier'])
            mult = f"×{speed['multiplier']}" if speed['multiplier'] else '倍率待定'
            surcharge = speed['surcharge']
            caption = '加价' if surcharge.startswith('待') else '已含加价 '
            notes.append(f"{tier} {mult} · {speed['records']} 笔 · {caption}{surcharge}")
        for effort in detail['efforts']:
            name = effort_name(effort['effort'])
            output, reasoning = effort['output_tokens'], effort['reasoning_tokens']
            notes.append(f"思考档位 {name} · 输出 {output:,} token")
            if reasoning is None:
                text = '推理用量未记录'
            elif effort['measured'] != effort['records']:
                text = f"其中已记录推理 {reasoning:,} · {effort['reasoning_cost']}"
            else:
                share = f"（{reasoning/output:.1%}）" if output else ''
                text = f"其中推理 {reasoning:,}{share} · {effort['reasoning_cost']}"
            notes.append(text)
            if effort['timed_turns']:
                notes.append(f"同档完成 {effort['timed_turns']} 轮 · {format_duration_ms(effort['duration_ms'])}"
                             f" · {effort['tokens_per_second']:.1f} tok/s（含工具等待）")
        if any('¥' in entry['amount'] for entry in entries):
            notes.append('分项四舍五入到分，合计按原始精度计算。')
    rows = tuple((row, max(16, *(measure(text, w-4) + 2 for text, w in zip(row, widths)))) for row in cells)
    measured = tuple((text, max(15, measure(text, width-4) + 3)) for text in notes)
    return CostDetail(widths, rows, measured, 8 + round_height + sum(h for _, h in rows) + sum(h for _, h in measured),
                      round_cells, round_height)


@dataclass(frozen=True)
class DetailLayout:
    title_top: int
    header_bottom: int
    session_divider: int
    quota_heading: int
    cost_heading: int
    detail_top: int
    basis_top: int
    note_top: int
    feedback_top: int
    height: int


def detail_layout(quota_count, has_feedback, has_sparkline, *, model_height=14, title_height=18,
                  amount_height=18, note_height=14, breakdown_height=0, footer_height=0):
    title_top = 12 + max(22, model_height + 6) + 4
    header_bottom = title_top + title_height + 8
    # Heading, speed, metric tiles, optional history, and spacing to the divider.
    session_divider = header_bottom + 10 + 23 + 43 + 46 + (28 if has_sparkline else 0) + 11
    quota_heading = session_divider + 10 + 20 + 50 + 20 + 10
    cost_heading = quota_heading + 22 + (36 * quota_count if quota_count else 22)
    detail_top = cost_heading + 19 + amount_height + 2
    basis_top = detail_top + breakdown_height
    note_top = basis_top + 14
    content_bottom = note_top + note_height
    feedback_top = content_bottom + 6
    height = (feedback_top + 28 if has_feedback else content_bottom) + 14 + footer_height
    return DetailLayout(title_top, header_bottom, session_divider, quota_heading, cost_heading,
                        detail_top, basis_top, note_top, feedback_top, height)


def hud_dimensions(display_state, quota_count, has_feedback, has_sparkline=False):
    """Logical (unscaled) width and height for each HUD presentation state."""
    if display_state == 'pill':
        return (264, 42)
    if display_state == 'compact':
        return (298, 118 + (38 if has_feedback else 0))
    return (DETAIL_WIDTH, detail_layout(quota_count, has_feedback, has_sparkline).height)


def anchored_morph_position(x, y, old_w, old_h, new_w, new_h, bounds=None):
    """Expand/collapse around the nearest host/monitor corner without jumping offscreen."""
    anchor_right = True
    anchor_bottom = True
    if bounds and len(bounds) == 4:
        left, top, right, bottom = bounds
        mid_x = (left + right) / 2.0
        mid_y = (top + bottom) / 2.0
        anchor_right = (x + old_w / 2.0) >= mid_x
        anchor_bottom = (y + old_h / 2.0) >= mid_y
    nx = (x + old_w - new_w) if anchor_right else x
    ny = (y + old_h - new_h) if anchor_bottom else y
    if bounds and len(bounds) == 4:
        left, top, right, bottom = bounds
        if right - left >= new_w:
            nx = min(max(nx, left), right - new_w)
        else:
            nx = left
        if bottom - top >= new_h:
            ny = min(max(ny, top), bottom - new_h)
        else:
            ny = top
    return round(nx), round(ny)


def normalize_view_mode(value, minimal=False, compact=False):
    if value in VIEW_MODES:
        return value
    if minimal:
        return 'auto'
    if compact:
        return 'compact'
    return 'auto'


def cycle_view_mode(current):
    order = ('auto', 'compact', 'expanded')
    if current == 'floating':
        return 'compact'
    try:
        return order[(order.index(current) + 1) % len(order)]
    except ValueError:
        return 'auto'
