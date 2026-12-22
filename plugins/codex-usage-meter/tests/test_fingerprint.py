"""Offline contracts for the manual probe. Never invoke a real model during tests."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fingerprint as fp
from telemetry import SessionTelemetry

TARGET = fp.Target('chat', 'gpt-6.3-astra', 'high')


def events(ident, notice=None, answer='1 2 3', inputs=100):
    items = [dict(type='thread.started', thread_id=ident), dict(type='turn.started')]
    if notice:
        items.append(dict(type='item.completed', item=dict(type='error', message=notice)))
    items.extend([dict(type='item.completed', item=dict(type='agent_message', text=answer)),
                  dict(type='turn.completed', usage=dict(input_tokens=inputs, cached_input_tokens=20,
                                                         output_tokens=15, reasoning_output_tokens=5))])
    return b'\n'.join(json.dumps(e).encode() for e in items)


class Fingerprints(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.p = fp.FingerprintPanel(self.home)
        self.job = fp.Probe(TARGET, self.home)
        self.sdk = SimpleNamespace(parse_numbers=str.split, generate_challenges=lambda n: [
            dict(prompt=x, expected_count=3) for x in 'ABC'])
        self.job.sdk = self.sdk
        self.detector = Mock()
        self.detector.analyze.return_value = dict(decision='scored', prediction=TARGET.model, used_outputs=3,
                                                  diagnostics=[dict(raw_out_of_range_count=0)]*3)

    def test_selected_context_survives_rerouting_but_not_a_new_turn(self):
        tail = SessionTelemetry('unused', 'chat')
        tail.turn = 'a'
        tail.consume(dict(type='turn_context', payload=dict(turn_id='a', model=TARGET.model, effort='high')))
        tail.consume(dict(type='event_msg', payload=dict(type='model_reroute', turn_id='a', to_model='other')))
        self.assertEqual(fp.target_for('chat', tail), TARGET)
        self.assertIsNone(fp.target_for('another', tail))
        tail.turn = 'b'
        self.assertIsNone(fp.target_for('chat', tail))
        tail.consume(dict(type='turn_context', payload=dict(turn_id='b', model=TARGET.model)))
        self.assertIsNone(fp.target_for('chat', tail))

    def test_confirm_bound_to_target_no_double_launch(self):
        changed = fp.Target('chat', TARGET.model, 'ultra')
        with patch('fingerprint.threading.Thread') as worker:
            self.p.action('probe-start', TARGET)
            self.p.action('probe-open', TARGET)
            self.p.view(changed)
            self.p.action('probe-start', TARGET)
            self.p.action('probe-open', TARGET)
            self.p.action('probe-cancel', TARGET)
            self.p.action('probe-start', TARGET)
            worker.assert_not_called()
            for _ in range(2):
                self.p.action('probe-open', TARGET)
                self.p.action('probe-start', TARGET)
            worker.return_value.start.assert_called_once()
            self.assertFalse(self.p.view(changed).buttons)
            self.assertFalse(self.p.view(changed).lines)
            running = self.p.job
            self.p.reset()
            self.assertTrue(running.cancelled)
            self.assertIsNone(self.p.job)

    def test_ephemeral_stdin_only_sequential_then_parallel(self):
        inputs = []
        paths = set()
        barrier = threading.Barrier(2, timeout=4)

        def spawn(cmd, **kwargs):
            self.assertEqual(cmd[1], 'exec')
            self.assertEqual(cmd[cmd.index('--model')+1], TARGET.model)
            for arg in ['--ephemeral', '--ignore-user-config', '--no-subagents', 'read-only', 'memories',
                        'plugins', 'hooks', 'shell_tool', 'model_reasoning_effort="high"', 'project_doc_max_bytes=0']:
                self.assertIn(arg, cmd)
            self.assertNotIn('resume', cmd)
            self.assertNotIn('chat', cmd)
            env = kwargs['env']
            for key in ('CODEX_THREAD_ID', 'OPENAI_API_KEY', 'CODEX_INTERNAL_ORIGINATOR_OVERRIDE'):
                self.assertNotIn(key, env)
            self.assertEqual(env['CODEX_HOME'], str(self.home))
            cwd = Path(kwargs['cwd'])
            self.assertFalse(list(cwd.iterdir()))
            paths.add(cwd)
            def respond(data, timeout):
                self.assertEqual(timeout, 180)
                inputs.append(data)
                if data != b'A':
                    self.assertTrue(self.job.completed >= 1)
                    barrier.wait()
                return events(data.decode(), fp.NOTICE), b''
            return Mock(communicate=respond, returncode=0)

        with patch('fingerprint.desktop_cli', return_value='codex.exe'), \
             patch('fingerprint.load_bank', return_value=(self.sdk, self.detector)), \
             patch.dict(os.environ, OPENAI_API_KEY='dummy', CODEX_THREAD_ID='chat'), \
             patch('fingerprint.subprocess.Popen', side_effect=spawn):
            self.job.run()
        self.assertEqual(self.job.error, '')
        self.assertEqual(self.job.candidate, TARGET.model)
        self.assertEqual(inputs[0], b'A')
        self.assertCountEqual(inputs, [b'A', b'B', b'C'])
        self.assertEqual(len(paths), 3)
        self.assertFalse(any(p.exists() for p in paths))
        self.assertFalse(list(self.home.iterdir()))
        self.assertEqual((self.job.completed, self.job.tokens), (3, 345))
        self.assertEqual(self.detector.analyze.call_args.kwargs, {'strict': True})

    def test_bad_first_sample_prevents_fanout_and_preserves_usage(self):
        with patch('fingerprint.desktop_cli', return_value='codex.exe'), \
             patch('fingerprint.load_bank', return_value=(self.sdk, self.detector)), \
             patch('fingerprint.subprocess.Popen') as popen:
            popen.return_value.communicate.return_value = (events('a', answer='1 2'), None)
            popen.return_value.returncode = 0
            self.job.run()
        popen.assert_called_once()
        self.assertEqual(self.job.tokens, 115)
        self.assertTrue(self.job.error)
        self.detector.analyze.assert_not_called()

    def test_timeout_kills_process_no_retry(self):
        with patch('fingerprint.desktop_cli', return_value='codex.exe'), \
             patch('fingerprint.load_bank', return_value=(self.sdk, self.detector)), \
             patch('fingerprint.subprocess.Popen') as popen:
            popen.return_value.communicate.side_effect = [subprocess.TimeoutExpired('codex', 180), (b'', None)]
            self.job.run()
        popen.assert_called_once()
        popen.return_value.kill.assert_called_once()
        self.assertIn('超时', self.job.error)
        self.p.job = self.job
        self.assertIn('不完整', self.p.view(TARGET).lines[-1])

    def test_reject_parent_duplicate_unknown_notice_tools_or_excess_input(self):
        self.job.parse(events('a'), 0, 3)
        for raw in [events('chat'), events('a'), events('b', 'unknown error'), events('c', inputs=40001),
                    events('d').replace(b'agent_message', b'command_execution')]:
            with self.assertRaises(fp.ProbeError):
                self.job.parse(raw, 0, 3)

    def test_results_only_for_requesting_context_without_probabilities(self):
        self.p.job = self.job
        self.job.elapsed = 80
        self.job.candidate = TARGET.model
        self.assertIn('相符', self.p.view(TARGET).title)
        self.job.candidate = 'gpt-6.2-astra'
        view = self.p.view(TARGET)
        self.assertIn('待复核', view.title)
        self.assertIn('6.2', view.lines[1])
        self.assertNotIn('%', str(view))
        self.assertFalse(self.p.view(fp.Target('other', TARGET.model, 'high')).lines)

    def test_incomplete_or_out_of_range_replies_never_classified(self):
        for field, value in [('decision','partial'),('used_outputs',2),('diagnostics',[dict(raw_out_of_range_count=2)])]:
            result = dict(self.detector.analyze.return_value)
            with patch.object(self.detector, 'analyze', return_value={**result,field:value}):
                with self.assertRaises(fp.ProbeError):
                    fp.score(self.detector, [])

    def test_bundled_integrity_and_unsupported_targets(self):
        for name, expected in fp.HASHES.items():
            self.assertEqual(hashlib.sha256((fp.BANK/name).read_bytes()).hexdigest(), expected)
        with self.assertRaisesRegex(fp.ProbeError, '未收录'):
            fp.load_bank('unlisted')

    @unittest.skipUnless(all(importlib.util.find_spec(n) for n in ('numpy', 'httpx')), 'optional SDK dependencies')
    def test_offline_wheel_templates_and_bank(self):
        with patch('socket.socket.connect', side_effect=AssertionError('unexpected network')):
            sdk, detector = fp.load_bank(TARGET.model)
            self.assertEqual(len(sdk.generate_challenges(3)), 3)
            self.assertTrue(detector.built_at)
