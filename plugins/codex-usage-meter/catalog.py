"""Discover new desktop threads through read-only state and the native session index."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import time
from routing import UUID,normalized

class CatalogRefresh:
    """Avoid reloading every thread while the local catalog is unchanged."""

    def __init__(self, home):
        self.home = Path(home)
        self.signature = None
        self.last_read = 0.0

    def _signature(self):
        paths = [self.home / 'session_index.jsonl']
        for db in sorted(self.home.glob('state_*.sqlite')):
            paths.extend((db, Path(str(db) + '-wal'), Path(str(db) + '-journal')))
        signature = []
        for path in paths:
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            signature.append((path.name, stat.st_ino, stat.st_size, stat.st_mtime_ns))
        return tuple(signature)

    def poll(self, existing, max_age=30):
        signature = self._signature()
        now = time.monotonic()
        if signature == self.signature and now - self.last_read < max_age:
            return None
        rows = read_catalog(self.home, existing)
        # Record the signature from before the read so concurrent writes trigger another read.
        self.signature, self.last_read = signature, now
        return rows


def local_rollout(home,value,*,roots=None):
    if not value:return None
    try:
        if roots is None:roots=[(home/folder).resolve() for folder in ('sessions','archived_sessions')]
        p=Path(value)
        # Codex can store the same local drive path with a Win32 extended prefix.
        # Normalize before resolving so the root check still catches junctions and '..'.
        if p.drive.startswith('\\\\?\\') and len(p.drive)==6 and p.drive.endswith(':') and p.root:
            p=Path(str(p)[4:])
        p=p.resolve()
        if p.suffix=='.jsonl' and any(p.is_relative_to(root) for root in roots):return str(p)
    except (OSError,ValueError):pass
    return None

def foreign_rollout_name(path, thread_id):
    suffix = path.stem[-36:]
    return (isinstance(thread_id,str) and UUID.fullmatch(thread_id) is not None
            and path.name.startswith('rollout-') and UUID.fullmatch(suffix) is not None
            and suffix.casefold() != thread_id.casefold())

def stale_foreign_rollout(filename, thread_id):
    """A missing file indexed under a replayed parent cannot supply that chat."""
    path = Path(filename)
    if not foreign_rollout_name(path,thread_id):
        return False
    try:
        path.stat()
    except FileNotFoundError:
        return True
    except OSError:
        pass  # Let the telemetry reader surface actual access errors.
    return False  # Existing mirrors still get their session_meta checked by the reader.

def read_catalog(home,existing=()):
    home=Path(home);items={s['id']:{**s,'files':list(s.get('files',[])),'aliases':list(s.get('aliases',[])),
                                'anchors':list(s.get('anchors',[]))} for s in existing}
    for item in items.values():
        item.pop('empty_attachment_parent',None)
    roots = [(home / folder).resolve() for folder in ('sessions', 'archived_sessions')]
    def put(ident,name,path=None,anchor=None):
        if not isinstance(ident,str) or not UUID.fullmatch(ident):return
        item=items.setdefault(ident,dict(id=ident,name=name or ident[:18],files=[],aliases=[],anchors=[]))
        if name:
            item['name']=name
            if name not in item['aliases']:item['aliases'].append(name)
        if path and path not in item['files']:item['files'].append(path)
        # Short first-message anchors disambiguate repeated generated titles; never persisted.
        if isinstance(anchor,str) and 1<len(normalized(anchor))<=512 and not anchor.startswith('<'):
            value=normalized(anchor)
            if value not in item['anchors']:item['anchors'].append(value)
    for db in sorted(home.glob('state_*.sqlite'),reverse=True):
        try:
            with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True,timeout=.5)) as conn:
                cols={r[1] for r in conn.execute('PRAGMA table_info(threads)')}
                if not {'id','title','rollout_path'}.issubset(cols):continue
                anchor='first_user_message' if 'first_user_message' in cols else "''"
                parent = 'NULL'
                if {'attached_thread_parent_id','first_user_message','tokens_used'} <= cols:
                    parent = ("CASE WHEN title='' AND first_user_message='' AND tokens_used=0 "
                              "THEN attached_thread_parent_id END")
                for ident,title,path,first,empty_parent in conn.execute(
                        f'SELECT id,title,rollout_path,{anchor},{parent} FROM threads'):
                    put(ident,title,local_rollout(home,path,roots=roots),first)
                    if ident in items and isinstance(empty_parent,str) and UUID.fullmatch(empty_parent):
                        items[ident]['empty_attachment_parent']=empty_parent
            break
        except (OSError,sqlite3.Error):continue
    try:
        with (home/'session_index.jsonl').open(encoding='utf-8') as stream:
            for line in stream:
                try:
                    r=json.loads(line);put(r.get('id'),r.get('thread_name') or r.get('title'))
                except ValueError:pass
    except OSError:pass
    for ident, item in items.items():
        item['files'] = [name for name in item['files'] if not stale_foreign_rollout(name, ident)]
    # No timestamp ranking is used to decide which thread is on screen.
    return list(items.values())
