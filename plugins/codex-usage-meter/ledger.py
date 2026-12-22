"""Shared rollout ownership and turn reconciliation for the HUD and report index."""
from datetime import datetime

FIELDS = ('input_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'output_tokens',
          'reasoning_output_tokens', 'total_tokens')


def timestamp(raw):
    try:
        return datetime.fromisoformat(raw.replace('Z', '+00:00')).timestamp()
    except (AttributeError, ValueError, OverflowError, OSError):
        return None


def belongs_to_rollout(state, obj):
    """Only the first header owns the file. Nested headers can describe replayed ancestry."""
    p = obj['payload']
    if obj.get('type') == 'session_meta':
        if not state.get('owner') and p.get('id'):
            state['owner'] = p['id']
            state['project'] = p.get('cwd') or '未知项目'
            state['parent'] = p.get('parent_thread_id')
            state['fork'] = p.get('forked_from_id') or p.get('forked_from_thread_id')
            if state['fork'] or state['parent']:
                state['fork_at'] = timestamp(p.get('timestamp')) or timestamp(obj.get('timestamp'))
                state['start_ordinal'] = p.get('subagent_history_start_ordinal')
                if not state['parent'] and obj.get('ordinal') == p.get('forked_from_ordinal_exclusive'):
                    state['start_ordinal'] = obj.get('ordinal')
        return False
    owner = state.get('owner')
    if owner and p.get('thread_id') and p['thread_id'] != owner:
        return False
    ordinal, start = obj.get('ordinal'), state.get('start_ordinal')
    if isinstance(start, int) and isinstance(ordinal, int):
        return ordinal >= start
    at = timestamp(obj.get('timestamp'))
    return not (state.get('fork_at') and at is not None and at < state['fork_at'])


def zero():
    return dict.fromkeys(FIELDS, 0)


def usage(raw):
    if not isinstance(raw, dict) or not all(k in raw for k in ('input_tokens', 'output_tokens')):
        return None
    result = {k: raw.get(k, 0) for k in FIELDS}
    if any(type(v) is not int or v < 0 for v in result.values()):
        return None
    if 'total_tokens' not in raw:
        result['total_tokens'] = result['input_tokens'] + result['output_tokens']
    if result['cached_input_tokens'] > result['input_tokens'] or result['reasoning_output_tokens'] > result['output_tokens']:
        return None
    return result


def difference(new, old):
    return usage({k: new[k] - old[k] for k in FIELDS})


def reconcile(exact, reported, fallback, reliable=True):
    """Choose one consistent total. Never add overlapping turn and request counters."""
    best = exact
    partial = False
    for sample, native in ((reported, False), (fallback, True)):
        if not sample:
            continue
        if not native and any(sample[k] != exact[k] for k in ('input_tokens', 'cached_input_tokens', 'output_tokens', 'total_tokens')):
            partial = True
        if sample['total_tokens'] <= best['total_tokens']:
            continue
        partial = True
        if native and not reliable:
            continue
        if difference(sample, best) is not None:
            best = sample
    return best, partial
