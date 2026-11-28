from datetime import datetime,timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from telemetry import SessionTelemetry,usage

def obj(typ,p,second=0):return dict(type=typ,payload=p,timestamp=f'2026-10-24T00:00:{second:02}Z')
def amount(i=100,o=20,c=50,r=5):return dict(input_tokens=i,output_tokens=o,cached_input_tokens=c,reasoning_output_tokens=r,total_tokens=i+o)
def start(turn='t1',s=0):return obj('event_msg',dict(type='task_started',turn_id=turn),s)
def raw(rid='r1',turn='t1',thread='s1',s=1,a=None):return obj('token_usage_record',dict(thread_id=thread,turn_id=turn,response_id=rid,usage=a or amount()),s)
def snap(a=None,s=2):return obj('event_msg',dict(type='token_count',info=dict(total_token_usage=a or amount(),last_token_usage=amount())),s)
def end(turn='t1',ms=10000,s=10,error=None):return obj('event_msg',dict(type='task_complete',turn_id=turn,duration_ms=ms,error=error),s)

class TelemetryTests(unittest.TestCase):
    def setUp(self):self.t=SessionTelemetry(Path('unused'),'s1')
    def test_new_turn_has_unknown_output_until_its_own_record_including_zero(self):
        for record in (start(),raw(),snap(),end(),start('t2',11)):self.t.consume(record)
        self.assertIsNotNone(self.t.totals)
        self.assertIsNone(self.t.observed_output)
        self.t.consume(raw('r2','t2',s=12,a=amount(o=0,r=0)))
        self.assertEqual(self.t.observed_output,0)
    def test_native_snapshot_is_not_sum(self):
        self.t.consume(start());self.t.consume(raw());self.t.consume(snap());self.t.consume(snap(amount(200,40),3))
        self.assertEqual(self.t.totals['total_tokens'],240)
        self.assertEqual(self.t.outputs,20)
    def test_duplicate_and_foreign_response_ignored(self):
        for row in [start(),raw(),raw(),raw('foreign',thread='s2')]:self.t.consume(row)
        self.assertEqual(self.t.outputs,20)
    def test_mirror_notification_not_added_to_request(self):
        for row in [start(),raw(),snap(),snap(s=3)]:self.t.consume(row)
        self.assertEqual(self.t.outputs,20);self.assertEqual(self.t.reasoning,5)
    def test_legacy_unchanged_snapshot(self):
        for row in [start(),snap(),snap(s=3),snap(amount(200,40),4)]:self.t.consume(row)
        self.assertEqual(self.t.outputs,40)
    def test_official_duration_includes_wait_and_no_fake_generation_rate(self):
        for row in [start(),raw(a=amount(100,100)),end(ms=20000)]:self.t.consume(row)
        perf=self.t.performance();self.assertEqual(perf['tokens_per_second'],5)
        self.assertEqual(perf['kind'],'completed_turn');self.assertIsNone(perf['generation_tokens_per_second'])
    def test_running_value_is_explicit_lower_bound(self):
        for row in [start(),raw(a=amount(100,80))]:self.t.consume(row)
        now=datetime(2026,10,24,tzinfo=timezone.utc).timestamp()+20
        perf=self.t.performance(now);self.assertEqual(perf['tokens_per_second'],4)
        self.assertEqual(perf['kind'],'recorded_lower_bound')
    def test_missing_duration_not_guessed(self):
        for row in [start(),raw(),end(ms=None)]:self.t.consume(row)
        self.assertIsNone(self.t.performance()['tokens_per_second'])
    def test_failed_current_turn_does_not_show_previous_rate(self):
        for row in [start(),raw(),end(),start('t2',11),raw('r2','t2',s=12),end('t2',s=15,error={'message':'failed'})]:self.t.consume(row)
        perf=self.t.performance();self.assertEqual(perf['turn_id'],'t2')
        self.assertIsNone(perf['tokens_per_second'])
    def test_invalid_request_invalidates_completed_sample(self):
        invalid=raw('invalid',a=amount(c=101))
        for row in [start(),raw(),invalid,end()]:self.t.consume(row)
        self.assertEqual(self.t.outputs,20)
        self.assertIsNone(self.t.performance()['tokens_per_second'])
    def test_error_or_missing_usage_rejects_sample(self):
        for row in [start(),raw(),end(error={'message':'failed'})]:self.t.consume(row)
        self.assertIsNone(self.t.performance()['tokens_per_second'])
        clean=SessionTelemetry(Path('unused'),'s1')
        clean.consume(start());clean.consume(end())
        self.assertIsNone(clean.performance()['tokens_per_second'])
    def test_turn_boundary_no_output_leak(self):
        for row in [start(),raw(),end(),start('t2',11),raw('r2','t2',s=12,a=amount(100,50))]:self.t.consume(row)
        self.assertEqual(self.t.outputs,50);self.assertEqual(self.t.turn_usage('t1')['output_tokens'],20)
    def test_conflicting_duplicate_invalidates_performance(self):
        for row in [start(),raw(),raw(a=amount(100,21)),end()]:self.t.consume(row)
        # Rejected conflicting usage never inflates the count.
        self.assertEqual(self.t.outputs,20);self.assertEqual(self.t.rejected_records,1)
        self.assertIsNone(self.t.performance()['tokens_per_second'])
    def test_malformed_counts_not_silently_clamped(self):
        self.assertIsNone(usage(amount(c=101)));self.assertIsNone(usage(amount(o=True)))
    def test_incomplete_ledger_reconciles_display_but_rejects_completed_speed(self):
        self.t.consume(start())
        record=raw();record['payload']['turn_token_usage']=amount(300,60)
        self.t.consume(record);self.t.consume(end())
        self.assertEqual(self.t.outputs,60)
        self.assertIsNone(self.t.performance()['tokens_per_second'])
    def test_multi_file_merge_header_identity_partial_and_dedup(self):
        with tempfile.TemporaryDirectory() as folder:
            a=Path(folder)/'a.jsonl';b=Path(folder)/'b.jsonl'
            def write(p,rows):p.write_text(''.join(json.dumps(r)+'\n' for r in rows),encoding='utf-8')
            header=obj('session_meta',dict(id='s1'))
            write(a,[header,start(),raw(),snap()]);write(b,[header,start(),raw(),raw('r2',s=5),snap(amount(200,40),6),end()])
            t=SessionTelemetry([a,b],'s1').poll()
            self.assertEqual(t.outputs,40);self.assertEqual(t.totals['total_tokens'],240)
            t.poll();self.assertEqual(t.outputs,40)
            line=(json.dumps(raw('r3',s=15))+'\n').encode()
            with b.open('ab') as f:f.write(line[:10])
            t.poll();self.assertEqual(t.outputs,40)
            with b.open('ab') as f:f.write(line[10:])
            t.poll();self.assertEqual(t.outputs,60)
    def test_fork_replayed_prefix_not_charged(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'fork.jsonl'
            rows=[obj('session_meta',dict(id='s1',forked_from_id='parent'),10),start(s=1),raw(s=2),start('own',11),raw('own','own',s=12)]
            p.write_text(''.join(json.dumps(r)+'\n' for r in rows),encoding='utf-8')
            t=SessionTelemetry(p,'s1').poll();self.assertEqual(t.outputs,20);self.assertEqual(len(t.requests),1)

class RecentAverageTests(unittest.TestCase):
    def setUp(self):self.t=SessionTelemetry(Path('unused'),'s1')
    def add(self,turn,s,finish,ms,output,error=None):
        for record in (start(turn,s),raw('r-'+turn,turn,s=s+1,a=amount(o=output,r=0)),end(turn,ms,finish,error)):
            self.t.consume(record)
    def test_weighted_by_duration_not_arithmetic_mean_of_rates(self):
        self.add('a',0,10,10000,100);self.add('b',11,41,30000,900)
        result=self.t.recent_average()
        self.assertEqual(result['tokens_per_second'],25)
        self.assertEqual(result['output_tokens'],1000);self.assertEqual(result['duration_ms'],40000)
        self.assertEqual(result['turn_ids'],['a','b']);self.assertIsNone(result['generation_tokens_per_second'])
    def test_current_active_turn_not_in_average_and_not_mutated(self):
        self.add('a',0,10,10000,100);self.add('b',11,41,30000,900)
        self.t.consume(start('running',42));self.t.consume(raw('r-running','running',s=43))
        self.assertEqual(self.t.recent_average()['tokens_per_second'],25)
        self.assertTrue(self.t.active);self.assertEqual(self.t.turn,'running')
    def test_new_completion_rolls_window_and_duplicates_do_not_add_turn(self):
        self.add('a',0,10,10000,100);self.add('b',11,41,30000,900);self.add('c',42,54,10000,20)
        self.t.consume(raw('r-c','c',s=43,a=amount(o=20,r=0)));self.t.consume(end('c',10000,54))
        result=self.t.recent_average();self.assertEqual(result['turn_ids'],['b','c'])
        self.assertEqual(result['tokens_per_second'],23)
    def test_fewer_than_two_turns_never_masquerades_as_two_turn_average(self):
        self.assertIsNone(self.t.recent_average()['tokens_per_second'])
        self.add('a',0,10,10000,100)
        result=self.t.recent_average();self.assertEqual(result['completed_turns'],1)
        self.assertEqual(result['reason'],'insufficient_turns');self.assertIsNone(result['tokens_per_second'])
    def test_failed_or_missing_duration_does_not_backfill_older_good_turn(self):
        for failure in ('error','duration'):
            self.setUp();self.add('a',0,10,10000,100);self.add('b',11,21,10000,100)
            self.add('c',22,32,None if failure=='duration' else 10000,20,{'message':'failed'} if failure=='error' else None)
            result=self.t.recent_average();self.assertEqual(result['turn_ids'],['b','c'])
            self.assertIsNone(result['tokens_per_second']);self.assertEqual(result['invalid_turn_ids'],['c'])
    def test_foreign_usage_and_late_out_of_boundary_usage_are_rejected(self):
        self.add('a',0,10,10000,100);self.add('b',11,21,10000,100)
        self.t.consume(raw('foreign','b',thread='other',s=15,a=amount(o=1000,r=0)))
        self.assertEqual(self.t.recent_average()['tokens_per_second'],10)
        self.t.consume(raw('late','b',s=30))
        self.assertIsNone(self.t.recent_average()['tokens_per_second'])
    def test_completion_time_order_and_zero_output_are_supported(self):
        self.add('later',20,30,10000,0);self.add('earlier',0,10,10000,0)
        result=self.t.recent_average();self.assertEqual(result['turn_ids'],['earlier','later'])
        self.assertEqual(result['tokens_per_second'],0)
    def test_conflicting_usage_invalidates_average_without_inflating_count(self):
        self.add('a',0,10,10000,100);self.add('b',11,21,10000,100)
        self.t.consume(raw('r-b','b',s=12,a=amount(o=200,r=0)))
        self.assertIsNone(self.t.recent_average()['tokens_per_second'])
        self.assertEqual(self.t.turn_usage('b')['output_tokens'],100)

if __name__=='__main__':unittest.main()
