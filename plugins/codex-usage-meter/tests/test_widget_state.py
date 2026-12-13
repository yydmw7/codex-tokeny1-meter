"""State transitions, without launching or manipulating the desktop."""
from pathlib import Path
import os
import queue
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from widget import Widget
from widget_control import WidgetRequests

A='00000001-0000-7000-8000-000000000001'
B='00000002-0000-7000-8000-000000000002'
class Root:
    def __init__(self):self.hidden=0;self.scheduled=[]
    def after(self,*args):self.scheduled.append(args)
    def withdraw(self):self.hidden+=1
    def deiconify(self):pass

class WidgetStateTests(unittest.TestCase):
    def test_reconnect_without_a_new_chat_keeps_verified_readings_visible(self):
        w = self.widget()
        w.thread = w.load_target = w.confirmed_thread = A
        w.sessions = [dict(id=A, name='同一个对话')]
        w.host = dict(hwnd=1, headers=['同一个对话'])
        w.loading, w.follow = False, True
        w.ipc = dict(connected=True, ids=[A])
        for connected in (False, False, True, False):
            w.q.put(('ipc', dict(connected=connected, ids=[])))
            w.pump_queue()
            self.assertFalse(w.loading)
            self.assertEqual(w.confirmed_thread, A)
        w.q.put(('ipc', dict(connected=True, ids=[B])))
        w.q.put(('polled', (w.epoch, 'late old data')))
        w.pump_queue()
        self.assertTrue(w.loading)
        self.assertIsNone(w.confirmed_thread)

    def test_losing_the_only_ipc_evidence_requires_a_fresh_route(self):
        w = self.widget()
        w.thread = w.load_target = w.confirmed_thread = A
        w.host, w.sessions = dict(hwnd=1, headers=[]), []
        w.loading = False
        w.ipc = dict(connected=True, ids=[A])
        w.accept_ipc(dict(connected=False, ids=[]))
        self.assertTrue(w.loading)
        self.assertIsNone(w.confirmed_thread)

    def widget(self):
        w=Widget.__new__(Widget);w.root=Root();w.q=queue.Queue();w.epoch=2;w.tails={};w.tail=None
        w.current_view=None;w.last_composer_reading=None;w.reconnecting_thread=None
        w.follow=True;w.confirmed_thread=B;w.loading=True;w.error=None
        w.selector=None;w.app_active=True
        w.drag_end=Mock()
        w.show_overlay=lambda:setattr(w,'visible',True)
        w.draw=lambda:None;w.accept_tail=lambda tail:setattr(w,'tail',tail)
        return w

    def test_inline_values_belong_to_the_chat_that_is_reconnecting(self):
        w = self.widget()
        w.thread = w.confirmed_thread = w.load_target = A
        w.loading = False
        w.host = dict(hwnd=1, headers=[])
        w.ipc = dict(connected=True, ids=[A])
        w.sessions = [dict(id=A, name='甲'), dict(id=B, name='乙')]
        snap = dict(turn={'speed_value':'41.2'}, session={'total_text':'1.24M'})
        self.assertEqual(w.composer_readout(snap), ('41.2 tok/s', '累计 1.24M', False))
        w.accept_ipc(dict(connected=False, ids=[]))
        self.assertTrue(w.loading)  # Details still require a confirmed route.
        snap['turn']['speed_value'] = '--'
        snap['session']['total_text'] = '—'
        self.assertEqual(w.composer_readout(snap), ('41.2 tok/s', '累计 1.24M', True))
        w.accept_ipc(dict(connected=True, ids=[A]))
        self.assertEqual(w.composer_readout(snap), ('41.2 tok/s', '累计 1.24M', True))
        w.tail = SimpleNamespace(prompt='')
        w._route_frame(w.host)
        snap['turn']['speed_value'] = '45.0'
        snap['session']['total_text'] = '1.25M'
        self.assertEqual(w.composer_readout(snap), ('45.0 tok/s', '累计 1.25M', False))
        w.accept_ipc(dict(connected=False, ids=[]))
        w.accept_ipc(dict(connected=True, ids=[B]))
        self.assertEqual(w.composer_readout(snap), ('读取中', '', True))

    def test_inline_drops_cached_values_on_a_different_header_during_reconnect(self):
        w = self.widget()
        w.thread = w.confirmed_thread = w.load_target = A
        w.loading, w.proposed = False, None
        w.host = dict(hwnd=1, headers=['甲'])
        w.sessions = [dict(id=A, name='甲'), dict(id=B, name='乙')]
        w.ipc = dict(connected=True, ids=[A])
        snap = dict(turn={'speed_value':'37.0'}, session={'total_text':'6.01M'})
        w.composer_readout(snap)
        w.accept_ipc(dict(connected=False, ids=[]))
        w._route_frame(dict(hwnd=1, headers=['乙']))
        self.assertEqual(w.composer_readout(snap), ('读取中', '', True))
        w.q.put(('polled', (w.epoch, 'late old data')))
        w.pump_queue()
        self.assertEqual(w.composer_readout(snap), ('读取中', '', True))

    def test_new_local_usage_restores_a_verified_chat_even_if_ipc_stays_offline(self):
        w = self.widget()
        w.thread = w.confirmed_thread = w.load_target = A
        w.loading, w.total = False, 100
        w.host = dict(hwnd=1, headers=['甲'])
        w.sessions = [dict(id=A,name='甲')]
        w.ipc = dict(connected=True, ids=[A])
        snap = dict(turn={'speed_value':'25.0'}, session={'total_text':'100'})
        w.composer_readout(snap)
        w.accept_ipc(dict(connected=False, ids=[]))
        w.sync_performance = Mock()
        tail = SimpleNamespace(session=A, turn='t1', last_exact=None, totals={'total_tokens':100})
        Widget.accept_tail(w, tail)
        self.assertEqual(w.composer_readout(snap), ('25.0 tok/s', '累计 100', True))
        tail.totals['total_tokens'] = 160
        Widget.accept_tail(w, tail)
        snap['session']['total_text'] = '160'
        self.assertEqual(w.composer_readout(snap), ('25.0 tok/s', '累计 160', False))
    def test_mcp_reuses_widget_across_data_directories_and_receives_its_pid(self):
        with tempfile.TemporaryDirectory() as tmp, patch('widget_control.runtime_dir',return_value=Path(tmp)):
            home = Path(tmp) / 'home'
            sender, owner = WidgetRequests(home), WidgetRequests(home)
            select, start = Mock(), Mock()
            with patch.object(sender, 'running', return_value=True), patch('widget_control.time.sleep', side_effect=lambda _: owner.receive(select)):
                self.assertEqual(sender.send(B, start), (os.getpid(), False))
            start.assert_not_called()
            select.assert_called_once_with(B)
            self.assertEqual(list(owner.folder.iterdir()), [])

    def test_explicit_open_resumes_follow_without_showing_an_unconfirmed_chat(self):
        w = self.widget()
        w.follow = False
        w.thread = w.load_target = w.confirmed_thread = A
        w.bind = Mock()
        w.open_requested_thread(B)
        self.assertTrue(w.follow)
        self.assertTrue(w.loading)
        self.assertIsNone(w.confirmed_thread)
        w.bind.assert_called_once_with(B)
    def test_late_previous_chat_load_cannot_replace_new_chat(self):
        w=self.widget();w.q.put(('loaded',(1,A,'old')));w.q.put(('loaded',(2,B,'new')));w.pump()
        self.assertEqual(w.tail,'new');self.assertFalse(w.loading);self.assertNotIn(A,w.tails)
    def test_catalog_results_from_previous_account_cannot_restore_stale_sessions(self):
        w=self.widget();w.catalog_cache=object();w.sessions=[];w.catalog_busy=True;w.notice=None
        previous=object()
        w.q.put(('catalog_event',(previous,'catalog',[dict(id=A,files=[])])))
        w.q.put(('catalog_event',(previous,'catalog_done',None)))
        w.pump()
        self.assertEqual(w.sessions,[]);self.assertTrue(w.catalog_busy)
    def test_loaded_data_stays_hidden_until_current_route_is_confirmed(self):
        w=self.widget();w.confirmed_thread=None;w.q.put(('loaded',(2,B,'new')));w.pump()
        self.assertTrue(w.loading);self.assertEqual(w.tail,'new')
    def test_late_poll_and_error_do_not_pollute_new_chat(self):
        w=self.widget();w.q.put(('polled',(1,'old')));w.q.put(('load_error',(1,'old failure')));w.pump()
        self.assertIsNone(w.tail);self.assertIsNone(w.error)
    def test_switch_keeps_window_visible_and_waits_for_stable_identity(self):
        w=self.widget();w.sessions=[dict(id=A,name='甲'),dict(id=B,name='乙')]
        w.ipc=dict(connected=True,ids=[A]);w.visible=True;w.host=None;w.manual=False;w.selector=None
        w.load_target=A;w.thread=A;w.proposed=None;w.proposed_at=0;w.proposed_samples=0
        w.position=lambda frame:None;w.bind=lambda ident:setattr(w,'load_target',ident)
        frame=dict(is_codex=True,headers=['乙'],title='Codex',pid=123,hwnd=99)
        data=dict(frames=[frame],foreground_pid=123)
        w.accept_frames(data);self.assertTrue(w.loading);self.assertEqual(w.load_target,A)
        w.proposed_at-=.3;w.accept_frames(data)
        self.assertEqual(w.load_target,B);self.assertEqual(w.root.hidden,0);self.assertTrue(w.visible)
    def test_same_process_two_native_windows_use_foreground_handle(self):
        w=self.widget();w.sessions=[];w.ipc=dict(connected=False,ids=[]);w.visible=True
        w.host=dict(hwnd=98);w.manual=True;w.follow=False;w.position=lambda frame:None
        frames=[dict(is_codex=True,pid=123,hwnd=h) for h in (98,99)]
        w.accept_frames(dict(frames=frames,foreground_pid=123,foreground_hwnd=99))
        self.assertEqual(w.host['hwnd'],99);self.assertFalse(w.manual);self.assertEqual(w.root.hidden,0)
    def test_hidden_startup_resolves_sole_host_when_widget_has_focus(self):
        w=self.widget();w.sessions=[];w.ipc=dict(connected=False,ids=[]);w.visible=False
        w.host=None;w.manual=False;w.follow=False;w.position=lambda frame:None
        frame=dict(is_codex=True,pid=123,hwnd=99)
        w.accept_frames(dict(frames=[frame],foreground_pid=os.getpid(),foreground_hwnd=100))
        self.assertEqual(w.host['hwnd'],99);self.assertTrue(w.visible)

    def background_read(self):
        w = self.widget()
        w.thread = w.load_target = A
        w.confirmed_thread = None
        w.host, w.visible, w.tail = None, False, None
        w.route_source, w.route_status = '等待窗口', '正在识别当前对话'
        w.sessions = [dict(id=A, name='甲'), dict(id=B, name='乙', aliases=['甲'])]
        w.bind = Mock()
        w._ui_show = Mock()
        frame = dict(is_codex=True, pid=123, hwnd=99, document_title='甲')
        packet = dict(frames=[frame], targets=1, foreground_pid=4321, foreground_hwnd=77)
        return w, packet

    def test_background_document_can_confirm_before_or_after_the_requested_log_loads(self):
        for log_first in (True, False):
            with self.subTest(log_first=log_first):
                w, packet = self.background_read()
                if log_first:
                    w.q.put(('loaded', (w.epoch, A, 'log A')))
                    w.pump_queue()
                    self.assertTrue(w.loading)
                w.accept_frames(packet)
                if not log_first:
                    self.assertTrue(w.loading)
                    w.q.put(('loaded', (w.epoch, A, 'log A')))
                    w.pump_queue()
                self.assertEqual((w.thread, w.confirmed_thread, w.tail), (A, A, 'log A'))
                self.assertFalse(w.loading)
                self.assertFalse(w.app_active)
                self.assertFalse(w.visible)
                self.assertIsNone(w.host)
                w._ui_show.assert_not_called()
                w.bind.assert_not_called()

    def test_background_confirmation_expires_without_one_unique_current_document(self):
        w, packet = self.background_read()
        w.tail = 'log A'
        frame = packet['frames'][0]
        for change in (dict(frames=[dict(frame, document_title='乙')]),
                       dict(frames=[dict(frame, document_title='Codex', headers=['甲'])]),
                       dict(targets=2), dict(failures=['other window']), dict(minimized=1)):
            with self.subTest(change=change):
                w.accept_frames(packet)
                self.assertEqual(w.confirmed_thread, A)
                w.accept_frames(dict(packet, **change))
                self.assertIsNone(w.confirmed_thread)
                self.assertTrue(w.loading)
        w.sessions[0].update(name='新标题', aliases=['甲'])
        w.accept_frames(packet)
        self.assertIsNone(w.confirmed_thread)
        w.sessions[0]['name'] = w.sessions[1]['name'] = '甲'
        w.accept_frames(packet)
        self.assertIsNone(w.confirmed_thread)
        self.assertIn('同名对话', w.read_message())
        self.assertEqual(w.thread, A)
        w.bind.assert_not_called()

    def test_background_confirmation_ignores_only_unused_same_title_attachment(self):
        w, packet = self.background_read()
        w.tail = 'log A'
        w.sessions[1].update(name='甲', empty_attachment_parent=A)
        w.accept_frames(packet)
        self.assertEqual(w.confirmed_thread, A)
        self.assertFalse(w.loading)
        del w.sessions[1]['empty_attachment_parent']
        w.accept_frames(packet)
        self.assertIsNone(w.confirmed_thread)
        self.assertTrue(w.loading)
        w.bind.assert_not_called()

    def test_background_confirmation_keeps_a_real_log_error(self):
        w, packet = self.background_read()
        w.error, w.tail = '日志读取失败 · PermissionError', 'older data'
        w.accept_frames(packet)
        self.assertEqual(w.confirmed_thread, A)
        self.assertTrue(w.loading)
        self.assertIn('暂时无法打开日志', w.read_message())

    def test_account_reset_discards_prior_routing_counts_and_quotas(self):
        w=self.widget();w.views={('old',):A};w.tails={A:'old'};w.sessions=[dict(id=A)]
        w.follow=False;panel=Mock();w.selector=panel
        w.windows=[dict(remaining_percent=99)];w.meter=SimpleNamespace(home=Path('unused'))
        with patch('widget.threading.Thread') as worker:w.reset_account()
        self.assertEqual(w.epoch,3);self.assertEqual(w.views,{});self.assertEqual(w.windows,[])
        self.assertIsNone(w.tail);self.assertIsNone(w.thread);self.assertTrue(w.loading)
        self.assertEqual(w.ipc['ids'],[]);worker.return_value.start.assert_called_once()
        self.assertTrue(w.follow);self.assertIsNone(w.selector);panel.destroy.assert_called_once()
    def test_manual_binding_keeps_loaded_data_across_host_windows(self):
        w=self.widget();w.follow=False;w.loading=False;w.tail='loaded'
        w.visible=True;w.host=dict(hwnd=98);w.manual=True;w.position=lambda frame:None
        frame=dict(is_codex=True,pid=123,hwnd=99)
        data=dict(frames=[frame],foreground_pid=123,foreground_hwnd=99)
        for _ in range(3):w.accept_frames(data)
        self.assertEqual(w.host['hwnd'],99);self.assertFalse(w.loading);self.assertEqual(w.tail,'loaded')
    def test_manual_binding_retries_transient_read_failures(self):
        w=self.widget();w.follow=False;w.error='temporary read failure';w.retry_at=10;w.load_target=A
        w.visible=True;w.host=dict(hwnd=99);w.position=lambda frame:None;w.bind=Mock()
        frame=dict(is_codex=True,pid=123,hwnd=99)
        data=dict(frames=[frame],foreground_pid=123,foreground_hwnd=99)
        with patch('widget.time.monotonic',return_value=9):w.accept_frames(data)
        w.bind.assert_not_called()
        with patch('widget.time.monotonic',return_value=10):w.accept_frames(data)
        w.bind.assert_called_once_with(A,manual=True)
    def test_selecting_loaded_thread_closes_picker_and_clears_route_loading(self):
        w=self.widget();w.load_target=A;w.tail='loaded';panel=Mock();w.selector=panel
        w.bind(A,manual=True)
        self.assertFalse(w.follow);self.assertFalse(w.loading);self.assertIsNone(w.selector)
        self.assertEqual(w.tail,'loaded');panel.destroy.assert_called_once()
    def test_picker_uses_displayed_ids_after_catalog_reorders(self):
        w=self.widget();w.sessions=[dict(id=A,name='甲'),dict(id=B,name='乙')];w.bind=Mock()
        with patch('widget.tk.Toplevel') as panel,patch('widget.tk.Label'),patch('widget.ttk.Combobox') as combo,patch('widget.ttk.Button') as button:
            combo.return_value.current.return_value=0
            w.choose()
            panel.return_value.transient.assert_called_once_with(w.root)
            select=button.call_args.kwargs['command']
            w.sessions=[dict(id=B,name='乙'),dict(id=A,name='甲')]
            select()
            w.bind.assert_called_once_with(A,manual=True)
    def test_empty_picker_cannot_select_newly_discovered_thread(self):
        w=self.widget();w.sessions=[];w.bind=Mock()
        with patch('widget.tk.Toplevel'),patch('widget.tk.Label'),patch('widget.ttk.Combobox') as combo,patch('widget.ttk.Button') as button:
            combo.return_value.current.return_value=-1
            w.choose();w.sessions=[dict(id=A,name='甲')]
            button.call_args.kwargs['command']()
            w.bind.assert_not_called()

if __name__=='__main__':unittest.main()
