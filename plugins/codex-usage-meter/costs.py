"""Estimate the value of recorded Codex tokens at the current public USD rate card."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from operator import itemgetter

from pricing import model_key


TOKEN_FIELDS = ('input_tokens', 'cached_input_tokens', 'output_tokens')
MILLION = Decimal(1_000_000)


def price_identity(payload):
    collaboration = payload.get('collaboration_mode')
    settings = collaboration.get('settings') if isinstance(collaboration, dict) else None
    settings = settings if isinstance(settings, dict) else {}
    model = model_key(payload.get('model') or payload.get('model_id') or settings.get('model'))
    tier = payload.get('service_tier') or payload.get('speed') or settings.get('service_tier')
    tier = tier.strip().lower() if isinstance(tier, str) else ''
    reasoning = payload.get('reasoning')
    effort = (payload.get('effort') or payload.get('reasoning_effort') or payload.get('model_reasoning_effort')
              or (reasoning.get('effort') if isinstance(reasoning, dict) else None) or settings.get('reasoning_effort'))
    return model, {'priority': 'fast', 'default': 'standard'}.get(tier, tier), effort.strip().lower() if isinstance(effort, str) else ''


def count_tokens(values):
    return tuple(values[key] for key in TOKEN_FIELDS)


def covers_tokens(counted, reported):
    inp, cached, output = counted
    other_inp, other_cached, other_output = reported
    return cached >= other_cached and inp - cached >= other_inp - other_cached and output >= other_output


def _context_at(history, at):
    index = bisect_right(history, at or 0, key=itemgetter(0))
    return history[index - 1] if index else None


def _effective_history(events):
    # A change to reasoning effort alone preserves the earlier speed and its timestamp.
    empty = (0, '')
    model = speed = effort = empty
    history = []
    for at, new_model, new_speed, new_effort in events:
        if new_model:
            if model[1] and model[1] != new_model:
                speed = effort = empty
            model = (at, new_model)
        if new_speed:
            speed = (at, new_speed)
        if new_effort:
            effort = (at, new_effort)
        history.append((at, model, speed, effort))
    return history


def _sample_identity(model, tier, effort, at, turn_contexts, thread_settings):
    contexts = [ctx for history in (turn_contexts, thread_settings) if (ctx := _context_at(history, at))]
    def latest(column, candidates):
        return max((ctx[column] for ctx in candidates if ctx[column][1]), key=itemgetter(0), default=(0, ''))[1]
    model = model or latest(1, contexts)
    matching = [ctx for ctx in contexts if not ctx[1][1] or ctx[1][1] == model]
    return model, tier or latest(2, matching), effort or latest(3, matching)


def _speed_multiplier(model, tier, at, catalog):
    if not tier or tier == 'standard':
        return Decimal(1)
    rule = catalog.get('speeds', {}).get('data', {}).get(model, {}).get(tier)
    if not rule and tier == 'fast':
        fast = catalog.get('prices', {}).get('data', {}).get('fast', {}).get(model)
        rule = [fast] if fast else None
    if not rule or (len(rule) > 1 and at is None):
        return None
    return Decimal(rule[-1] if len(rule) > 1 and at >= rule[1] else rule[0])


@dataclass
class _Quote:
    units: tuple
    multiplier: Decimal | None
    amounts: tuple | None = None
    premium: Decimal | None = None
    output_rate: Decimal | None = None


def _quote(tokens, model, tier, at, catalog):
    inp, cached, output = tokens
    multiplier = _speed_multiplier(model, tier, at, catalog)
    quote = _Quote((inp-cached, cached, output), multiplier)
    rates = catalog.get('prices', {}).get('data', {}).get('models', {}).get(model)
    if rates and multiplier is not None:
        standard = tuple(n * Decimal(rate) / MILLION for n, rate in zip(quote.units, rates))
        quote.amounts = tuple(value * multiplier for value in standard)
        quote.premium = sum(standard) * (multiplier - 1)
        quote.output_rate = Decimal(rates[2]) * multiplier / MILLION
    return quote


def price_sample(tokens, model, tier, at, catalog):
    amounts = _quote(tokens, model, tier, at, catalog).amounts
    return sum(amounts) if amounts is not None else None


def _yuan(usd, fx, places=2):
    if usd is None:
        return '待定价'
    if not fx:
        return '待汇率'
    cny = usd * Decimal(fx['cny']) / Decimal(fx['usd'])
    step = Decimal(1).scaleb(-places)
    rounded = cny.quantize(step, rounding=ROUND_HALF_UP)
    if cny and not rounded:
        return f'<¥{step:f}'
    amount = f'{rounded:,.{places}f}'
    if places > 2:
        whole, fraction = amount.split('.')
        amount = whole + '.' + fraction.rstrip('0').ljust(2, '0')
    return '¥' + amount


def _amount(usd, priced, missing, incomplete, fx, recorded):
    if not recorded:
        return '—'
    if not priced:
        return '待定价' if missing else '待记录'
    if not fx:
        return '待汇率'
    return _yuan(usd, fx) + ('（部分）' if incomplete or missing else '')


def _request_detail(rid, at, model, tier, effort, multiplier, quote, fx):
    def amount(value):
        return _yuan(value, fx, places=6) if quote else '待用量'
    units = quote.units if quote else (None,) * 3
    amounts = quote.amounts if quote else None
    return dict(id=rid, at=at, model=model, tier=tier, effort=effort,
                multiplier=str(multiplier) if multiplier is not None else None,
                categories=[dict(tokens=n, amount=amount(value)) for n, value in zip(units, amounts or (None,) * 3)],
                amount=amount(sum(amounts) if amounts is not None else None),
                surcharge=amount(quote.premium if quote else None) if multiplier and multiplier > 1 else None)


@dataclass
class _SpeedGroup:
    records: int = 0
    priced: int = 0
    premium: Decimal = Decimal(0)


@dataclass
class _EffortGroup:
    records: int = 0
    measured: int = 0
    priced: int = 0
    output: int = 0
    reasoning: int = 0
    reasoning_usd: Decimal = Decimal(0)
    timed_turns: int = 0
    duration_ms: int = 0
    timed_output: int = 0


@dataclass
class _Scope:
    units: list = field(default_factory=lambda: [0, 0, 0])
    amounts: list = field(default_factory=lambda: [Decimal(0)] * 3)
    speeds: dict = field(default_factory=lambda: defaultdict(_SpeedGroup))
    efforts: dict = field(default_factory=lambda: defaultdict(_EffortGroup))
    priced: int = 0
    missing: int = 0
    partial: bool = False

    def add(self, quote, tier, effort, reasoning):
        priced = quote.amounts is not None
        self.priced += int(priced)
        self.missing += int(not priced)
        for i, count in enumerate(quote.units):
            self.units[i] += count
            if priced:
                self.amounts[i] += quote.amounts[i]
        if tier and tier != 'standard':
            speed = self.speeds[tier, quote.multiplier]
            speed.records += 1
            if priced:
                speed.priced += 1
                speed.premium += quote.premium
        group = self.efforts[effort]
        group.records += 1
        group.output += quote.units[2]
        if reasoning is not None:
            group.measured += 1
            group.reasoning += reasoning
            if priced:
                group.priced += 1
                group.reasoning_usd += reasoning * quote.output_rate

    def display(self, fx):
        records = self.priced + self.missing
        def amount(usd):
            return _amount(usd, self.priced, self.missing, self.partial, fx, records or self.partial)
        total = amount(sum(self.amounts))
        categories = [dict(tokens=n if records else None, amount=amount(value))
                      for n, value in zip(self.units, self.amounts)]
        speeds = [dict(tier=tier, multiplier=str(mult) if mult is not None else None, records=g.records,
                       surcharge=_amount(g.premium, g.priced, g.records-g.priced, False, fx, True))
                  for (tier, mult), g in sorted(self.speeds.items(), key=lambda entry: (entry[0][0], entry[0][1] or 0))]
        efforts = [dict(effort=name, records=g.records, output_tokens=g.output,
                        reasoning_tokens=g.reasoning if g.measured else None, measured=g.measured,
                        reasoning_cost=_amount(g.reasoning_usd, g.priced, g.measured-g.priced,
                                               g.measured < g.records, fx, g.measured),
                        timed_turns=g.timed_turns, duration_ms=g.duration_ms or None,
                        tokens_per_second=g.timed_output*1000/g.duration_ms if g.duration_ms else None)
                   for name, g in sorted(self.efforts.items())]
        return total, dict(categories=categories, speeds=speeds, efforts=efforts)


def estimate(tail, state, *, request_turn=None):
    catalog, failed = state
    fx = catalog.get('fx', {}).get('data')
    session = _Scope()
    turn_text, turn_detail = _Scope().display(fx)
    rounds = []
    assumed = False
    accounted = [0, 0, 0]
    models = set()
    current = None
    latest_at = -1
    settings = _effective_history(tail.price_settings) if tail else []
    for ident, row in (tail.turns.items() if tail else ()):
        turn = _Scope()
        observed = [0, 0, 0]
        canonical = row['requests']
        requests = [] if ident == request_turn else None
        if canonical:
            samples = ((rid, tail.requests[(ident, rid)], *meta) for rid, meta in row['price_requests'].items())
        else:
            samples = ((None, *sample) for sample in row['price_fallback'])
        contexts = _effective_history(row['price_contexts'])
        scopes = (turn, session)
        turn_efforts = set()
        speeds = set()
        first_usage = None
        for rid, values, at, model, tier, effort, has_reasoning in samples:
            model, tier, effort = _sample_identity(model, tier, effort, at, contexts, settings)
            # Reuse the priced identity. A late mirror from an older request must not
            # switch the HUD back to a previous model or reasoning effort.
            if ident == tail.turn and (at or 0) >= latest_at:
                latest_at = at or 0
                current = dict(model=model, effort=effort, tier=tier)
            turn_efforts.add(effort)
            if model:
                models.add(model)
            assumed |= not bool(tier)
            tokens = count_tokens(values)
            quote = _quote(tokens, model, tier, at, catalog)
            if requests is not None and rid is not None:
                requests.append(_request_detail(rid, at, model, tier, effort, quote.multiplier, quote, fx))
            speeds.add((tier, str(quote.multiplier) if quote.multiplier is not None else None))
            if at is not None and (first_usage is None or at < first_usage):
                first_usage = at
            for scope in scopes:
                scope.add(quote, tier, effort, values['reasoning_output_tokens'] if has_reasoning else None)
            for i, count in enumerate(tokens):
                observed[i] += count
                accounted[i] += count
        unmeasured = row['unmeasured_requests']
        if requests is not None:
            for rid, (at, model, tier, effort) in unmeasured.items():
                model, tier, effort = _sample_identity(model, tier, effort, at, contexts, settings)
                requests.append(_request_detail(rid, at, model, tier, effort, _speed_multiplier(model, tier, at, catalog), None, fx))
            requests.sort(key=lambda item: item['at'] if item['at'] is not None else float('inf'))
            for index, item in enumerate(requests, 1):
                item['number'] = index
        partial = tail.turn_integrity(ident) == 'partial' or (not canonical and not row['fallback_complete'])
        if row['reported_usage'] is not None:
            partial |= tuple(observed) != count_tokens(row['reported_usage'])
        if canonical and row['fallback_observed'] and not covers_tokens(observed, count_tokens(row['fallback'])):
            partial = True
        for scope in scopes:
            scope.partial |= partial
        # Only full, single-effort turns have an attributable wall-clock duration.
        if row['complete'] and not partial and len(turn_efforts) == 1 and '' not in turn_efforts:
            perf = tail.completed_performance(ident)
            if perf['kind'] == 'completed_turn' and perf['output_tokens'] == observed[2]:
                effort_name = next(iter(turn_efforts))
                for scope in scopes:
                    group = scope.efforts[effort_name]
                    group.timed_turns += 1
                    group.duration_ms += perf['duration_ms']
                    group.timed_output += perf['output_tokens']
        amount, detail = turn.display(fx)
        if ident == tail.turn:
            turn_text, turn_detail = amount, detail
        questions = row['questions']
        stamp = row['start'] if row['start'] is not None else min(questions.values(), default=float('inf'))
        if first_usage is not None:
            stamp = min(stamp, first_usage)
        if not speeds:
            # Before the first request, show only settings in force for this turn.
            event_times = [row['end'], row['start'], contexts[-1][0] if contexts else None, *questions.values()]
            if ident == tail.turn and tail.active and settings:
                event_times.append(settings[-1][0])
            as_of = max((t for t in event_times if t is not None and t != float('inf')), default=0)
            model, tier, effort = _sample_identity('', '', '', as_of, contexts, settings)
            if ident == tail.turn:
                current = dict(model=model, effort=effort, tier=tier)
            multiplier = _speed_multiplier(model, tier, as_of, catalog) if tier else None
            speeds.add((tier, str(multiplier) if multiplier is not None else None))
            turn_efforts.add(effort)
        count = len(canonical) + len(unmeasured)
        if count:
            coverage = 'partial' if partial or row['anonymous_requests'] else 'recorded'
        elif row['fallback_observed'] or row['reported_usage'] is not None or partial:
            coverage = 'aggregate'
        else:
            coverage = 'waiting'
        entry = dict(id=ident, question=' · '.join(sorted(questions, key=questions.get)),
                     active=ident == tail.turn and tail.active, request_count=count, request_coverage=coverage,
                     amount=amount, categories=detail['categories'], efforts=sorted(turn_efforts),
                     premiums=detail['speeds'],
                     speeds=sorted(speeds, key=lambda value: (value[0], Decimal(value[1] or 0))))
        if requests is not None:
            entry['requests'] = requests
        rounds.append((stamp, entry))
    # Thread checkpoints of a fork include inherited history; price only its own work.
    if tail and tail.totals is not None and not tail.forked_from:
        session.partial |= tuple(accounted) != count_tokens(tail.totals)
    if tail and tail.request_checkpoint and not tail.forked_from:
        session.partial |= not covers_tokens(accounted, count_tokens(tail.request_checkpoint.total))
    accounting = tail.accounting() if tail else {}
    session.partial |= accounting.get('integrity') == 'partial'
    session_text, session_detail = session.display(fx)
    ordered_rounds = []
    number = 0
    for _, entry in sorted(rounds, key=itemgetter(0)):
        if entry['id'] == 'unknown':
            entry['number'] = None
        else:
            number += 1
            entry['number'] = number
        ordered_rounds.append(entry)
    detail = []
    if accounting.get('forked_from'):
        from hud_model import compact_tokens
        local = accounting['local']
        detail.append('分支新增 ' + (compact_tokens(local['total_tokens']) if local else '未知') + ' token · 仅估算新增')
    if accounting.get('integrity') == 'aggregate':
        detail.append('仅有累计快照')
    if failed:
        if any(k in catalog for k in failed):
            detail.append('更新失败，沿用缓存')
        else:
            detail.append('等待官方数据')
    if session.missing:
        detail.append(f'{session.missing} 条待定价')
    if session.partial:
        detail.append('用量记录不完整')
    if assumed:
        detail.append('未记速度按标准档')
    return dict(accounting=accounting, turn=turn_text, turn_id=tail.turn if tail else None, current=current,
                session=session_text, fx_date=fx['date'] if fx else None,
                note=' · '.join(detail), models=sorted(models), unpriced=session.missing,
                incomplete=bool(session.partial), assumed_standard=bool(assumed),
                breakdown=dict(turn=turn_detail, session=session_detail), round_count=number, rounds=ordered_rounds)
