import json
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from catalog import CatalogRefresh,read_catalog
from unittest.mock import patch
A='00000001-0000-7000-8000-000000000001'
B='00000002-0000-7000-8000-000000000002'
class CatalogTests(unittest.TestCase):
    def test_stale_foreign_index_entry_does_not_hide_real_source_errors(self):
        with tempfile.TemporaryDirectory() as folder:
            home=Path(folder)
            own=home/f'rollout-2026-11-28T00-00-00-{A}.jsonl'
            mirror=home/f'rollout-2026-11-28T01-00-00-{B}.jsonl'
            stale=home/f'rollout-2026-10-24T00-00-00-{B}.jsonl'
            mirror.touch()
            existing=[dict(id=A,files=list(map(str,[own,mirror,stale])))]
            self.assertEqual(read_catalog(home,existing)[0]['files'],list(map(str,[own,mirror])))

    def test_unchanged_catalog_skips_read_but_periodically_rechecks(self):
        with tempfile.TemporaryDirectory() as folder:
            cache=CatalogRefresh(Path(folder))
            with patch('catalog.time.monotonic',side_effect=[1,3,32]), patch('catalog.read_catalog',return_value=[]) as read:
                self.assertEqual(cache.poll([]),[])
                self.assertIsNone(cache.poll([]))
                self.assertEqual(cache.poll([]),[])
                self.assertEqual(read.call_count,2)

    def test_index_and_uncheckpointed_wal_writes_invalidate_catalog(self):
        with tempfile.TemporaryDirectory() as folder:
            home=Path(folder);cache=CatalogRefresh(home)
            with closing(sqlite3.connect(home/'state_5.sqlite')) as conn:
                conn.execute('PRAGMA journal_mode=WAL')
                conn.execute('CREATE TABLE threads(id,title,rollout_path)')
                conn.commit()
                self.assertEqual(cache.poll([]),[])
                self.assertIsNone(cache.poll([]))
                conn.execute('INSERT INTO threads VALUES(?,?,?)',(A,'first',''));conn.commit()
                rows=cache.poll([])
                self.assertEqual(rows[0]['id'],A)
                (home/'session_index.jsonl').write_text(json.dumps(dict(id=B,thread_name='added'))+'\n')
                self.assertEqual({row['id'] for row in cache.poll(rows)},{A,B})

    def test_new_thread_discovered_before_session_index_exists_without_writing_native_db(self):
        with tempfile.TemporaryDirectory() as d:
            home=Path(d);(home/'sessions').mkdir();p=home/'sessions/new.jsonl';p.write_text('')
            db=home/'state_5.sqlite'
            with closing(sqlite3.connect(db)) as c,c:
                c.execute('CREATE TABLE threads(id,title,rollout_path,first_user_message)')
                c.execute('INSERT INTO threads VALUES(?,?,?,?)',(A,'sample topic',str(p),'pingg'))
            before=db.read_bytes();rows=read_catalog(home)
            self.assertEqual(rows[0]['id'],A);self.assertEqual(rows[0]['anchors'],['pingg'])
            self.assertEqual(len(rows[0]['files']), 1)
            self.assertTrue(p.samefile(rows[0]['files'][0]))
            self.assertEqual(before, db.read_bytes())
            # A new row appears while the widget is already running.
            with closing(sqlite3.connect(db)) as c,c:c.execute('INSERT INTO threads VALUES(?,?,?,?)',(B,'sample topic',str(home/'sessions/later.jsonl'),'ping'))
            self.assertEqual({s['id'] for s in read_catalog(home,rows)},{A,B})
    def test_unsafe_external_path_and_invalid_thread_id_not_followed(self):
        with tempfile.TemporaryDirectory() as d:
            home=Path(d)
            with closing(sqlite3.connect(home/'state_5.sqlite')) as c,c:
                c.execute('CREATE TABLE threads(id,title,rollout_path)')
                c.execute('INSERT INTO threads VALUES(?,?,?)',(A,'hello',str(home.parent/'outside.jsonl')))
                c.execute('INSERT INTO threads VALUES(?,?,?)',('../invalid','hello','bad'))
            rows=read_catalog(home);self.assertEqual(len(rows),1);self.assertEqual(rows[0]['files'],[])
    def test_index_and_db_titles_are_aliases_not_duplicate_catalog_entries(self):
        with tempfile.TemporaryDirectory() as d:
            home=Path(d)
            with closing(sqlite3.connect(home/'state_5.sqlite')) as c,c:
                c.execute('CREATE TABLE threads(id,title,rollout_path)');c.execute('INSERT INTO threads VALUES(?,?,?)',(A,'sample topic',''))
            (home/'session_index.jsonl').write_text(json.dumps(dict(id=A,thread_name='Clarify sample topic'))+'\n',encoding='utf-8')
            rows=read_catalog(home);self.assertEqual(len(rows),1)
            self.assertEqual(set(rows[0]['aliases']),{'sample topic','Clarify sample topic'})

if __name__=='__main__':unittest.main()
