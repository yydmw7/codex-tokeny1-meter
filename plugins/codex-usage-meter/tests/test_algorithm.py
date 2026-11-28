import json,os,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from telemetry import SessionTelemetry
from rate_filter import StableRate
from test_telemetry import start,raw,snap,end,amount,obj

class AlgorithmTests(unittest.TestCase):
    def setUp(self):self.t=SessionTelemetry('unused','s1')
    def feed(self,*rows):
        for r in rows:self.t.consume(r)
    def test_coalesced_legacy_counts_full_cumulative_delta(self):
        self.feed(start(),snap(amount(100,20),2),snap(amount(400,80),5),end())
        self.assertEqual(self.t.outputs,80)
        self.assertEqual(self.t.performance()['tokens_per_second'],8)
    def test_partial_first_snapshot_does_not_claim_complete_calibrated_rate(self):
        self.feed(start(),snap(amount(1000,200)),end())
        self.assertEqual(self.t.outputs,20);self.assertIsNone(self.t.performance()['tokens_per_second'])
    def test_reset_then_return_to_previous_counter_is_not_lost_as_duplicate(self):
        reset=snap(amount(10,5,c=0,r=0),2);reset['payload']['info']['last_token_usage']=amount(10,5,c=0,r=0)
        self.feed(start(),snap(amount(100,20),1),reset,snap(amount(100,20),3),end())
        self.assertEqual(self.t.outputs,40);self.assertIsNone(self.t.performance()['tokens_per_second'])
    def test_old_mirror_never_inflates_newer_native_delta(self):
        self.feed(start(),snap(amount(100,20),2),snap(amount(200,40),5),snap(amount(150,30),3),end())
        self.assertEqual(self.t.outputs,40);self.assertEqual(self.t.totals['output_tokens'],40)
    def test_same_response_id_in_two_turns_is_not_a_cross_turn_duplicate(self):
        self.feed(start(),raw(),end(),start('t2',11),raw(turn='t2',s=12),end('t2',s=21))
        self.assertEqual(self.t.recent_average()['output_tokens'],40)
    def test_duplicate_request_metadata_can_expose_missing_usage_without_recharging(self):
        self.feed(start(),raw(),end());self.assertEqual(self.t.performance()['tokens_per_second'],2)
        r=raw(s=5);r['payload']['turn_token_usage']=amount(300,60);self.feed(r)
        self.assertEqual(self.t.outputs,60);self.assertEqual(len(self.t.requests),1)
        self.assertIsNone(self.t.performance()['tokens_per_second'])
    def test_duplicate_end_without_duration_preserves_verified_duration(self):
        self.feed(start(),raw(),end(),end(ms=None))
        self.assertEqual(self.t.performance()['tokens_per_second'],2)
    def test_conflicting_official_durations_are_unknown(self):
        self.feed(start(),raw(),end(),end(ms=20000))
        self.assertIsNone(self.t.performance()['tokens_per_second'])
    def test_wall_clock_change_does_not_create_a_speed_jump(self):
        epoch=1792800000
        with patch('telemetry.time.time',return_value=epoch+2),patch('telemetry.time.monotonic',return_value=100):
            self.feed(start(),raw())
            # start() is 2026-10-24; use its actual parsed start for an exact anchor.
            self.t.turns['t1']['elapsed_anchor']=(2,100)
        with patch('telemetry.time.time',return_value=0),patch('telemetry.time.monotonic',return_value=108):
            self.assertEqual(self.t.performance()['tokens_per_second'],2)
    def test_same_size_rewrite_rebuilds_and_idle_poll_does_not_open_file(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'a.jsonl'
            rows=[obj('session_meta',dict(id='s1')),start(),raw()]
            p.write_text(''.join(json.dumps(r)+'\n' for r in rows))
            t=SessionTelemetry(p,'s1').poll();self.assertEqual(t.outputs,20)
            with patch.object(Path,'open',side_effect=AssertionError('unchanged source reopened')):t.poll()
            stat=p.stat();rows[2]=raw(a=amount(o=80));text=''.join(json.dumps(r)+'\n' for r in rows)
            # Keep byte size unchanged while replacing count values.
            old=p.read_text();text=old.replace('"output_tokens": 20','"output_tokens": 80').replace('"total_tokens": 120','"total_tokens": 180')
            p.write_text(text);os.utime(p,ns=(stat.st_atime_ns,stat.st_mtime_ns+1000000000))
            self.assertEqual(p.stat().st_size,stat.st_size);t.poll();self.assertEqual(t.outputs,80)
    def test_cached_recent_average_is_invalidated_by_late_conflict_and_is_copy_safe(self):
        self.feed(start(),raw(),end(),start('t2',11),raw('r2','t2',s=12),end('t2',s=21))
        r=self.t.recent_average();r['turn_ids'].clear()
        self.assertEqual(len(self.t.recent_average()['turn_ids']),2)
        self.feed(raw('r2','t2',s=12,a=amount(o=30)))
        self.assertIsNone(self.t.recent_average()['tokens_per_second'])

class FilterTests(unittest.TestCase):
    def test_provisional_spike_is_smoothed_but_completion_is_exact_immediately(self):
        f=StableRate();self.assertEqual(f.update('a',10,'recorded_lower_bound',0),10)
        value=f.update('a',100,'recorded_lower_bound',1);self.assertTrue(10<value<100)
        self.assertEqual(f.update('a',24,'completed_turn',1.1),24)
    def test_thread_change_unknown_and_same_timestamp_do_not_carry_or_invent_speed(self):
        f=StableRate();f.update('a',100,'recorded_lower_bound',0)
        self.assertEqual(f.update('b',5,'recorded_lower_bound',1),5)
        self.assertEqual(f.update('b',100,'recorded_lower_bound',1),5)
        self.assertIsNone(f.update('b',None,'unavailable',2))
        self.assertIsNone(f.update('b',float('inf'),'recorded_lower_bound',3))

if __name__=='__main__':unittest.main()
