"""Codex Usage Meter: local read-only telemetry, MCP stdio and loopback dashboard."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import queue
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import date, datetime, timedelta, timezone

from itertools import groupby
from ledger import FIELDS, belongs_to_rollout, difference, reconcile, timestamp, usage, zero
from pricing import model_key

VERSION = "0.23.0"
PARSER_VERSION = "5"
ROOT = Path(__file__).resolve().parent
UTC = timezone.utc
INDEX_EVENTS = (b'"token_count"', b'"thread_settings_applied"', b'"model_reroute"',
                b'"task_started"', b'"turn_started"')


def report_model(value):
    """Accept Codex display names in filters without folding custom provider IDs."""
    key = model_key(value)
    return key if key.startswith('gpt-') else (value.strip() if isinstance(value, str) else '')


def now():
    return datetime.now(UTC).isoformat()


def counts(raw):
    raw = raw if isinstance(raw, dict) else {}
    out = {k: max(0, int(raw.get(k) or 0)) for k in FIELDS}
    if not raw.get("total_tokens"):
        out["total_tokens"] = out["input_tokens"] + out["output_tokens"]
    return out


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def default_home():
    return Path(os.environ.get("CODEX_HOME", str(Path.home() / ".codex")))


class Meter:
    def __init__(self, home=None, data=None):
        self.home = Path(home or default_home()).resolve()
        self.data = Path(data or os.environ.get("CODEX_USAGE_DATA", str(ROOT / ".data"))).resolve()
        self.data.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(self.data / "usage.sqlite3", check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, offset INTEGER, size INTEGER,
              mtime INTEGER, state TEXT, errors INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, file TEXT, session TEXT,
              ts TEXT, model TEXT, project TEXT, kind TEXT, pair TEXT,
              input_tokens INTEGER, cached_input_tokens INTEGER, cache_write_input_tokens INTEGER,
              output_tokens INTEGER, reasoning_output_tokens INTEGER, total_tokens INTEGER);
            CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
            CREATE INDEX IF NOT EXISTS events_pair ON events(pair,kind);
            CREATE TABLE IF NOT EXISTS event_files(id TEXT,file TEXT,PRIMARY KEY(id,file));
            CREATE TABLE IF NOT EXISTS samples(file TEXT, id TEXT, session TEXT, turn TEXT, ts TEXT,
              model TEXT, project TEXT, kind TEXT, amount TEXT, reported TEXT, reliable INTEGER,
              PRIMARY KEY(file,id));
            CREATE INDEX IF NOT EXISTS samples_turn ON samples(session,turn,ts);
            CREATE TABLE IF NOT EXISTS limits(bucket TEXT PRIMARY KEY, ts TEXT, value TEXT);
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
        """)
        if 'turn' not in {r[1] for r in self.db.execute('PRAGMA table_info(events)')}:
            self.db.execute("ALTER TABLE events ADD COLUMN turn TEXT DEFAULT ''")
        if 'integrity' not in {r[1] for r in self.db.execute('PRAGMA table_info(events)')}:
            self.db.execute("ALTER TABLE events ADD COLUMN integrity TEXT DEFAULT 'unknown'")
        self.db.execute("CREATE INDEX IF NOT EXISTS events_turn ON events(session,turn,kind)")
        self.db.commit()
        self.status = {"scanning": False, "scanned_at": None, "files": 0, "errors": []}

    def _consume(self, obj, state, file):
        typ, p = obj.get("type"), obj.get("payload") or {}
        ts = obj.get("timestamp")
        if not belongs_to_rollout(state, obj):
            if state.get("owner"):
                state["session"] = state["owner"]
            return
        if p.get("thread_id") and p["thread_id"] != state["session"]:
            return
        if typ == "event_msg" and p.get("type") in ("task_started", "turn_started"):
            if p.get("turn_id") and p["turn_id"] != state.get("turn"):
                state.update(turn=p["turn_id"], model=state.get("thread_model", "未知模型"))
            return
        if typ == "turn_context":
            state.update(model=report_model(p.get("model") or p.get("model_id")) or state.get("thread_model") or "未知模型",
                         project=p.get("cwd") or state["project"], turn=p.get("turn_id") or state.get("turn", "unknown"))
            return
        if typ == "event_msg" and p.get("type") == "thread_settings_applied":
            settings = p.get("thread_settings")
            if isinstance(settings, dict):
                model = report_model(settings.get("model") or settings.get("model_id"))
                if model:
                    state.update(model=model, thread_model=model)
            return
        if typ == "event_msg" and p.get("type") == "model_reroute":
            if not p.get("turn_id") or p["turn_id"] == state.get("turn"):
                state["model"] = report_model(p.get("to_model")) or state["model"]
            return
        explicit_model = report_model(p.get("model") or p.get("model_id"))
        turn = p.get('turn_id') or state.get('turn', 'unknown')
        fork = state.get('fork') and not state.get('parent')
        reported = None
        reliable = True
        at = timestamp(ts)
        if at is None:
            raise ValueError('invalid event time')
        if typ == 'event_msg' and p.get('type') == 'token_count':
            limit = p.get('rate_limits')
            if isinstance(limit, dict):
                bucket = str(limit.get('limit_id') or 'codex')
                limits = state.setdefault('limits', {})
                if bucket not in limits or at >= limits[bucket][0]:
                    limits[bucket] = [at, ts, limit]
            info = p.get('info') or {}
            if not info.get('total_token_usage'):
                return
            total = counts(info['total_token_usage'])
            if at < state.get('native_at', 0):
                return
            prev = state.get('prev')
            state.update(prev=total, native_at=at)
            if prev == total:
                return
            if not prev and fork:
                # No independent work can be proven from a fork's first snapshot.
                state['baseline'] = total
                return
            sample = difference(total, prev) if prev else None
            if sample is None:
                last = info.get('last_token_usage')
                if not last and (prev or fork):
                    return
                sample = counts(last or total)
                reliable = not prev and sample == total
            if info.get('last_token_usage'):
                reliable &= sample['total_tokens'] == counts(info['last_token_usage'])['total_tokens']
            if not sample['total_tokens']:
                return
            model = explicit_model or report_model(info.get('model') or info.get('model_id')) or state['model']
            event_id = 'legacy:' + digest([state['session'], turn, total, sample])
            kind = 'legacy'
        elif typ == 'token_usage_record':
            sample = usage(p.get('usage'))
            if sample is None:
                raise ValueError('missing or invalid usage')
            model = explicit_model or state['model']
            reported = usage(p.get('turn_token_usage'))
            checkpoint = usage(p.get('thread_token_usage'))
            if checkpoint and at >= state.get('checkpoint_at', 0):
                state.update(checkpoint=checkpoint, checkpoint_at=at)
            response = p.get('response_id')
            reliable = bool(response) and (not p.get('turn_token_usage') or reported is not None)
            event_id = 'request:' + (str(response) if response else digest([state['session'], ts, sample, turn]))
            kind = 'request'
        else:
            return
        self.dirty.add((state['session'], turn))
        self.db.execute("""INSERT INTO samples VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(file,id) DO UPDATE SET reliable=0 WHERE samples.amount<>excluded.amount""",
            (file, event_id, state['session'], turn, ts, model, state['project'], kind,
             json.dumps(sample), json.dumps(reported) if reported else None, int(reliable)))

    def _materialize(self, rebuild):
        """Reconcile before applying any date/model filters. Keep the underlying evidence per file."""
        db = self.db
        if rebuild:
            db.execute('DELETE FROM events')
            groups = db.execute('SELECT * FROM samples ORDER BY session,turn,ts,rowid')
        else:
            if not self.dirty:
                return
            db.executemany('DELETE FROM events WHERE session=? AND turn=?', self.dirty)
            groups = (row for key in sorted(self.dirty) for row in db.execute(
                'SELECT * FROM samples WHERE session=? AND turn=? ORDER BY ts,rowid', key))
        for (sid, turn), records in groupby(groups, key=lambda r: (r['session'], r['turn'])):
            unique = {}
            reported = None
            conflict = False
            for r in records:
                prev = unique.setdefault(r['id'], r)
                conflict |= prev['amount'] != r['amount']
                if r['reported']:
                    checkpoint = json.loads(r['reported'])
                    if not reported or checkpoint['total_tokens'] >= reported['total_tokens']:
                        reported = checkpoint
            requests, snapshots = [], []
            exact, fallback = zero(), zero()
            for r in unique.values():
                amount = json.loads(r['amount'])
                bucket, items = (exact, requests) if r['kind'] == 'request' else (fallback, snapshots)
                items.append((r, amount))
                for field in FIELDS:
                    bucket[field] += amount[field]
            selected = requests or snapshots
            quality = 'aggregate'
            if requests:
                best, partial = reconcile(exact, reported, fallback, all(r['reliable'] for r, _ in snapshots))
                quality = 'partial' if conflict or partial or not all(r['reliable'] for r, _ in requests) else 'complete'
                if best != exact:
                    # Only the unaccounted delta is provisional. Never invent a request or a price.
                    anchor = snapshots[-1][0] if best is fallback else requests[-1][0]
                    selected.append((dict(anchor, kind='pending', model='未知模型',
                                          id='pending:' + digest([sid, turn])), difference(best, exact)))
            db.executemany("""INSERT OR IGNORE INTO events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                ((r['id'], r['file'], sid, r['ts'], r['model'], r['project'], r['kind'], '',
                  *(amount[k] for k in FIELDS), turn, quality) for r, amount in selected))

    def _scan_file(self, path, old):
        key = str(path)
        with path.open('rb') as stream:
            stat = os.fstat(stream.fileno())
            state = json.loads(old['state']) if old else {}
            same = old and state.get('inode') == stat.st_ino
            if same and old['size'] == stat.st_size and old['mtime'] == stat.st_mtime_ns:
                return False, False
            offset, invalid = 0, 0
            if same and stat.st_size > old['size']:
                # Detect replacement or truncate-and-regrow between scans.
                stream.seek(max(0, old['offset'] - 1024))
                if hashlib.sha256(stream.read(min(1024, old['offset']))).hexdigest() == state.get('edge'):
                    offset, invalid = old['offset'], old['errors']
            rewritten = bool(old and not offset)
            if not offset:
                self.db.execute('DELETE FROM samples WHERE file=?', (key,))
                state = dict(session=path.stem, model='未知模型', project='未知项目', inode=stat.st_ino)
            stream.seek(offset)
            while offset < stat.st_size:
                line = stream.readline(stat.st_size - offset)
                if not line.endswith(b'\n'):
                    break
                offset = stream.tell()
                head = line[:220]
                if not any(t in head for t in (b'"session_meta"', b'"turn_context"', b'"token_usage_record"', b'"event_msg"')):
                    continue
                if b'"event_msg"' in head and not any(t in line[:400] for t in INDEX_EVENTS):
                    continue
                try:
                    self._consume(json.loads(line), state, key)
                except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                    invalid += 1
            stream.seek(max(0, offset - 1024))
            state['edge'] = hashlib.sha256(stream.read(min(1024, offset))).hexdigest()
        self.db.execute('INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?)',
                        (key, offset, stat.st_size, stat.st_mtime_ns, json.dumps(state), invalid))
        return True, rewritten

    def scan(self):
        with self.lock:
            self.status['scanning'] = True
            try:
                with self.db:
                    self.db.execute('BEGIN IMMEDIATE')
                    return self._scan_locked()
            finally:
                self.status['scanning'] = False

    def _scan_locked(self):
        errors, paths = [], {}
        self.dirty = set()
        for folder in ('sessions', 'archived_sessions'):
            root = self.home / folder
            for base, _, files in os.walk(root, onerror=errors.append):
                for name in files:
                    if name.lower().endswith('.jsonl'):
                        path = Path(base) / name
                        paths[str(path)] = path
        errors = [str(e) for e in errors if not isinstance(e, FileNotFoundError)]
        parser = self.db.execute("SELECT value FROM meta WHERE key='parser_version'").fetchone()
        upgrade = not parser or parser[0] != PARSER_VERSION
        old = {r['path']: r for r in self.db.execute('SELECT * FROM files')}
        removed = set(old) - paths.keys()
        if not paths and not any((self.home / f).is_dir() for f in ('sessions','archived_sessions')):
            errors.append('未发现会话目录，暂时保留已有索引。')
        if upgrade and errors and old:
            raise OSError('无法安全重建索引：' + errors[0])
        if upgrade:
            for table in ('events', 'samples', 'files', 'event_files'):
                self.db.execute(f'DELETE FROM {table}')
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('parser_version',?)", (PARSER_VERSION,))
            old.clear()
        changed = 0
        rebuild = upgrade
        for key, path in paths.items():
            self.db.execute('SAVEPOINT source')
            try:
                updated, rewritten = self._scan_file(path, old.get(key))
                changed += int(updated)
                rebuild |= rewritten
            except OSError as exc:
                self.db.execute('ROLLBACK TO source')
                if upgrade:
                    raise
                errors.append(f'无法读取 {path.name}: {type(exc).__name__}')
            finally:
                self.db.execute('RELEASE source')
        if errors:
            removed.clear()  # An incomplete traversal cannot establish deletion.
        for key in removed:
            self.db.execute('DELETE FROM samples WHERE file=?', (key,))
            self.db.execute('DELETE FROM files WHERE path=?', (key,))
        self._materialize(rebuild or bool(removed))
        if changed or removed or upgrade:
            self.db.execute('DELETE FROM limits')
            for row in self.db.execute('SELECT state FROM files'):
                for bucket, (_, ts, value) in json.loads(row[0]).get('limits', {}).items():
                    self.db.execute("""INSERT INTO limits VALUES(?,?,?) ON CONFLICT(bucket) DO UPDATE
                      SET ts=excluded.ts,value=excluded.value WHERE julianday(excluded.ts)>julianday(limits.ts)""",
                                    (bucket, ts, json.dumps(value)))
        invalid, pending = self.db.execute('SELECT COALESCE(SUM(errors),0),COUNT(*) FILTER (WHERE offset<size) FROM files').fetchone()
        self.status.update(scanning=False, scanned_at=now(), files=len(paths), changed_files=changed,
                           removed_files=len(removed), parser_version=PARSER_VERSION, rebuilt=upgrade,
                           pending_files=pending, malformed_records=invalid, errors=errors[:20])
        return dict(self.status)

    def report(self, start=None, end=None, offset=480, model=None, project=None):
        if not -840 <= int(offset) <= 840:
            raise ValueError("时区偏移必须在 -840 到 840 分钟之间")
        tz = timezone(timedelta(minutes=int(offset)))
        today = datetime.now(tz).date()
        first = date.fromisoformat(start) if start else today - timedelta(days=29)
        last = date.fromisoformat(end) if end else today
        if first > last or (last - first).days > 3660:
            raise ValueError("日期范围无效或超过十年")
        low = datetime.combine(first, datetime.min.time(), tz).astimezone(UTC).isoformat()
        high = datetime.combine(last + timedelta(days=1), datetime.min.time(), tz).astimezone(UTC).isoformat()
        where, args = ["julianday(ts)>=julianday(?)", "julianday(ts)<julianday(?)"], [low, high]
        for column, value in (("model", report_model(model)), ("project", project)):
            if value:
                where.append(column + "=?")
                args.append(value)
        with self.lock:
            rows = [dict(r) for r in self.db.execute("SELECT * FROM events WHERE " + " AND ".join(where), args)]
            limits = [dict(r) for r in self.db.execute("SELECT * FROM limits ORDER BY bucket")]
            origins = {}
            for source in self.db.execute('SELECT state FROM files'):
                state = json.loads(source[0])
                if state.get('fork') or state.get('parent'):
                    current = origins.get(state['session'], {})
                    if state.get('checkpoint_at', state.get('native_at', 0)) >= current.get('checkpoint_at', current.get('native_at', 0)):
                        origins[state['session']] = state
            coverage = dict(self.db.execute("SELECT MIN(ts) first,MAX(ts) last,COUNT(*) records FROM events").fetchone())
            official = self.db.execute("SELECT value FROM meta WHERE key='official'").fetchone()
            options = {col: [r[0] for r in self.db.execute(f"SELECT DISTINCT {col} FROM events ORDER BY {col}")]
                       for col in ("model", "project")}
        totals = dict.fromkeys(FIELDS, 0)
        daily, models, projects, sessions = {}, {}, {}, {}

        def aggregate(dest, key, row):
            item = dest.setdefault(key, {"name": key, "requests": 0, **dict.fromkeys(FIELDS, 0)})
            item["requests"] += int(row["kind"] != "pending")
            for field in FIELDS:
                item[field] += row[field]

        for row in rows:
            day = datetime.fromisoformat(row["ts"].replace("Z", "+00:00")).astimezone(tz).date().isoformat()
            for field in FIELDS:
                totals[field] += row[field]
            aggregate(daily, day, row)
            aggregate(models, row["model"], row)
            aggregate(projects, row["project"], row)
            aggregate(sessions, row["session"], row)
            entry = sessions[row['session']]
            if row['kind'] != 'pending' or 'model' not in entry:
                entry.update(model=row['model'], project=row['project'])
            if 'integrity' not in entry or row['integrity'] == 'partial' or entry['integrity'] == 'complete':
                entry['integrity'] = row['integrity']
        for sid, item in sessions.items():
            origin = origins.get(sid, {})
            item['scope'] = 'subagent' if origin.get('parent') else 'branch' if origin.get('fork') else 'thread'
            if item['scope'] == 'branch':
                item['branch_added_tokens'] = item['total_tokens']
                history = origin.get('checkpoint') or origin.get('prev')
                item['history_total_tokens'] = history['total_tokens'] if history else None
        turns = {(r['session'], r['turn']): r['integrity'] for r in rows}
        integrity = {q: sum(v == q for v in turns.values()) for q in ('complete','partial','aggregate','unknown')}
        uncertain = any(self.status.get(k) for k in ('errors','malformed_records','pending_files'))
        integrity.update(status='partial' if uncertain or integrity['partial'] else
                         'unknown' if not rows or integrity['unknown'] else
                         'aggregate' if integrity['aggregate'] else 'complete',
                         provisional_tokens=sum(r['total_tokens'] for r in rows if r['kind'] == 'pending'))
        for n in range((last-first).days+1):
            day = (first + timedelta(days=n)).isoformat()
            daily.setdefault(day, {"name": day, "requests": 0, **dict.fromkeys(FIELDS, 0)})
        totals.update(requests=sum(r["kind"] != "pending" for r in rows), sessions=len(sessions),
                      cache_hit_percent=round(100*totals["cached_input_tokens"]/totals["input_tokens"], 2) if totals["input_tokens"] else None)
        normalized_limits = []
        for raw in limits:
            value = json.loads(raw["value"])
            normalized_limits.append({"bucket": raw["bucket"], "observed_at": raw["ts"],
                                      "source": "local_log", "plan": value.get("plan_type"),
                                      "windows": normalize_windows(value)})
        ranked = lambda groups: sorted(groups.values(), key=lambda r: r["total_tokens"], reverse=True)
        return {"version": VERSION, "scope": "local_logs_across_accounts_not_account_billing", "generated_at": now(), "range": {"start": str(first), "end": str(last), "utc_offset_minutes": int(offset)},
                "totals": totals, "daily": [daily[k] for k in sorted(daily)], "models": ranked(models),
                "projects": ranked(projects), "sessions": ranked(sessions), "options": options,
                "log_limits": normalized_limits, "official": json.loads(official[0]) if official else None,
                "coverage": coverage, "scan": dict(self.status), "integrity": integrity,
                "notes": ["仅统计已落盘的本机会话；缺失或迁移前日志无法重建。",
                          "缓存输入包含于输入，推理包含于输出；总量不重复相加。",
                          "逐轮对账。缺口单列为暂估用量，不增加请求次数。仅有快照时次数为估计。分支仅汇总新增用量，历史累计不参与求和。",
                          "本机 token 与账户额度/官方总量口径独立，不能换算剩余 token 或账单。"],
                "sources": {kind: sum(r["kind"] == kind for r in rows) for kind in ("request", "legacy")}}

    def official(self):
        result = read_official(self.home)
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES('official',?)", (json.dumps(result),))
            self.db.commit()
        return result


def normalize_windows(raw):
    windows = []
    for key in ("primary", "secondary"):
        win = raw.get(key)
        if not isinstance(win, dict):
            continue
        used = win.get("usedPercent", win.get("used_percent"))
        minutes = win.get("windowDurationMins", win.get("window_minutes"))
        reset = win.get("resetsAt", win.get("resets_at"))
        windows.append({"name": key, "used_percent": used,
                        "remaining_percent": max(0, min(100, 100-float(used))) if used is not None else None,
                        "window_minutes": minutes, "resets_at": reset})
    return windows


def find_codex():
    override = os.environ.get("CODEX_USAGE_CODEX_BIN")
    if override:
        if not Path(override).is_file():
            raise ValueError("CODEX_USAGE_CODEX_BIN 指向的程序不存在")
        return override
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", "")) / "OpenAI" / "Codex" / "bin"
        bases=[base]
        bases.extend((Path(os.environ.get('LOCALAPPDATA',''))/'Packages').glob('OpenAI.Codex_*/LocalCache/Local/OpenAI/Codex/bin'))
        candidates = sorted((p for folder in bases for p in folder.glob('*/codex.exe')), key=lambda p: p.stat().st_mtime, reverse=True)
        if candidates:
            return str(candidates[0].resolve())
    executable = shutil.which("codex.exe" if os.name == "nt" else "codex")
    if not executable:
        raise ValueError("未找到可用 Codex 程序；可设置 CODEX_USAGE_CODEX_BIN。本地统计仍可使用。")
    return executable


def read_official(home, timeout=20):
    """Compatibility name: offline snapshots only, never spawns app-server/login."""
    from accounts import read_local_limits
    return read_local_limits(home)


def csv_report(report):
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["group", "name", "requests", *FIELDS])
    for group in ("daily", "models", "projects", "sessions"):
        for row in report[group]:
            # Neutralize spreadsheet formula injection from local project names.
            name = str(row["name"])
            if name[:1] in ("=", "+", "-", "@", "\t", "\r"):
                name = "'" + name
            writer.writerow([group, name, row["requests"], *(row[k] for k in FIELDS)])
    return "\ufeff" + out.getvalue()


TOOLS = [
    {"name": "usage_summary", "description": "按日期、模型、项目查询本机 Codex token 统计，含缓存命中率、趋势和会话排行。默认最近30天，UTC+8。", "inputSchema": {"type": "object", "properties": {"start": {"type": "string", "description": "YYYY-MM-DD"}, "end": {"type": "string", "description": "YYYY-MM-DD"}, "offset": {"type": "integer", "description": "UTC偏移分钟，默认480"}, "model": {"type": "string"}, "project": {"type": "string"}}, "additionalProperties": False}},
    {"name": "refresh_local_usage", "description": "增量读取本地 Codex 日志，刷新统计索引。只读原始日志，不读取聊天正文或认证文件。", "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "account_usage", "description": "只读当前登录状态之后的本机额度快照，非实时账户总量。无有效快照则未知；不启动 app-server、登录或网络服务。", "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "open_conversation_meter", "description": "打开或复用用量浮窗，传入当前对话 ID 后自动跟随 Codex。浮窗显示本轮速度、对话累计用量和本地额度快照。", "inputSchema": {"type": "object", "properties": {"thread_id": {"type": "string", "description": "当前对话的 CODEX_THREAD_ID，不得按文件更新时间猜测"}}, "required": ["thread_id"], "additionalProperties": False}},
]
for _tool in TOOLS:
    _tool["annotations"] = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True,
                            "openWorldHint": _tool["name"] == "account_usage"}
TOOLS[-1]['annotations']['readOnlyHint'] = False


def open_widget(thread_id, home=None, data=None):
    if not isinstance(thread_id, str) or not re_full_id(thread_id):
        raise ValueError('thread_id 必须是有效的 Codex 对话 UUID')
    python = Path(sys.executable)
    if os.name == 'nt' and python.with_name('pythonw.exe').exists():
        python = python.with_name('pythonw.exe')
    args=[str(python),str(ROOT/'widget.py'),'--thread',thread_id]
    if home:args.extend(['--home',str(home)])
    if data:args.extend(['--data',str(data)])
    def start():
        return subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0), cwd=ROOT)

    if os.name == 'nt':
        from widget_control import WidgetRequests
        pid, launched = WidgetRequests(Path(home or default_home()).resolve()).send(thread_id, start)
    else:
        pid, launched = start().pid, True
    return {'status':'launched' if launched else 'reused','pid':pid,'thread_id':thread_id,
            'note':'浮窗已接收初始对话，切回 Codex 后自动跟随当前页面。'}


def re_full_id(value):
    import re
    return re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}',value)


def mcp(meter):
    # MCP stdio is newline-delimited JSON-RPC. Stdout is protocol-only.
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    initialized = False
    for line in sys.stdin:
        ident = None
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ValueError("请求应为对象")
            ident, method = req.get("id"), req.get("method")
            if ident is None:
                continue
            params = req.get("params") or {}
            if method == "initialize":
                initialized = True
                supported = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
                version = params.get("protocolVersion")
                result = {"protocolVersion": version if version in supported else supported[-1],
                          "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": {"name": "codex-usage-meter", "version": VERSION}}
            elif method == "ping":
                result = {}
            elif not initialized:
                raise ValueError("请先 initialize")
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                name, args = params.get("name"), params.get("arguments") or {}
                try:
                    if name == "usage_summary":
                        meter.scan()
                        value = meter.report(**args)
                        value["sessions"] = value["sessions"][:30]
                    elif name == "refresh_local_usage":
                        value = meter.scan()
                    elif name == "account_usage":
                        value = meter.official()
                    elif name == "open_conversation_meter":
                        value = open_widget(args.get('thread_id'),meter.home,meter.data)
                    else:
                        raise ValueError("未知工具")
                    result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}], "isError": False}
                except (ValueError, TypeError, OSError, RuntimeError, sqlite3.Error) as exc:
                    result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            else:
                print(json.dumps({"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": "Method not found"}}), flush=True)
                continue
            reply = {"jsonrpc": "2.0", "id": ident, "result": result}
        except (ValueError, AttributeError, TypeError) as exc:
            reply = {"jsonrpc": "2.0", "id": ident, "error": {"code": -32600, "message": str(exc)}}
        print(json.dumps(reply, ensure_ascii=False), flush=True)



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("serve", "mcp", "scan", "report", "official"), nargs="?", default="report")
    parser.add_argument("--home", type=Path)
    parser.add_argument("--data", type=Path)
    parser.add_argument("--start")
    parser.add_argument("--end")
    args = parser.parse_args()
    meter = Meter(args.home, args.data)
    if args.command == "serve":
        raise SystemExit("已移除网页监听服务。请使用 report/mcp 或原生浮窗；本插件不监听 TCP/UDP 端口。")
    elif args.command == "mcp":
        mcp(meter)
    elif args.command == "official":
        print(json.dumps(meter.official(), ensure_ascii=False, indent=2))
    else:
        status = meter.scan()
        print(json.dumps(status if args.command == "scan" else meter.report(args.start, args.end), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
