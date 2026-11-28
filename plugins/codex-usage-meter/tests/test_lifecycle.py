import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from lifecycle import LifecyclePolicy,Runner,install

class PolicyTests(unittest.TestCase):
    def test_crashed_widget_recovers_with_backoff(self):
        config=dict(plugin_root='.',pythonw='python',data='.')
        r=Runner(config);r.policy.session=True;r.started_at=0
        child=Mock();child.poll.return_value=1;child.returncode=1;r.child=child
        self.assertIsNone(r.step(True,10));self.assertEqual(r.retry_at,12)
        with patch('lifecycle.subprocess.Popen') as start,patch('lifecycle.KillJob'):
            self.assertEqual(r.step(True,12),'restart');start.assert_called_once()
    def test_manual_exit_stays_paused_until_new_desktop_session(self):
        r=Runner(dict(plugin_root='.',pythonw='python',data='.'));r.policy.session=True
        child=Mock();child.poll.return_value=10;child.returncode=10;r.child=child
        self.assertIsNone(r.step(True,0));self.assertTrue(r.paused)
        with patch('lifecycle.subprocess.Popen') as start:
            self.assertIsNone(r.step(True,100));start.assert_not_called()
    def test_launch_once_close_last_window_then_reopen(self):
        p=LifecyclePolicy()
        self.assertIsNone(p.sample(False,0));self.assertEqual(p.sample(True,1),'start')
        self.assertIsNone(p.sample(True,2));self.assertIsNone(p.sample(False,3))
        self.assertIsNone(p.sample(False,4));self.assertEqual(p.sample(False,5),'stop')
        self.assertEqual(p.sample(True,6),'start')
    def test_transient_empty_window_snapshot_does_not_close(self):
        p=LifecyclePolicy();p.sample(True,0);p.sample(False,1)
        self.assertIsNone(p.sample(True,2));self.assertIsNone(p.sample(True,8))

@unittest.skipUnless(os.name=='nt','Windows native child job')
class NativeProcessTests(unittest.TestCase):
    def test_failed_task_registration_keeps_serving_config_and_watcher(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder)
            previous = '{"version":"previous"}'
            (target/'config.json').write_text(previous, encoding='utf-8')
            denied = subprocess.CompletedProcess([], 1, b'', b'access denied')
            with patch('lifecycle.runtime_dir', return_value=target), patch('lifecycle.subprocess.run', return_value=denied), patch('lifecycle.stop_watcher') as stop:
                with self.assertRaisesRegex(RuntimeError, 'access denied'):
                    install(root)
            stop.assert_not_called()
            self.assertEqual((target/'config.json').read_text(encoding='utf-8'), previous)
            self.assertFalse((target/'stop.request').exists())

    def test_real_widget_tree_stops_and_starts_again_without_closing_codex(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);marker=root/'started.json'
            code="import json,os,subprocess,sys,time\nfrom pathlib import Path\np=subprocess.Popen([sys.executable,'-c','import time;time.sleep(120)'])\nPath(__file__).with_name('started.json').write_text(json.dumps({'pid':os.getpid(),'worker':p.pid}))\ntime.sleep(120)\n"
            (root/'widget.py').write_text(code,encoding='utf-8')
            runner=Runner(dict(plugin_root=str(root),pythonw=sys.executable,data=str(root)),grace=.1,stop_timeout=.1)
            try:
                self.assertEqual(runner.step(True,0),'start')
                until=time.monotonic()+5
                while not marker.exists() and time.monotonic()<until:time.sleep(.03)
                first=json.loads(marker.read_text());child=runner.child
                self.assertIsNotNone(runner.job.handle)
                runner.step(False,1);self.assertEqual(runner.step(False,2),'stop')
                self.assertIsNotNone(child.poll());self.assertIsNone(runner.child)
                import ctypes
                from ctypes import wintypes
                k=ctypes.WinDLL('kernel32',use_last_error=True);k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];k.OpenProcess.restype=wintypes.HANDLE
                k.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD];k.CloseHandle.argtypes=[wintypes.HANDLE]
                handle=k.OpenProcess(0x100000,False,first['worker'])
                if handle:self.assertEqual(k.WaitForSingleObject(handle,2000),0);k.CloseHandle(handle)
                self.assertEqual(runner.step(True,3),'start');self.assertNotEqual(runner.child.pid,first['pid'])
            finally:runner.stop()

if __name__=='__main__':unittest.main()
