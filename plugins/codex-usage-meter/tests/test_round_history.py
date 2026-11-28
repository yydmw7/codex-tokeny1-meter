from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from costs import estimate
from hud_model import cost_detail_layout
from round_history import QUESTION_PAGE, RoundBrowser
from telemetry import SessionTelemetry
from test_costs import state, usage


class TurnLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tail = SessionTelemetry('unused', 'chat')

    def record(self, kind, when, p, turn=None):
        self.tail.consume(dict(type=kind, payload=p, timestamp=f'2026-11-27T10:00:{when:02}Z'), turn)

    def test_questions_are_scoped_deduplicated_and_cleaned_from_desktop_and_legacy_records(self):
        self.record('event_msg', 0, dict(type='task_started', turn_id='a'))
        wrapper = '# Files mentioned by the user:\n\n## sample.png\n\n## My request:\n第一问'
        self.record('response_item', 1, dict(role='user', content=[dict(type='input_text', text=wrapper),
                    dict(type='input_text', text='<image name="sample">'), dict(type='input_image'),
                    dict(type='input_text', text='</image>')]), 'a')
        self.record('event_msg', 1, dict(type='item_completed', turn_id='a', item=dict(type='UserMessage',
                    content=[dict(type='text', text=wrapper), dict(type='local_image')])))
        self.record('event_msg', 5, dict(type='task_started', turn_id='b'))
        reply = '<send_user_message_question_reply>\n[{"question":"选哪个","answer":"按人民币"}]\n</send_user_message_question_reply>'
        self.record('response_item', 4, dict(role='user', content=[dict(type='text', text=reply)],
                    internal_chat_message_metadata_passthrough=dict(turn_id='a',content_item_kinds=['user.text'])), 'b')
        self.record('event_msg', 6, dict(type='user_message', message='第二问'), 'b')
        self.record('response_item', 7, dict(role='user', content=[dict(type='text', text='<environment_context>local path')]), 'b')
        self.record('event_msg', 8, dict(type='item_completed', thread_id='other', turn_id='b',
                    item=dict(type='UserMessage', content=[dict(type='text', text='别的对话')])))
        self.record('event_msg', 9, dict(type='task_complete', turn_id='b'))
        self.record('event_msg', 10, dict(type='user_message', message='缺少归属的新消息'), 'b')
        self.record('event_msg', 11, dict(type='user_message', turn_id='c', message='', images=['test']))
        rows = estimate(self.tail, state())['rounds']
        self.assertEqual([(r['id'], r['question']) for r in rows], [('a','第一问 · 按人民币'), ('b','第二问'), ('c','已发送附件')])
        self.assertEqual([r['number'] for r in rows], [1, 2, 3])

    def test_each_round_prices_unique_requests_at_their_actual_settings(self):
        self.record('event_msg', 0, dict(type='task_started', turn_id='a'))
        self.record('turn_context', 1, dict(turn_id='a', model='gpt-a', effort='max', service_tier='default'))
        self.record('token_usage_record', 2, dict(turn_id='a', response_id='first', usage=usage()))
        self.record('event_msg', 3, dict(type='task_started', turn_id='b'))
        self.record('turn_context', 4, dict(turn_id='b', model='gpt-a', effort='high', service_tier='priority'))
        fast = dict(turn_id='b', response_id='fast', usage=usage())
        for _ in range(2):
            self.record('token_usage_record', 5, fast)
        self.record('token_usage_record', 6, dict(turn_id='b', response_id='slow', usage=usage(),
                    reasoning_effort='low', service_tier='standard'))
        cost = estimate(self.tail, state())
        first, second = cost['rounds']
        self.assertEqual((first['amount'], second['amount'], cost['session']), ('¥57.40','¥172.20','¥229.60'))
        self.assertEqual(first['speeds'], [('standard','1')])
        self.assertEqual(second['speeds'], [('fast','2'), ('standard','1')])
        self.assertEqual(second['efforts'], ['high','low'])
        self.assertEqual(second['premiums'], [dict(tier='fast', multiplier='2', records=1, surcharge='¥57.40')])
        self.assertEqual(second['categories'], cost['breakdown']['turn']['categories'])
        self.assertEqual([c['amount'] for c in second['categories']], ['¥84.00','¥4.20','¥84.00'])
        self.assertEqual([a['tokens']+b['tokens'] for a,b in zip(first['categories'],second['categories'])],
                         [c['tokens'] for c in cost['breakdown']['session']['categories']])

    def test_unknown_and_partial_usage_remain_visible_without_inventing_a_turn_or_price(self):
        self.record('token_usage_record', 1, dict(response_id='orphan', usage=usage(), model='unpublished'))
        self.record('event_msg', 2, dict(type='task_started', turn_id='real'))
        self.record('turn_context', 3, dict(model='gpt-a', turn_id='real', effort='max', service_tier='priority'))
        cost = estimate(self.tail, state())
        unknown, empty = cost['rounds']
        self.assertEqual((cost['round_count'], unknown['number'], unknown['question']), (1, None, ''))
        self.assertEqual((unknown['amount'], unknown['speeds']), ('待定价', [('', '1')]))
        self.assertEqual((empty['amount'], empty['speeds'], empty['efforts']), ('—', [('fast','2')], ['max']))
        self.assertTrue(all(v['tokens'] is None for v in empty['categories']))
        self.record('token_usage_record', 4, dict(turn_id='real', response_id='partial', usage=usage(),
                    thread_token_usage=usage(4_000_000,2_000_000,400_000),turn_token_usage=usage(3_000_000,1_500_000,300_000)))
        cost = estimate(self.tail, state())
        self.assertIn('部分', cost['rounds'][-1]['amount'])
        self.assertIn('部分', cost['rounds'][-1]['categories'][0]['amount'])


class RoundNavigationTests(unittest.TestCase):
    def test_history_anchor_and_full_question_survive_refresh_and_paging(self):
        category = [dict(tokens=100,amount='¥1.00') for _ in range(3)]
        rows = [dict(id=str(i), number=i, amount='¥3.00', question='问' * 360+str(i),
                     speeds=[('standard','1')], efforts=['max'], categories=category) for i in range(1,9)]
        browser = RoundBrowser()
        cost = dict(rounds=rows)
        measure = lambda text, width: 14
        def layout():
            return cost_detail_layout(cost,'session',300,measure,browser)
        self.assertIn('按轮次查看',layout().round_cells[0].text)
        browser.navigate('open',rows)
        browser.navigate('older',rows)
        browser.navigate('pick-4',rows)
        self.assertEqual(browser.selected, '4')
        pieces = []
        for _ in range(3):
            sheet = layout()
            pieces.append(next(c.text for c in sheet.round_cells if c.text.startswith('问')))
            self.assertEqual(sheet.rows[1][0],('普通输入','100','¥1.00'))
            self.assertLessEqual(len(pieces[-1]), QUESTION_PAGE)
            browser.navigate('text-next',rows)
        self.assertEqual(''.join(pieces), rows[3]['question'])
        rows.append(dict(rows[-1], id='9', number=9))
        browser.navigate('list',rows)
        visible = {c.action for c in layout().round_cells if c.action.startswith('cost-round-pick')}
        self.assertEqual(visible,{'cost-round-pick-3','cost-round-pick-4','cost-round-pick-5'})
        browser.navigate('pick-9',rows)
        self.assertIsNone(browser.selected)
        browser.navigate('newer',rows)
        browser.navigate('newer',rows)
        self.assertEqual(browser.page_end(rows),9)
        browser.navigate('summary',rows)
        self.assertFalse(browser.opened)
