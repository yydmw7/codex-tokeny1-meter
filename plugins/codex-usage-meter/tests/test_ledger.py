"""Regression coverage for v5 migration, ancestry and asynchronous usage evidence."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_meter import Meter, event, legacy, meta, record, usage
from telemetry import SessionTelemetry
from costs import estimate


class LedgerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.sessions = self.home / 'sessions'
        self.sessions.mkdir()
        self.path = self.sessions / 'a.jsonl'
        self.m = Meter(self.home, self.home / 'db')
        self.addCleanup(self.m.db.close)

    def write(self, *items, path=None):
        with (path or self.path).open('a', encoding='utf-8') as out:
            for item in items:
                out.write(json.dumps(item) + '\n')

    def report(self, **kwargs):
        self.m.scan()
        return self.m.report('2026-10-24', '2026-10-24', **kwargs)

    def test_nested_parent_header_and_replayed_turn_are_not_subagent_work(self):
        header = event('session_meta', dict(id='child', parent_thread_id='parent', forked_from_id='parent',
                                           subagent_history_start_ordinal=5, cwd='sub'))
        rows = [header, meta('parent')[0], meta()[1], legacy(), record('replay'),
                event('event_msg', dict(type='task_started', turn_id='local')), record('local'), legacy()]
        rows[6]['payload'].update(thread_id='child', turn_id='local', model='gpt-a')
        for i, row in enumerate(rows):
            row['ordinal'] = i
        self.write(*rows)
        report = self.report()
        self.assertEqual(report['totals']['total_tokens'], 120)
        self.assertEqual(report['sources'], dict(request=1, legacy=0))
        self.assertEqual(report['sessions'][0]['name'], 'child')
        self.assertEqual(report['sessions'][0]['project'], 'sub')
        self.assertEqual(report['sessions'][0]['scope'], 'subagent')
        t = SessionTelemetry(self.path, 'child').poll()
        self.assertEqual(set(t.requests), {('local', 'local')})
        self.assertEqual(t.accounting()['local']['total_tokens'], 120)
        self.assertIsNone(SessionTelemetry(self.path, 'parent').poll().totals)

    def test_fork_baseline_and_history_never_enter_new_usage_or_cost(self):
        self.write(event('session_meta', dict(id='fork', forked_from_id='s1')), legacy(usage(800,160,400,40)))
        t = SessionTelemetry(self.path, 'fork').poll()
        self.assertIsNone(t.accounting()['local'])
        self.assertEqual(t.totals['total_tokens'], 960)
        self.assertEqual(self.report()['totals']['total_tokens'], 0)
        r = record(total=usage(900,180,450,45), ts='2026-10-23T16:30:02Z')
        r['payload'].update(thread_id='fork',turn_id='t',turn_token_usage=usage())
        self.write(event('event_msg', dict(type='task_started', turn_id='t')), r,
                   legacy(usage(900,180,450,45), ts='2026-10-23T16:30:03Z'))
        summary = self.report()['sessions'][0]
        self.assertEqual((summary['history_total_tokens'], summary['branch_added_tokens']), (1080,120))
        t.poll()
        self.assertEqual((t.totals['total_tokens'], t.accounting()['local']['total_tokens']), (1080,120))
        self.assertFalse(estimate(t, ({},set()))['incomplete'])

    def test_legacy_fork_advances_only_after_baseline(self):
        self.write(event('session_meta',dict(id='child',forked_from_thread_id='p')),
                   legacy(usage(800,160,400,40)),legacy(usage(800,160,400,40)),legacy(usage(900,180,450,45)))
        report = self.report()
        self.assertEqual(report['totals']['total_tokens'],120)
        self.assertEqual(report['integrity']['status'],'aggregate')
        self.assertEqual(SessionTelemetry(self.path,'child').poll().accounting()['local']['total_tokens'],120)

    def test_async_snapshot_gap_replaced_without_inventing_a_request(self):
        self.write(*meta(), event('event_msg',dict(type='task_started',turn_id='one')),
                   legacy(),legacy(usage(200,40,100,10)))
        self.assertEqual(self.report()['totals']['total_tokens'],240)
        t = SessionTelemetry(self.path,'s1').poll()
        first = record(ts='2026-10-23T16:30:02Z')
        self.write(first)
        r = self.report()
        self.assertEqual((r['totals']['total_tokens'], r['totals']['requests']), (240,1))
        self.assertEqual(r['integrity']['provisional_tokens'],120)
        self.assertEqual(r['integrity']['status'],'partial')
        self.assertEqual(t.poll().totals['total_tokens'],240)
        self.assertEqual(t.accounting()['integrity'],'partial')
        self.write(record('r2',total=usage(200,40,100,10),ts='2026-10-23T16:30:03Z'))
        r = self.report()
        self.assertEqual((r['totals']['total_tokens'],r['totals']['requests']), (240,2))
        self.assertEqual(r['integrity']['status'],'complete')
        self.assertEqual(t.poll().accounting()['integrity'],'complete')

    def test_turn_checkpoint_gap_and_out_of_order_arrival(self):
        later = record('b',total=usage(200,40,100,10))
        later['payload']['turn_token_usage'] = usage(200,40,100,10)
        self.write(*meta(), later)
        self.assertEqual(self.report()['integrity']['provisional_tokens'],120)
        earlier = record('a')
        earlier['payload']['turn_token_usage'] = usage()
        self.write(earlier)
        self.assertEqual(self.report()['integrity']['status'],'complete')
        self.assertEqual(self.report()['totals']['total_tokens'],240)

    def test_moved_deleted_and_unreadable_sources(self):
        self.write(*meta(),record())
        second = self.sessions/'copy.jsonl'
        shutil.copy(self.path, second)
        self.report()
        self.path.unlink()
        self.assertEqual(self.report()['totals']['total_tokens'],120)
        # Windows TEMP may use an 8.3 alias. The index stores the resolved path.
        self.assertEqual(self.m.db.execute('SELECT file FROM events').fetchone()[0], str(second.resolve()))
        dest = self.home/'archived_sessions'
        dest.mkdir()
        migrated = second.rename(dest/'renamed.jsonl')
        self.assertEqual(self.report()['scan']['removed_files'],1)
        self.assertEqual(self.m.db.execute('SELECT file FROM events').fetchone()[0], str(migrated.resolve()))
        with patch.object(self.m,'_scan_file',side_effect=PermissionError()):
            self.assertEqual(self.report()['integrity']['status'],'partial')
            self.assertEqual(self.report()['totals']['total_tokens'],120)
        migrated.unlink()
        self.assertEqual(self.report()['totals']['total_tokens'],0)
        self.assertEqual(self.m.db.execute('SELECT COUNT(*) FROM samples').fetchone()[0],0)

    def test_rewrite_growing_in_place_and_partial_line(self):
        self.write(*meta(),record('old'))
        self.report()
        self.path.write_text('',encoding='utf-8')
        self.write(*meta(),record('new'),record('third'))
        self.assertEqual(self.report()['totals']['requests'],2)
        with self.path.open('ab') as out:
            out.write(json.dumps(record('more')).encode())
        self.assertEqual(self.report()['integrity']['status'],'partial')
        with self.path.open('ab') as out:
            out.write(b'\n')
        self.assertEqual(self.report()['totals']['requests'],3)
        self.assertEqual(self.report()['integrity']['status'],'complete')

    def test_failed_upgrade_rolls_back_all_old_index_rows(self):
        self.write(*meta(),record())
        self.report()
        with self.m.db:
            self.m.db.execute("UPDATE meta SET value='4' WHERE key='parser_version'")
        with patch.object(self.m,'_scan_file',side_effect=PermissionError()):
            with self.assertRaises(PermissionError):
                self.m.scan()
        self.assertEqual(self.m.db.execute('SELECT COUNT(*) FROM events').fetchone()[0],1)
        self.assertEqual(self.m.db.execute("SELECT value FROM meta WHERE key='parser_version'").fetchone()[0],'4')
        self.assertTrue(self.report()['scan']['rebuilt'])
        self.assertEqual(self.report()['scan']['changed_files'],0)

    def test_bad_usage_and_conflicting_response_never_inflate_total(self):
        self.write(*meta(),record(),record(amount=usage(150,20)),record('broken', usage(1,1)))
        r = self.report()
        self.assertEqual(r['totals']['total_tokens'],120)
        self.assertEqual(r['integrity']['status'],'partial')
        self.assertEqual(r['scan']['malformed_records'],1)
