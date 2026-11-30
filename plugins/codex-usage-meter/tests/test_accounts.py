from datetime import datetime,timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from accounts import AccountBoundary,read_local_limits,snapshot
from meter import read_official

RAW=dict(limit_id='codex',primary=dict(used_percent=20,window_minutes=300,resets_at=10000),secondary=dict(used_percent=30,window_minutes=10080,resets_at=20000))
class AccountTests(unittest.TestCase):
    def test_detail_panel_can_show_a_dated_reading_only_for_unexpired_windows_of_this_login(self):
        recent = snapshot(RAW, 9999, 0, 10001, allow_last_observation=True)
        self.assertEqual([w['window_minutes'] for w in recent['limits'][0]['windows']], [10080])
        older = snapshot(RAW, 9999, 0, 11000, allow_last_observation=True)
        self.assertEqual(older['observed_at'], recent['observed_at'])
        self.assertIsNone(snapshot(RAW, 9999, 0, 20000, allow_last_observation=True))
        self.assertIsNone(snapshot(RAW, 9999, 10000, 11000, allow_last_observation=True))
        undated = dict(primary=dict(used_percent=20, window_minutes=300))
        self.assertIsNone(snapshot(undated, 1000, 0, 2000, allow_last_observation=True))
    def test_credential_change_invalidation_without_reading_auth_contents(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'auth.json';p.write_text('fake A');b=AccountBoundary(d)
            with patch.object(Path,'open',side_effect=AssertionError('credentials must never be opened')):
                self.assertFalse(b.poll(100))
            p.write_text('fake account B longer')
            with patch.object(Path,'open',side_effect=AssertionError('credentials must never be opened')):
                self.assertTrue(b.poll(200));self.assertEqual(b.generation,1)
            self.assertIsNone(snapshot(RAW,100,b.not_before,300))
    def test_signed_out_and_stale_reset_unknown_not_zero(self):
        with tempfile.TemporaryDirectory() as d:
            b=AccountBoundary(d);self.assertIsNone(snapshot(RAW,100,b.not_before,200))
        self.assertIsNone(snapshot(RAW,100,0,800))
        self.assertIsNone(snapshot(RAW,9999,0,10001))
        self.assertIsNone(snapshot(RAW,200,300,400))
    def test_valid_snapshot_is_labeled_and_subsets_unchanged(self):
        r=snapshot(RAW,100,50,200)
        self.assertFalse(r['live']);self.assertEqual(r['limits'][0]['windows'][0]['remaining_percent'],80)
        self.assertIsNone(r['usage'])
    def test_rate_limit_percent_invalid_not_clamped(self):
        raw=dict(primary=dict(used_percent=120,window_minutes=300))
        self.assertIsNone(snapshot(raw,100,0,101))
    def test_offline_account_tool_never_spawns_server_or_binds_socket(self):
        import os,time
        with tempfile.TemporaryDirectory() as d:
            home=Path(d);(home/'auth.json').write_text('fake');now=time.time()
            os.utime(home/'auth.json',(now-100,now-100))
            folder=home/'sessions';folder.mkdir()
            raw=dict(primary=dict(used_percent=45,window_minutes=300,resets_at=now+1000))
            event=dict(type='event_msg',timestamp=datetime.fromtimestamp(now-10,timezone.utc).isoformat(),payload=dict(type='token_count',rate_limits=raw))
            (folder/'a.jsonl').write_text(json.dumps(event)+'\n',encoding='utf-8')
            with patch('subprocess.Popen',side_effect=AssertionError('no subprocess')),patch('socket.socket',side_effect=AssertionError('no sockets')):
                r=read_official(home)
            self.assertFalse(r['live']);self.assertEqual(r['limits'][0]['windows'][0]['remaining_percent'],55)
            os.utime(home/'auth.json',(now+1,now+1))
            self.assertIsNone(read_local_limits(home,now+2)['limits'])

if __name__=='__main__':unittest.main()
