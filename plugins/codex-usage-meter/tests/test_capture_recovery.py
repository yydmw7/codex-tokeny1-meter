"""Collector recovery without desktop reads or subprocess launches."""
import io
import json
from pathlib import Path
import queue
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from widget import Widget


class CaptureRecoveryTests(unittest.TestCase):
    def widget(self):
        w=Widget.__new__(Widget);w.q=queue.Queue();w.closed=False;w.capture=None
        w.capture_stop=Mock();w.capture_stop.is_set.return_value=False
        w.root=Mock();w.draw=Mock();w.accept_frames=Mock()
        w.drag_end=Mock()
        return w

    def test_launch_failures_retry_with_capped_interruptible_backoff(self):
        w=self.widget();w.capture_stop.wait.side_effect=[False]*5+[True]
        with patch('widget.subprocess.Popen',side_effect=OSError('launch failed')) as launch:
            w.capture_loop()
        self.assertEqual(launch.call_count,6)
        self.assertEqual([c.args[0] for c in w.capture_stop.wait.call_args_list],[1,2,4,8,10,10])
        self.assertTrue(all(w.q.get_nowait()[0]=='capture_lost' for _ in range(6)))

    def test_exited_collector_restarts_then_closes_its_pipe(self):
        w=self.widget();w.capture_stop.wait.side_effect=[False,True]
        frame={'frames':[],'targets':0}
        first=Mock(stdout=io.StringIO(''));first.poll.return_value=0
        second=Mock(stdout=io.StringIO(json.dumps(frame)+'\n'));second.poll.return_value=0
        with patch('widget.subprocess.Popen',side_effect=[first,second]) as launch:w.capture_loop()
        self.assertEqual(launch.call_count,2)
        self.assertTrue(first.stdout.closed);self.assertTrue(second.stdout.closed)
        self.assertIsNone(w.capture)
        self.assertEqual([w.q.get_nowait()[0] for _ in range(3)],['capture_lost','frames','capture_lost'])

    def test_pipe_failure_terminates_only_owned_process(self):
        w=self.widget();w.capture_stop.wait.return_value=True
        pipe=Mock();pipe.__iter__=Mock(side_effect=UnicodeError('decode'))
        child=Mock(stdout=pipe);child.poll.return_value=None
        with patch('widget.subprocess.Popen',return_value=child):w.capture_loop()
        child.terminate.assert_called_once();child.wait.assert_called_once_with(timeout=1)
        pipe.close.assert_called_once()

    def test_stop_during_backoff_does_not_launch_again(self):
        w=self.widget();w.capture_stop.wait.return_value=True
        with patch('widget.subprocess.Popen',side_effect=OSError()) as launch:w.capture_loop()
        launch.assert_called_once()

    def test_capture_loss_hides_old_view_without_discarding_counts(self):
        w=self.widget();w.tail=object();tail=w.tail;w.total=345;w.rate=12
        w.loading=False;w.visible=True;w.app_active=True;w.confirmed_thread='old'
        w.on_capture_lost('reconnecting')
        self.assertTrue(w.loading);self.assertFalse(w.visible);self.assertFalse(w.app_active)
        self.assertIsNone(w.confirmed_thread);self.assertIs(w.tail,tail);self.assertEqual(w.total,345)
        w.root.withdraw.assert_called_once()

    def test_loss_discards_queued_old_frame_but_accepts_new_frame_after_loss(self):
        w=self.widget();w.on_capture_lost=Mock()
        w.q.put(('frames',{'old':True}));w.q.put(('capture_lost','lost'));w.pump()
        w.accept_frames.assert_not_called();w.on_capture_lost.assert_called_once_with('lost')
        w.q.put(('capture_lost','lost'));w.q.put(('frames',{'new':True}));w.pump()
        w.accept_frames.assert_called_once_with({'new':True})

    def test_manual_binding_recovers_display_after_fresh_foreground_frame(self):
        w=self.widget();w.accept_frames=Widget.accept_frames.__get__(w)
        w.host={'hwnd':99};w.follow=False;w.loading=True;w.tail=object();w.error=None
        w.position=Mock();w.visible=False;w._ui_show=Mock()
        w.thread='a';w.reconnecting_thread=None;w.history=[];w.last_render=None
        w.draw=Widget.draw.__get__(w);w._draw_stats=Mock()
        w.hud_snapshot=lambda:dict(composer=('1 tok/s',''))
        w.accept_frames({'frames':[{'is_codex':True,'hwnd':99,'pid':123}],
                         'foreground_hwnd':99,'foreground_pid':123})
        self.assertFalse(w.loading);self.assertTrue(w.app_active);w._ui_show.assert_called_once()


if __name__=='__main__':unittest.main()
