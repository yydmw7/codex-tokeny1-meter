import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from meter import Meter, csv_report, normalize_windows


def usage(i=100, o=20, cached=50, reasoning=5):
    return dict(input_tokens=i, output_tokens=o, cached_input_tokens=cached,
                reasoning_output_tokens=reasoning, total_tokens=i+o)


def event(typ, payload, ts='2026-10-23T16:30:00Z'):
    return dict(type=typ, timestamp=ts, payload=payload)


def meta(sid='s1', project='C:/项目'):
    return [event('session_meta', dict(id=sid,cwd=project)), event('turn_context',dict(model='model-a'))]


def record(response='r1', amount=None, total=None, ts='2026-10-23T16:30:00Z'):
    amount=amount or usage()
    return event('token_usage_record',dict(response_id=response,usage=amount,thread_token_usage=total or amount), ts)


def legacy(total=None, last=None, ts='2026-10-23T16:30:01Z'):
    return event('event_msg',dict(type='token_count',info=dict(total_token_usage=total or usage(),last_token_usage=last or usage())),ts)


class MeterTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.home=Path(self.tmp.name)/'codex'; (self.home/'sessions').mkdir(parents=True)
        self.m=Meter(self.home,Path(self.tmp.name)/'data')

    def tearDown(self):
        self.m.db.close();self.tmp.cleanup()

    def write(self, rows, name='a', mode='w'):
        p=self.home/'sessions'/(name+'.jsonl')
        with p.open(mode,encoding='utf-8') as f:
            for row in rows:f.write(json.dumps(row,ensure_ascii=False)+'\n')
        return p

    def report(self, **args):
        self.m.scan();return self.m.report('2026-10-24','2026-10-24',**args)

    def test_request_mirror_and_repeated_scan(self):
        self.write(meta()+[record(),legacy(),legacy()])
        for _ in range(2):
            r=self.report();self.assertEqual(r['totals']['total_tokens'],120)
            self.assertEqual(r['sources'],dict(request=1,legacy=0))
            self.assertEqual(r['totals']['cache_hit_percent'],50)

    def test_astra_request_model_wins_without_changing_later_requests(self):
        request = record()
        request['payload']['model'] = 'gpt-6.3-astra'
        self.write(meta()+[request, legacy(), record('r2')])
        for name in ('GPT-6.3 Astra', 'GPT-6.3-Astra', 'gpt-6.3-astra'):
            self.assertEqual(self.report(model=name)['totals']['total_tokens'], 120)
        self.assertEqual(self.report(model='model-a')['totals']['requests'], 1)
        self.assertEqual(self.report()['totals']['requests'], 2)

    def test_settings_and_rerouting_across_incremental_scans(self):
        def settings(thread):
            return event('event_msg', dict(type='thread_settings_applied', thread_id=thread,
                                          thread_settings=dict(model='gpt-6.3-astra', reasoning_effort='persistent')))
        self.write(meta()+[settings('s1')])
        self.report()
        reroute = event('event_msg', dict(type='model_reroute', to_model='gpt-6.2-sol'))
        self.write([record(), reroute, settings('other'), record('r2')], mode='a')
        self.assertEqual(self.report(model='gpt-6.2-sol')['totals']['requests'], 1)
        self.assertEqual(self.report(model='gpt-6.3-astra')['totals']['requests'], 1)

    def test_upgrading_index_replays_unchanged_files(self):
        request = record()
        request['payload']['model_id'] = 'gpt-6.3-astra'
        self.write(meta()+[request])
        self.report()
        with self.m.db:
            self.m.db.execute("UPDATE meta SET value='3' WHERE key='parser_version'")
            self.m.db.execute("UPDATE events SET model='model-a'")
        self.assertEqual(self.report(model='gpt-6.3-astra')['totals']['requests'], 1)
        self.assertEqual(self.report()['scan']['changed_files'], 0)

    def test_start_without_context_pairs_usage_and_snapshot(self):
        request = record()
        request['payload'].update(turn_id='real', model='gpt-6.3-astra')
        self.write([meta()[0], event('event_msg', dict(type='task_started', turn_id='real')),
                    request, legacy()])
        self.assertEqual(self.report()['sources'], dict(request=1, legacy=0))

    def test_fork_dedup_and_new_work(self):
        self.write(meta()+[record()])
        self.write(meta('fork')+[record(),record('r2',total=usage(200,40))],name='fork')
        self.assertEqual(self.report()['totals']['total_tokens'],240)

    def test_legacy_then_canonical_supersedes(self):
        self.write(meta()+[legacy(),record()])
        r=self.report();self.assertEqual(r['totals']['total_tokens'],120)
        self.assertEqual(r['sources']['legacy'],0)

    def test_mismatched_cumulative_baselines_do_not_double_count(self):
        self.write(meta()+[record(total=usage(1000,200)),legacy(usage(900,180)),
                           record('r2',total=usage(1100,220)),legacy(usage(1000,200)),
                           event('turn_context',dict(model='model-a',turn_id='legacy-only')),
                           legacy(usage(1100,220))])
        r=self.report();self.assertEqual(r['totals']['total_tokens'],360)
        self.assertEqual(r['sources'],dict(request=2,legacy=1))

    def test_legacy_delta_and_counter_reset(self):
        self.write(meta()+[legacy(),legacy(usage(200,40)),legacy(usage(10,2),usage(10,2),'2026-10-23T17:00:00Z')])
        self.assertEqual(self.report()['totals']['total_tokens'],252)

    def test_inherited_nonzero_baseline(self):
        self.write(meta()+[legacy(usage(1000,200),usage())])
        self.assertEqual(self.report()['totals']['total_tokens'],120)

    def test_partial_append_and_utf8(self):
        path=self.write(meta())
        line=(json.dumps(record(),ensure_ascii=False)+'\n').encode()
        with path.open('ab') as f:f.write(line[:50])
        self.assertEqual(self.report()['totals']['total_tokens'],0)
        with path.open('ab') as f:f.write(line[50:])
        self.assertEqual(self.report()['totals']['total_tokens'],120)

    def test_timezone_boundary_and_filters(self):
        self.write(meta()+[record(ts='2026-10-23T15:59:59Z'),event('turn_context',dict(model='model-b')),
                                record('r2',ts='2026-10-23T16:00:00Z')])
        r=self.report(model='model-b',project='C:/项目')
        self.assertEqual(r['totals']['total_tokens'],120)
        self.assertEqual(self.m.report('2026-10-23','2026-10-23',offset=0)['totals']['total_tokens'],240)

    def test_rewrite_preserves_duplicate_provenance(self):
        self.write(meta()+[record()]);self.write(meta()+[record()],name='copy')
        self.assertEqual(self.report()['totals']['total_tokens'],120)
        self.write(meta()+[record('r3',usage(1,1,0,0))])
        self.assertEqual(self.report()['totals']['total_tokens'],122)

    def test_archive_move(self):
        p=self.write(meta()+[record()]);self.report()
        folder=self.home/'archived_sessions';folder.mkdir();p.rename(folder/p.name)
        self.assertEqual(self.report()['totals']['total_tokens'],120)

    def test_limits_nulls_and_buckets(self):
        self.write(meta()+[event('event_msg',dict(type='token_count',info=None,rate_limits=dict(limit_id='other',primary=dict(used_percent=22,window_minutes=300,resets_at=1))))])
        r=self.report();self.assertEqual(r['log_limits'][0]['bucket'],'other')
        self.assertEqual(r['log_limits'][0]['windows'][0]['remaining_percent'],78)
        self.assertIsNone(normalize_windows(dict(primary=dict(usedPercent=None)))[0]['remaining_percent'])

    def test_no_content_persisted_and_csv_injection(self):
        self.write(meta(project='=CMD()')+[event('response_item',dict(secret='DO_NOT_PERSIST')),record()])
        r=self.report();text=csv_report(r)
        self.assertIn("'=CMD()",text)
        dump=' '.join(self.m.db.iterdump());self.assertNotIn('DO_NOT_PERSIST',dump)

    def test_invalid_date(self):
        with self.assertRaises(ValueError):self.m.report('2026-10-25','2026-10-24')

    def test_mcp_wire(self):
        self.write(meta()+[record()])
        requests=[dict(jsonrpc='2.0',id=1,method='initialize',params=dict(protocolVersion='2025-03-26')),
                  dict(jsonrpc='2.0',method='notifications/initialized'),dict(jsonrpc='2.0',id=2,method='tools/list'),
                  dict(jsonrpc='2.0',id=3,method='tools/call',params=dict(name='usage_summary',arguments=dict(start='2026-10-24',end='2026-10-24')))]
        p=subprocess.run([sys.executable,str(ROOT/'meter.py'),'mcp','--home',str(self.home),'--data',str(Path(self.tmp.name)/'mcpdata')],
                         input='\n'.join(json.dumps(r) for r in requests)+'\n',text=True,encoding='utf-8',capture_output=True,timeout=15)
        self.assertEqual(p.returncode,0,p.stderr)
        lines=[json.loads(s) for s in p.stdout.splitlines()]
        self.assertEqual(len(lines),3)
        self.assertEqual(len(lines[1]['result']['tools']),4)
        self.assertEqual(json.loads(lines[2]['result']['content'][0]['text'])['totals']['total_tokens'],120)


if __name__=='__main__':unittest.main()
