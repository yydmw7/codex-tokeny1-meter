"""Estimate the value of recorded Codex tokens at the current public USD rate card."""
from decimal import Decimal, ROUND_HALF_UP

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
    return model, {'priority': 'fast', 'default': 'standard'}.get(tier, tier)


def count_tokens(values):
    return tuple(values[key] for key in TOKEN_FIELDS)


def price_sample(tokens, model, tier, at, catalog):
    prices = catalog.get('prices', {}).get('data', {})
    row = prices.get('models', {}).get(model)
    if not row:
        return None
    multiplier = '1'
    if tier and tier != 'standard':
        rule = catalog.get('speeds', {}).get('data', {}).get(model, {}).get(tier)
        if not rule and tier == 'fast' and model in prices['fast']:
            rule = [prices['fast'][model]]
        if not rule or (len(rule) > 1 and at is None):
            return None
        multiplier = rule[-1] if len(rule) > 1 and at >= rule[1] else rule[0]
    inp, cached, output = tokens
    input_price, cache_price, output_price = map(Decimal, row)
    return ((inp-cached)*input_price + cached*cache_price + output*output_price) * Decimal(multiplier) / MILLION


def _amount(usd, priced, missing, incomplete, fx, recorded):
    if not recorded:
        return '—'
    if not priced:
        return '待定价' if missing else '待记录'
    if not fx:
        return '待汇率'
    cny = usd * Decimal(fx['cny']) / Decimal(fx['usd'])
    rounded = cny.quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
    amount = '<¥0.01' if cny and not rounded else f'¥{rounded:,.2f}'
    return amount + ('（部分）' if incomplete or missing else '')


def estimate(tail, state):
    catalog, failed = state
    fx = catalog.get('fx', {}).get('data')
    turn_text = '—'
    total_usd = Decimal(0)
    priced = missing = 0
    assumed = incomplete = False
    accounted = [0, 0, 0]
    models = set()
    for ident, row in (tail.turns.items() if tail else ()):
        turn_usd = Decimal(0)
        known = unknown = 0
        observed = [0, 0, 0]
        canonical = row['requests']
        if canonical:
            samples = ((tail.requests[(ident, rid)], *row['price_requests'][rid]) for rid in canonical)
        else:
            samples = iter(row['price_fallback'])
        contexts = row['price_contexts']
        for values, at, model, tier in samples:
            # Select only a context from this turn and at/before this request.
            context = next((ctx for ctx in reversed(contexts) if ctx[0] <= (at or 0)), None)
            if context:
                model, tier = model or context[1], tier or context[2]
            if model:
                models.add(model)
            assumed |= not bool(tier)
            tokens = count_tokens(values)
            value = price_sample(tokens, model, tier, at, catalog)
            if value is None:
                unknown += 1
            else:
                known += 1
                turn_usd += value
            for i, count in enumerate(tokens):
                observed[i] += count
                accounted[i] += count
        partial = row['rejected_usage'] or (not canonical and not row['fallback_complete'])
        if row['reported_usage'] is not None:
            partial |= tuple(observed) != count_tokens(row['reported_usage'])
        if canonical and row['fallback_observed'] and any(row['fallback'][k] > observed[i] for i,k in enumerate(TOKEN_FIELDS)):
            partial = True
        if ident == tail.turn:
            turn_text = _amount(turn_usd, known, unknown, partial, fx, known or unknown or partial)
        priced += known
        missing += unknown
        incomplete |= partial
        total_usd += turn_usd
    if tail and tail.price_total is not None:
        incomplete |= tuple(accounted) != count_tokens(tail.price_total)
    session_text = _amount(total_usd, priced, missing, incomplete, fx, priced or missing or incomplete)
    detail = []
    if failed:
        if any(k in catalog for k in failed):
            detail.append('更新失败，沿用缓存')
        else:
            detail.append('等待官方数据')
    if missing:
        detail.append(f'{missing} 条待定价')
    if incomplete:
        detail.append('用量记录不完整')
    if assumed:
        detail.append('未记速度按标准档')
    return dict(turn=turn_text, session=session_text, fx_date=fx['date'] if fx else None,
                note=' · '.join(detail), models=sorted(models), unpriced=missing,
                incomplete=bool(incomplete), assumed_standard=bool(assumed))
