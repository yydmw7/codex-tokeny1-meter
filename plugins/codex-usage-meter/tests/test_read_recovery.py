import json
from pathlib import Path
import sys,tempfile,time,unittest,queue,threading
from unittest.mock import Mock
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from telemetry import SessionTelemetry
from widget import Widget
from test_telemetry import start,raw

class ReadRecoveryTests(unittest.TestCase):
    def test_only_unobserved_missing_foreign_mirror_is_retired(self):
        with tempfile.TemporaryDirectory() as folder:
            session='00000001-0000-7000-8000-000000000001'
            foreign='00000002-0000-7000-8000-000000000002'
            home=Path(folder);own=home/f'rollout-recent-{session}.jsonl';own.touch()
            mirror=home/f'rollout-earlier-{foreign}.jsonl'
            t=SessionTelemetry([own,mirror],session).poll()
            self.assertEqual(t.paths,[own]);self.assertIsNone(t.read_warning)
            mirror.touch();t.paths.append(mirror);t.poll()
            mirror.unlink();t.poll()
            self.assertIsNotNone(t.read_warning)

    def test_missing_source_fails_then_recovers(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'log.jsonl';t=SessionTelemetry(p,'s1')
            with self.assertRaises(FileNotFoundError):t.poll()
            p.write_text('\n'.join(map(json.dumps,[start(),raw()]))+'\n')
            t.poll();self.assertEqual(t.outputs,20)
    def test_bad_shapes_do_not_block_valid_following_records(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'log.jsonl'
            rows=[start(),dict(type='event_msg',payload=['bad']),raw()]
            p.write_text('\n'.join(map(json.dumps,rows))+'\n')
            t=SessionTelemetry(p,'s1').poll()
            self.assertEqual(t.outputs,20);self.assertIsNotNone(t.read_warning)
            t.poll();self.assertIsNotNone(t.read_warning)
    def widget(self):
        w=Widget.__new__(Widget);w.error=None;w.notice=None;w.loading=True
        w.loading_since=time.monotonic()-20;w.route_status='识别中';w.tail=None;w.rate=None
        return w
    def test_timeout_and_minimal_message(self):
        w=self.widget();self.assertIn('超时',w.read_message())
        w.error='日志读取失败';self.assertIn('重试',w.read_message())
    def test_waiting_usage_is_not_reported_as_zero_rate(self):
        w=self.widget();w.loading=False;w.tail=Mock(active=True,read_warning=None)
        self.assertIn('落盘',w.read_message());self.assertIsNone(w.rate)
    def test_manual_retry_discards_cached_reader(self):
        w=self.widget();w.thread='s1';w.tails={'s1':object()};w.follow=True
        w.bind=Mock();w.retry_read()
        self.assertNotIn('s1',w.tails);w.bind.assert_called_once_with('s1',manual=False)
    def test_catalog_adds_new_file_to_existing_reader(self):
        w=self.widget();w.q=queue.Queue();w.sessions=[];w.thread='s1';w.read_locks={}
        w.tail=Mock(paths=[Path('old')]);w.draw=Mock();w.root=Mock()
        w.q.put(('catalog',[dict(id='s1',files=['old','new'])]));w.pump()
        self.assertEqual(w.tail.paths,[Path('old'),Path('new')])
    def test_callback_failure_reschedules_timer_and_exposes_error(self):
        w=self.widget();w.closed=False;w.root=Mock();w.draw=Mock()
        def poll_logs():raise ValueError('not shown')
        w.poll_logs=Mock()
        try:poll_logs()
        except ValueError as exc:w.callback_error(type(exc),exc,exc.__traceback__)
        self.assertIn('ValueError',w.notice);w.root.after.assert_called_once_with(1000,w.poll_logs)

if __name__=='__main__':unittest.main()
