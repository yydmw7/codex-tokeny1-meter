from decimal import Decimal
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from costs import estimate, price_sample
from hud_model import build_hud_snapshot
from pricing import FX_URL, RATE_URL, SPEED_URL, PriceCatalog, parse_fx, parse_prices, parse_speeds
from telemetry import SessionTelemetry


def price_table(model, rates):
    header = '<tr><th>Model</th><th>Input</th><th>Cached input</th><th>Output</th></tr>'
    return '<table>' + header + '<tr>' + ''.join(f'<td>{v}</td>' for v in [model, *rates]) + '</tr></table>'


def card(extra=''):
    return ('Per 1 million input tokens. No long-context multiplier applies. '
            '<h2>Chat models</h2>' + price_table('GPT A', ['$90', '$10', '$200']) +
            '<h2>ChatGPT Work and Codex models</h2>' +
            price_table('GPT A', ['$8', '$0.40', '$40']).replace('</table>', extra + '</table>') +
            '<h2>Deep research</h2>' + price_table('GPT A', ['$20', '$10', '$200']))


SPEEDS = r"""## Speed multipliers
Fast
| Model | Included usage | Credits / PAYG |
| GPT A<br />GPT B | 2.5x | 2x |
Ultrafast
| Model | Included usage | Credits / PAYG |
| GPT A | 6x | 3x\* / 6x |
Eligible overages cost 3x the Standard rate through February 28, 2027. Both cost 6x starting March 1, 2027 (Pacific time).
## Token rates
There is no separate cache-write charge.
"""
FX = '<Envelope><Cube><Cube time="2026-11-27"><Cube currency="USD" rate="1.25"/><Cube currency="CNY" rate="8.75"/></Cube></Cube></Envelope>'
ROW_B = '<tr><td>GPT B</td><td>$2</td><td>$0.1</td><td>$10</td></tr>'


def state():
    return ({'prices': {'data': parse_prices(card(ROW_B))}, 'speeds': {'data': parse_speeds(SPEEDS)},
             'fx': {'data': parse_fx(FX)}}, frozenset())


def usage(inp=1_000_000, cache=500_000, out=100_000):
    return dict(input_tokens=inp, cached_input_tokens=cache, output_tokens=out,
                reasoning_output_tokens=out//2, cache_write_input_tokens=inp-cache)


class EstimationTests(unittest.TestCase):
    def setUp(self):
        self.tail = SessionTelemetry('unused', 'chat')
        self.first = usage()
        self.record('event_msg', dict(type='task_started', turn_id='a'), 0)
        self.context('a', 'gpt-a', 1)

    def record(self, kind, payload, second):
        self.tail.consume(dict(type=kind, payload=payload, timestamp=f'2026-11-27T10:00:{second:02}Z'))

    def context(self, turn, model, second, **extra):
        self.record('turn_context', dict(turn_id=turn, model=model, effort='max', **extra), second)

    def request(self, turn, rid, second, **extra):
        self.record('token_usage_record', dict(thread_id='chat', turn_id=turn, response_id=rid, usage=self.first, **extra), second)

    def test_mixed_turns_mirrors_and_explicit_request_model(self):
        self.request('a', 'first', 2)
        self.request('a', 'first', 2)
        self.record('event_msg', dict(type='task_started', turn_id='b'), 3)
        self.context('b', 'gpt-b', 4, service_tier='standard')
        self.request('b', 'second', 5)
        self.request('b', 'third', 6, model='gpt-a', service_tier='priority')
        result = estimate(self.tail, state())
        # GPT A = 0.5*8 + 0.5*0.4 + 0.1*40 = USD 8.20. USD/CNY = 7.
        self.assertEqual(result['turn'], '¥129.15')
        self.assertEqual(result['session'], '¥186.55')
        self.assertEqual(result['models'], ['gpt-a', 'gpt-b'])
        self.assertIn('未记速度按标准档', result['note'])

    def test_model_switch_within_one_turn_uses_time_of_each_request(self):
        self.request('a', 'first', 2)
        self.context('a', 'gpt-b', 4)
        self.request('a', 'second', 5)
        self.request('a', 'late_mirror', 3)
        self.assertEqual(estimate(self.tail, state())['turn'], '¥129.15')

    def test_astra_persistent_is_effort_not_speed_and_uses_own_payg_rate(self):
        data, failed = state()
        data['prices']['data'] = parse_prices(card().replace('GPT A', 'GPT-6.3 Astra'))
        data['speeds']['data'] = parse_speeds(SPEEDS.replace('GPT B', 'GPT-6.3 Astra'))
        model = 'gpt-6.3-astra'
        self.record('event_msg', dict(type='thread_settings_applied', thread_settings=dict(
            model=model, reasoning_effort='persistent', service_tier='default')), 3)
        self.assertEqual(estimate(self.tail, (data, failed))['current'],
                         dict(model=model, effort='persistent', tier='standard'))
        self.request('a', 'new', 4, model=model)
        self.request('a', 'old', 2, model=model, effort='high', service_tier='priority')
        result = estimate(self.tail, (data, failed), request_turn='a')
        self.assertEqual(result['turn'], '¥172.20')
        self.assertEqual([r['multiplier'] for r in result['rounds'][0]['requests']], ['2', '1'])
        self.assertIsNone(price_sample((100, 0, 20), model, 'ultrafast', 1, data))
        def badge(**kwargs):
            return build_hud_snapshot(tail=self.tail, cost=result, **kwargs)['header']['model']
        self.assertEqual(badge(), 'GPT-6.3 Astra · Persistent')
        self.assertEqual(badge(loading=True), '')
        self.record('event_msg', dict(type='task_started', turn_id='b'), 5)
        self.assertNotIn('Persistent', badge())

    def test_routed_request_badge_does_not_inherit_different_model_effort(self):
        self.request('a', 'routed', 2, model='gpt-6.3-astra')
        result = estimate(self.tail, ({}, set()))
        self.assertEqual(result['turn'], '待定价')
        self.assertEqual(build_hud_snapshot(tail=self.tail, cost=result)['header']['model'], 'GPT-6.3 Astra')

    def test_native_and_request_counters_never_charge_the_same_tokens_twice(self):
        self.record('event_msg', dict(type='token_count', info={'total_token_usage': self.first, 'last_token_usage': self.first}), 2)
        self.request('a', 'first', 3, thread_token_usage=self.first)
        self.request('a', 'second', 4, thread_token_usage=usage(2_000_000, 1_000_000, 200_000))
        self.assertEqual(estimate(self.tail, state())['session'], '¥114.80')

    def test_legacy_deltas_price_each_model_and_surface_a_truncated_start(self):
        self.record('event_msg', dict(type='token_count', info={'total_token_usage': self.first, 'last_token_usage': self.first}), 2)
        self.record('event_msg', dict(type='task_started', turn_id='b'), 3)
        self.context('b', 'gpt-b', 4)
        self.record('event_msg', dict(type='token_count', info={'total_token_usage': usage(2_000_000, 1_000_000, 200_000),
                                                                'last_token_usage': self.first}), 5)
        result = estimate(self.tail, state())
        self.assertEqual((result['turn'], result['session']), ('¥14.35', '¥71.75'))
        self.request('b', 'only-recorded-request', 6, thread_token_usage=usage(3_000_000, 1_500_000, 300_000))
        self.assertIn('部分', estimate(self.tail, state())['session'])

    def test_compaction_echo_and_following_mirror_cannot_reduce_verified_thread_total(self):
        def legacy(second, total, last):
            self.record('event_msg', dict(type='token_count', info=dict(total_token_usage=total, last_token_usage=last)), second)

        twice = usage(2_000_000, 1_000_000, 200_000)
        three = usage(3_000_000, 1_500_000, 300_000)
        self.request('a', 'r1', 2, thread_token_usage=self.first, turn_token_usage=self.first)
        legacy(3, self.first, self.first)
        self.request('a', 'compaction', 4, thread_token_usage=twice, turn_token_usage=twice)
        legacy(5, self.first, usage(0, 0, 0))
        self.assertEqual(estimate(self.tail, state())['session'], '¥114.80')
        self.request('a', 'r3', 6, thread_token_usage=three, turn_token_usage=three)
        legacy(7, twice, self.first)
        legacy(8, twice, self.first)
        self.assertEqual(estimate(self.tail, state())['session'], '¥172.20')
        self.assertEqual(self.tail.snapshot_source, 'token_usage_record.thread_token_usage')
        self.assertEqual(self.tail.totals['input_tokens'], three['input_tokens'])
        # An unmatched advance even on the smaller baseline is independent evidence.
        legacy(9, usage(2_500_000, 1_250_000, 250_000), usage(500_000, 250_000, 50_000))
        self.assertEqual(estimate(self.tail, state())['session'], '¥172.20（部分）')
        # A late itemized record fills the gap, including when replayed twice.
        total = usage(3_500_000, 1_750_000, 350_000)
        self.first = usage(500_000, 250_000, 50_000)
        for _ in range(2):
            self.request('a', 'late', 9, thread_token_usage=total, turn_token_usage=total)
        self.assertEqual(estimate(self.tail, state())['session'], '¥200.90')

    def test_missing_request_is_not_hidden_by_a_smaller_later_snapshot(self):
        self.request('a', 'r2', 2, thread_token_usage=usage(2_000_000, 1_000_000, 200_000))
        self.record('event_msg', dict(type='token_count', info=dict(total_token_usage=self.first, last_token_usage=self.first)), 3)
        self.assertEqual(estimate(self.tail, state())['session'], '¥57.40（部分）')

    def test_applied_thread_speed_is_scoped_by_time_model_and_thread(self):
        def settings(second, model, speed, thread='chat'):
            self.record('event_msg', dict(type='thread_settings_applied', thread_id=thread,
                                       thread_settings=dict(model=model, service_tier=speed)), second)

        self.request('a', 'early', 2)
        settings(4, 'gpt-a', 'priority')
        self.record('event_msg', dict(type='task_started', turn_id='b'), 5)
        self.context('b', 'gpt-a', 6)
        settings(7, 'gpt-a', 'default', 'other-thread')
        self.request('b', 'fast', 8)
        result = estimate(self.tail, state())
        self.assertEqual((result['turn'], result['session']), ('¥114.80', '¥172.20'))
        self.assertTrue(result['assumed_standard'])  # The earlier request predates the setting.
        settings(1, 'gpt-a', 'default')  # An older setting discovered in a late mirror.
        self.assertFalse(estimate(self.tail, state())['assumed_standard'])
        self.request('b', 'override', 9, service_tier='standard')
        self.request('b', 'other-model', 10, model='gpt-b')
        self.assertEqual(estimate(self.tail, state())['turn'], '¥186.55')
        settings(11, 'gpt-a', 'default')
        self.request('b', 'standard', 12)
        self.assertEqual(estimate(self.tail, state())['session'], '¥301.35')
        self.assertTrue(estimate(self.tail, state())['assumed_standard'])  # No speed for GPT B.

    def test_unpriced_no_logs_no_fx_and_observed_zero_are_distinct(self):
        self.assertEqual(estimate(self.tail, state())['turn'], '—')
        self.request('a', 'unknown', 2, model='unpublished-model')
        self.assertEqual(estimate(self.tail, state())['turn'], '待定价')
        self.request('a', 'known', 3)
        self.assertEqual(estimate(self.tail, state())['turn'], '¥57.40（部分）')
        card_only, _ = state()
        card_only.pop('fx')
        self.assertEqual(estimate(self.tail, (card_only, set()))['turn'], '待汇率')
        self.record('event_msg', dict(type='task_started', turn_id='b'), 4)
        self.first = usage(0, 0, 0)
        self.request('b', 'zero', 5, model='gpt-a')
        self.assertEqual(estimate(self.tail, state())['turn'], '¥0.00')
        self.first = usage(1, 0, 0)
        self.request('b', 'tiny', 6, model='gpt-a')
        self.assertEqual(estimate(self.tail, state())['turn'], '<¥0.01')

    def test_earlier_turn_without_model_never_inherits_later_model(self):
        self.tail = SessionTelemetry('unused', 'chat')
        self.record('event_msg', dict(type='task_started', turn_id='a'), 0)
        self.request('a', 'unknown', 2)
        self.context('b', 'gpt-a', 3)
        self.assertEqual(estimate(self.tail, state())['turn'], '待定价')

    def test_drilldown_scopes_reasoning_and_speed_premium_share_the_priced_requests(self):
        self.request('a', 'standard', 2, service_tier='standard')
        self.record('event_msg', dict(type='task_started', turn_id='b'), 3)
        self.record('turn_context', dict(turn_id='b', model='gpt-a', effort='high', service_tier='priority'), 4)
        for _ in range(2):
            self.request('b', 'fast', 5)
        cost = estimate(self.tail, state())
        self.assertEqual((cost['turn'], cost['session']), ('¥114.80', '¥172.20'))
        turn, session = cost['breakdown']['turn'], cost['breakdown']['session']
        self.assertEqual([(v['tokens'], v['amount']) for v in turn['categories']],
                         [(500_000,'¥56.00'), (500_000,'¥2.80'), (100_000,'¥56.00')])
        self.assertEqual([(v['tokens'], v['amount']) for v in session['categories']],
                         [(1_000_000,'¥84.00'), (1_000_000,'¥4.20'), (200_000,'¥84.00')])
        self.assertEqual(session['speeds'], [dict(tier='fast', multiplier='2', records=1, surcharge='¥57.40')])
        self.assertEqual(turn['speeds'], session['speeds'])
        self.assertEqual([(g['effort'], g['reasoning_tokens'], g['reasoning_cost']) for g in session['efforts']],
                         [('high', 50_000, '¥28.00'), ('max', 50_000, '¥14.00')])

    def test_effort_only_change_preserves_speed_and_mixed_turn_does_not_attribute_duration(self):
        self.record('event_msg', dict(type='thread_settings_applied', thread_settings=dict(model='gpt-a',service_tier='priority')), 2)
        self.request('a', 'max', 3)
        self.record('event_msg', dict(type='thread_settings_applied', thread_settings=dict(reasoning_effort='high')), 4)
        self.request('a', 'high', 5)
        self.request('a', 'low', 6, reasoning={'effort':'low'})
        self.record('event_msg', dict(type='task_complete', turn_id='a', duration_ms=7000), 7)
        cost = estimate(self.tail, state())
        self.assertEqual(cost['session'], '¥344.40')
        detail = cost['breakdown']['session']
        self.assertEqual(detail['speeds'][0]['records'], 3)
        self.assertEqual({g['effort'] for g in detail['efforts']}, {'max','high','low'})
        self.assertTrue(all(g['timed_turns'] == 0 and g['tokens_per_second'] is None for g in detail['efforts']))
        self.record('event_msg', dict(type='task_started', turn_id='b'), 8)
        self.request('b', 'high-b', 9)
        self.record('event_msg', dict(type='task_complete', turn_id='b', duration_ms=2000), 10)
        self.record('event_msg', dict(type='task_started', turn_id='c'), 11)
        self.request('c', 'high-c', 12)
        self.record('event_msg', dict(type='task_complete', turn_id='c', duration_ms=8000), 19)
        high = next(g for g in estimate(self.tail, state())['breakdown']['session']['efforts'] if g['effort']=='high')
        self.assertEqual((high['timed_turns'], high['duration_ms'], high['tokens_per_second']), (2, 10_000, 20_000))

    def test_reasoning_missing_zero_and_enrichment_are_distinct(self):
        self.first.pop('reasoning_output_tokens')
        self.request('a', 'unknown', 2)
        def group():
            return estimate(self.tail, state())['breakdown']['turn']['efforts'][0]
        self.assertIsNone(group()['reasoning_tokens'])
        self.first['reasoning_output_tokens'] = 0
        self.request('a', 'zero', 3)
        self.assertEqual((group()['reasoning_tokens'], group()['measured']), (0, 1))
        self.first['reasoning_output_tokens'] = 100
        self.request('a', 'unknown', 2)
        self.assertEqual((group()['reasoning_tokens'], group()['measured'], group()['records']), (100, 2, 2))
        self.assertEqual(self.tail.rejected_records, 0)
        self.assertEqual(estimate(self.tail, state())['turn'], '¥114.80')

    def test_breakdown_keeps_tokens_with_missing_prices_fx_and_mixed_ultrafast_multipliers(self):
        def request(year, rid):
            self.tail.consume(dict(type='token_usage_record', timestamp=f'{year}-05-01T00:00:00Z',
                                   payload=dict(turn_id='a', response_id=rid, model='gpt-a', speed='ultrafast', usage=self.first)))
        request(2026, 'promo')
        request(2027, 'regular')
        self.request('a', 'unknown-model', 3, model='unpriced', service_tier='future-speed')
        cost = estimate(self.tail, state())
        detail = cost['breakdown']['session']
        discounts = [(g['multiplier'],g['surcharge']) for g in detail['speeds'] if g['tier']=='ultrafast']
        self.assertEqual(discounts, [('3','¥114.80'), ('6','¥287.00')])
        self.assertEqual(detail['categories'][0], dict(tokens=1_500_000, amount='¥252.00（部分）'))
        self.assertTrue(cost['unpriced'])
        nofx, _ = state()
        del nofx['fx']
        detail = estimate(self.tail, (nofx,set()))['breakdown']['session']
        self.assertEqual(detail['categories'][0]['amount'], '待汇率')
        self.assertEqual([g['surcharge'] for g in detail['speeds'] if g['tier']=='ultrafast'], ['待汇率','待汇率'])

    def test_legacy_cumulative_reasoning_uses_only_observed_deltas(self):
        first = usage(100, 50, 10)
        del first['reasoning_output_tokens']
        total = usage(200, 100, 20)
        # The last request accounted for 2 of the 10 reasoning tokens in the newer cumulative snapshot.
        last = dict(usage(100, 50, 10), reasoning_output_tokens=2)
        for at, cumulative, sample in [(2, first, first), (3, total, last)]:
            self.record('event_msg', dict(type='token_count', info=dict(total_token_usage=cumulative, last_token_usage=sample)), at)
        detail = estimate(self.tail, state())['breakdown']['session']
        self.assertEqual(detail['categories'][2]['tokens'], 20)
        group = detail['efforts'][0]
        self.assertEqual((group['reasoning_tokens'], group['measured'], group['records']), (2, 1, 2))


class PublicRateTests(unittest.TestCase):
    def test_uses_codex_section_and_rejects_new_unrecognized_units(self):
        self.assertEqual(parse_prices(card(ROW_B))['models']['gpt-a'], ['8','0.40','40'])
        with self.assertRaises(ValueError):
            parse_prices(card().replace('Per 1 million', 'per 1000'))
        with self.assertRaises(ValueError):
            parse_prices(card().replace('ChatGPT Work and Codex models', 'Other models'))

    def test_promotional_rate_changes_at_pacific_midnight_and_excludes_included_usage(self):
        data, _ = state()
        tokens = (1_000_000, 0, 0)
        self.assertEqual(price_sample(tokens, 'gpt-a', 'fast', None, data), Decimal(16))
        self.assertEqual(price_sample(tokens, 'gpt-a', 'ultrafast', 1803887999, data), Decimal(24))
        self.assertEqual(price_sample(tokens, 'gpt-a', 'ultrafast', 1803888000, data), Decimal(48))
        self.assertIsNone(price_sample(tokens, 'gpt-a', 'ultrafast', None, data))
        self.assertIsNone(price_sample(tokens, 'gpt-a', 'future-speed', 1, data))

    def test_async_refresh_model_change_repricing_and_independent_offline_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            docs = {RATE_URL: card(), SPEED_URL: SPEEDS, FX_URL: FX}
            calls = []
            def fetch(url):
                calls.append(url)
                if url not in docs:
                    raise OSError('offline')
                return docs[url]
            catalog = PriceCatalog(folder, fetch)
            # Execute the worker synchronously to check scheduling without wall clock sleeps.
            with patch('pricing.threading.Thread') as worker:
                worker.side_effect = lambda target, args, daemon: type('Worker', (), {'start': lambda self: target(*args)})()
                catalog.refresh({'gpt-a'}, 'gpt-a', 100000)
                self.assertEqual(set(calls), set(docs))
                calls.clear()
                catalog.refresh({'gpt-a'}, 'gpt-a', 100100)
                self.assertEqual(calls, [])
                docs[RATE_URL] = card(ROW_B).replace('$8</td>', '$4</td>')
                catalog.refresh({'gpt-a','gpt-b'}, 'gpt-b', 100200)
                self.assertEqual(calls, [RATE_URL, SPEED_URL])
                self.assertEqual(catalog.state[0]['prices']['data']['models']['gpt-a'][0], '4')
                calls.clear()
                del docs[RATE_URL]
                catalog.refresh({'gpt-a','gpt-b'}, 'gpt-a', 200000)
                self.assertIn('prices', catalog.state[1])
                self.assertNotIn('fx', catalog.state[1])
                self.assertEqual(catalog.state[0]['prices']['checked'], 100200)
                self.assertEqual(catalog.state[0]['fx']['checked'], 200000)
                calls.clear()
                catalog.refresh({'gpt-a'}, 'gpt-a', 200100)
                self.assertEqual(calls, [])
                loaded = PriceCatalog(folder)
                self.assertEqual(loaded.state[0], catalog.state[0])
                self.assertEqual(loaded.state[0]['fx']['data']['date'], '2026-11-27')
