"""Structured per-thread accounting; no screen text is interpreted as model tokens.

Design references (independent implementation): CodexBar turn-performance records,
ccusage advancing-snapshot deduplication, Codex Token Overlay latest-snapshot view.
"""
from datetime import datetime, timezone
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import time
from copy import deepcopy
from heapq import nlargest
from catalog import foreign_rollout_name
from costs import price_identity

from ledger import FIELDS, belongs_to_rollout, difference, reconcile, timestamp, usage, zero


def _user_question(content, kinds=()):
    """Extract user-authored text from both desktop message forms without logging attachment data."""
    pieces = []
    attachment = False
    for i, part in enumerate(content):
        if not isinstance(part, dict):
            continue
        if i < len(kinds) and isinstance(kinds[i], str) and not kinds[i].startswith('user.'):
            continue
        kind = part.get('type')
        if kind in ('input_image', 'image', 'local_image', 'input_file'):
            attachment = True
            continue
        if kind not in ('text', 'input_text') or not isinstance(part.get('text'), str):
            continue
        text = part['text'].strip()
        if text.startswith(('<environment_context>', '<external_codex_apps_', '<subagent_notification>', '<turn_aborted>')):
            continue
        if text == '</image>' or re.fullmatch(r'<image\b[^>]*>', text):
            continue
        if text.startswith('# Files mentioned by the user:'):
            attachment = True
            parts = re.split(r'(?m)^## My request:[ \t]*(?:\r?\n|$)', text, maxsplit=1)
            text = parts[1].strip() if len(parts) == 2 else ''
        if text.startswith('<send_user_message_question_reply>'):
            raw = text.removeprefix('<send_user_message_question_reply>').removesuffix('</send_user_message_question_reply>').strip()
            try:
                replies = json.loads(raw)
            except ValueError:
                continue
            if isinstance(replies, list):
                pieces.extend(r['answer'].strip() for r in replies if isinstance(r, dict) and isinstance(r.get('answer'), str) and r['answer'].strip())
            continue
        if text:
            pieces.append(text)
    return ' '.join(' '.join(pieces).split()) or ('已发送附件' if attachment else '')


@dataclass(frozen=True)
class RequestCheckpoint:
    at: float
    total: dict
    usage: dict


class SessionTelemetry:
    def __init__(self,path,session):
        self.path=Path(path) if not isinstance(path,(list,tuple)) else Path(path[0])
        self.paths=[Path(p) for p in path] if isinstance(path,(list,tuple)) else [self.path]
        self.session=session;self.offsets={};self.file_states={}
        self.prompt='';self.turn=None;self.started=None;self.active=False;self.model='未知模型'
        self.totals=None;self.snapshot_at=None;self.snapshot_source=None;self.latest_native=None;self.native_at=None
        self.last_exact=None;self.changed=False;self.requests={};self.turns={};self.snapshots=set()
        self.rejected_records=0;self.last_completed=None
        self.rate_limits=None;self.rate_limits_at=None
        self.previous_native=None;self.file_signatures={}
        self.recent_revision=0;self.recent_cache=None;self.recent_cache_revision=-1
        self.read_warning=None
        self.forked_from = None
        self.parent_thread = None
        self.inherited_snapshot = False
        self.pending_write = False
        self.price_epoch = object()
        self.price_revision = 0
        self.price_models = set()
        self.model_at = None
        self.price_settings = []
        self.request_checkpoint = None
        self.native_change_at = self.previous_native_change_at = self.native_change_usage = None

    def _turn(self,ident):
        return self.turns.setdefault(ident,{'start':None,'end':None,'duration_ms':None,'failed':False,
                                         'fallback':zero(),'canonical':zero(),'requests':set(),'complete':False,
                                         'rejected_usage':False,'request_times':[],'reported_usage':None,'reported_at':None,
                                         'fallback_complete':True,'fallback_verified':True,'fallback_observed':False,'elapsed_anchor':None,
                                         'revision':0,'performance_cache':None,'completion_conflict':False,
                                         'price_contexts':[], 'price_requests':{}, 'price_fallback':[], 'questions':{},
                                         'unmeasured_requests':{}, 'anonymous_requests':False})

    def _remember_question(self, p, content, at, context_turn):
        meta = p.get('internal_chat_message_metadata_passthrough')
        meta = meta if isinstance(meta, dict) else {}
        explicit = p.get('turn_id') or meta.get('turn_id')
        ident = explicit or context_turn or (self.turn if self.active else None)
        if not ident:
            return
        row = self.turns.get(ident)
        if not explicit and row and row['end'] is not None and (at is None or at > row['end']):
            return
        kinds = meta.get('content_item_kinds')
        question = _user_question(content, kinds if isinstance(kinds, list) else ())
        if question:
            questions = self._turn(ident)['questions']
            when = at if at is not None else float('inf')
            if question not in questions or when < questions[question]:
                questions[question] = when
                self.price_revision += 1

    def _touch(self,row):
        row['revision']+=1;row['performance_cache']=None
        self.price_revision += 1
        if row['complete']:self.recent_revision+=1

    def _price_context(self, ident, p, at, *, thread_wide=False):
        model, tier, effort = price_identity(p)
        if not (model or tier or effort):
            return
        if model:
            self.price_models.add(model)
            if self.model_at is None or (at or 0) >= self.model_at:
                self.model, self.model_at = model, at or 0
        if thread_wide or ident:
            contexts = self.price_settings if thread_wide else self._turn(ident)['price_contexts']
            context = (at or 0, model, tier, effort)
            if context not in contexts:
                contexts.append(context)
                contexts.sort(key=lambda item: item[0])
                self.price_revision += 1

    def _record_native_total(self, total, at):
        if self.native_at is not None and at < self.native_at:
            return
        if self.latest_native != total:
            self.previous_native_change_at = self.native_change_at
            self.native_change_at = at
            self.native_change_usage = ({k: total[k] - self.latest_native[k] for k in FIELDS}
                                        if self.latest_native is not None else None)
        self.latest_native, self.native_at = total, at
        self._select_thread_total()

    def _select_thread_total(self):
        request = self.request_checkpoint
        total, at, source = self.latest_native, self.native_at, 'token_count.total_token_usage'
        if request:
            # After compaction a token_count can echo a request on a smaller baseline.
            # A further, unmatched advance is independent evidence of additional usage.
            use_request = (total is None or request.total == total or
                           (request.at > at and difference(total, request.total) is None))
            if not use_request and usage({k: request.total[k] - total[k] for k in FIELDS}) is not None:
                paired = (self.previous_native_change_at is not None
                          and self.previous_native_change_at <= request.at
                          and self.native_change_usage == request.usage)
                use_request = self.native_change_at <= request.at or paired
            if use_request:
                total, at, source = request.total, request.at, 'token_usage_record.thread_token_usage'
        if self.totals != total:
            self.price_revision += 1
        self.totals, self.snapshot_at, self.snapshot_source = total, at, source

    def _rebuild(self):
        replacement=SessionTelemetry(self.paths,self.session)
        self.__dict__.update(replacement.__dict__)
        return self.poll()

    @property
    def outputs(self):return self.turn_usage()['output_tokens']

    @property
    def observed_output(self):
        """Keep a measured zero distinct from a new turn with no usage record yet."""
        row = self.turns.get(self.turn)
        if row and (row['requests'] or row['reported_usage'] is not None or row['fallback_observed']):
            return self.outputs
        return None

    @property
    def reasoning(self):return self.turn_usage()['reasoning_output_tokens']

    def turn_usage(self,ident=None):
        state=self.turns.get(ident or self.turn)
        if not state:return zero()
        if not state['requests']:
            return state['fallback']
        # Current output/speed must never be inferred from a thread snapshot alone.
        return reconcile(state['canonical'], state['reported_usage'], None)[0]

    def turn_integrity(self, ident):
        row = self.turns[ident]
        if row['rejected_usage'] or row['unmeasured_requests']:
            return 'partial'
        if not row['requests']:
            return 'aggregate' if row['fallback_observed'] else 'unknown'
        _, partial = reconcile(row['canonical'], row['reported_usage'], row['fallback'], row['fallback_complete'] and row['fallback_verified'])
        return 'partial' if partial or row['anonymous_requests'] else 'complete'

    def accounting(self):
        totals = zero()
        states = set()
        for ident, row in self.turns.items():
            quality = self.turn_integrity(ident)
            if quality == 'unknown':
                continue
            states.add(quality)
            values = (reconcile(row['canonical'], row['reported_usage'], row['fallback'], row['fallback_complete'] and row['fallback_verified'])[0]
                      if row['requests'] else row['fallback'])
            for key in FIELDS:
                totals[key] += values[key]
        if self.pending_write or self.read_warning or self.rejected_records or 'partial' in states:
            integrity = 'partial'
        elif 'aggregate' in states:
            integrity = 'aggregate'
        elif not states:
            integrity = 'unknown'
        elif not self.forked_from and self.totals and totals['total_tokens'] != self.totals['total_tokens']:
            integrity = 'partial'
        else:
            integrity = 'complete'
        return dict(integrity=integrity, history=self.totals, local=totals if states else None,
                    forked_from=self.forked_from, parent_thread=self.parent_thread)


    def poll(self):
        pending=[];self.changed=False;available=0
        pending_before = self.pending_write
        lost_source = False
        unobserved_mirrors=set()
        if self.read_warning and self.read_warning.startswith('部分日志'):self.read_warning=None
        for path in self.paths:
            key=str(path)
            try:stat=path.stat();size=stat.st_size
            except OSError as exc:
                if isinstance(exc,FileNotFoundError) and key not in self.file_signatures and foreign_rollout_name(path,self.session):
                    unobserved_mirrors.add(path)
                    continue
                if isinstance(exc, FileNotFoundError) and key in self.file_signatures:
                    lost_source = True
                self.read_warning='部分日志不可读 · 将自动重试'
                continue
            available+=1
            offset=self.offsets.get(key,0)
            signature=(stat.st_ino,size,stat.st_mtime_ns)
            previous=self.file_signatures.get(key)
            if previous==signature:continue
            if size<offset or (previous and (previous[0]!=signature[0] or (previous[1]==size and previous[2]!=signature[2]))):
                # A rewritten/truncated source requires rebuilding derived state, never adding it twice.
                return self._rebuild()
            state=self.file_states.setdefault(key,{'owner':None,'turn':None,'fork_at':None})
            with path.open('rb') as stream:
                stream.seek(offset)
                while True:
                    pos=stream.tell();line=stream.readline()
                    if not line or not line.endswith(b'\n'):
                        self.offsets[key]=pos
                        state['partial_line'] = bool(line)
                        break
                    head=line[:260]
                    if not any(t in head for t in (b'"session_meta"',b'"event_msg"',b'"turn_context"',b'"token_usage_record"',b'"response_item"')):continue
                    if b'"response_item"' in head and not (b'"role": "user"' in line[:500] or b'"role":"user"' in line[:500]):continue
                    try:obj=json.loads(line)
                    except ValueError:
                        self.read_warning='日志含损坏记录 · 已跳过';continue
                    if not isinstance(obj,dict) or not isinstance(obj.get('payload'),dict):
                        self.read_warning='日志格式异常 · 已跳过';continue
                    payload=obj.get('payload') or {};typ=obj.get('type')
                    if not belongs_to_rollout(state, obj):
                        if typ == 'session_meta' and state.get('owner') == self.session:
                            self.parent_thread = state.get('parent')
                            self.forked_from = state.get('fork') if not self.parent_thread else None
                        continue
                    if state.get('owner') and state['owner'] != self.session:
                        continue
                    if typ=='turn_context':state['turn']=payload.get('turn_id') or state['turn']
                    if payload.get('type') in ('task_started','turn_started'):state['turn']=payload.get('turn_id') or state['turn']
                    pending.append((timestamp(obj.get('timestamp')) or 0,obj.get('ordinal') or 0,obj,state['turn']))
            self.file_signatures[key]=signature
        if not available:raise FileNotFoundError('对话日志不存在或不可读')
        if lost_source:
            # Recompute from remaining mirrors so a vanished file cannot keep stale totals alive.
            self._rebuild()
            self.read_warning = '部分日志不可读 · 将自动重试'
            return self
        self.pending_write = any(s.get('partial_line') for s in self.file_states.values())
        if pending_before != self.pending_write:
            self.price_revision += 1
        if unobserved_mirrors:
            self.paths=[p for p in self.paths if p not in unobserved_mirrors]
        for _,_,obj,turn in sorted(pending,key=lambda r:(r[0],r[1])):
            try:self.consume(obj,turn)
            except (TypeError,ValueError,AttributeError,KeyError):
                self.read_warning='日志格式异常 · 数据可能不完整'
                row=self._turn(turn or self.turn or 'unknown');row['rejected_usage']=True;self._touch(row)
        return self

    def consume(self,obj,context_turn=None):
        p=obj.get('payload') or {};typ=obj.get('type');at=timestamp(obj.get('timestamp'))
        if p.get('thread_id') and p['thread_id']!=self.session:return
        if typ=='response_item' and p.get('role')=='user':
            content = p.get('content') or []
            self._remember_question(p, content, at, context_turn)
            prompt='\n'.join(c['text'] for c in content if isinstance(c,dict) and c.get('type') in ('input_text','text') and isinstance(c.get('text'),str))
            if prompt.startswith('<send_user_message_question_reply>'):
                match=re.search(r'"answer"\s*:\s*"([^"]+)"',prompt)
                if match:prompt=match.group(1)
            if prompt and not prompt.startswith(('<environment_context>','<external_codex_apps_open_page>')):
                if len(re.sub(r'\s+','',prompt))>=12 or not self.prompt:self.prompt=prompt
            return
        if typ == 'turn_context':
            ident = p.get('turn_id') or context_turn or self.turn
            self._price_context(ident, p, at)
            # Preserve the selected target separately from billed or rerouted models.
            if ident:
                row = self._turn(ident)
                model, _, effort = price_identity(p)
                if (at or 0) >= row.get('selection', (0,))[0]:
                    row['selection'] = (at or 0, model, effort)
            return
        if typ=='event_msg':
            kind=p.get('type');ident=p.get('turn_id') or context_turn or self.turn or 'unknown'
            if kind == 'user_message':
                parts = [dict(type='text', text=p.get('message', ''))]
                if p.get('images') or p.get('local_images'):
                    parts.append(dict(type='input_image'))
                self._remember_question(p, parts, at, context_turn)
                return
            if kind == 'item_completed':
                item = p.get('item') or {}
                if item.get('type') in ('UserMessage', 'userMessage', 'user_message'):
                    self._remember_question(p, item.get('content') or [], at, context_turn)
                return
            if kind == 'thread_settings_applied':
                settings = p.get('thread_settings')
                if isinstance(settings, dict) and at is not None:
                    self._price_context(None, settings, at, thread_wide=True)
                return
            if kind == 'model_reroute' and p.get('to_model'):
                self._price_context(ident, dict(p, model=p['to_model']), at)
                return
            if kind in ('task_started','turn_started'):
                row=self._turn(ident)
                if at is not None:
                    first=min(row['start'],at) if row['start'] is not None else at
                    if first!=row['start']:
                        row['start']=first;row['elapsed_anchor']=(time.time()-first,time.monotonic());self._touch(row)
                current=self.turns.get(self.turn,{})
                if self.turn is None or at is None or at>=(current.get('start') or 0):
                    self.turn=ident;self.started=obj.get('timestamp');self.active=not row['complete']
                return
            if kind in ('task_complete','task_completed','turn_complete','turn_completed','turn_aborted'):
                row=self._turn(ident);row['complete']=True;row['failed'] |= kind=='turn_aborted' or p.get('error') is not None
                if at is not None:row['end']=max(row['end'],at) if row['end'] is not None else at
                duration=p.get('duration_ms')
                if isinstance(duration,int) and not isinstance(duration,bool) and duration>0:
                    if row['duration_ms'] is not None and row['duration_ms']!=duration:row['completion_conflict']=True
                    row['duration_ms']=duration
                self._touch(row)
                if ident==self.turn:self.active=False
                if not row['failed'] and (self.last_completed is None or (at or 0)>=(self.turns[self.last_completed]['end'] or 0)):self.last_completed=ident
                return
            if kind!='token_count':return
            if isinstance(p.get('rate_limits'),dict) and at is not None and (self.rate_limits_at is None or at>=self.rate_limits_at):
                self.rate_limits=p['rate_limits'];self.rate_limits_at=at
            info=p.get('info') or {};total=usage(info.get('total_token_usage'));last=usage(info.get('last_token_usage'))
            if total is None:return
            self._record_native_total(total, at or 0)
            # Older mirrors cannot advance a counter. Adjacent equal counters charge zero.
            previous=self.previous_native
            if previous and (at is None or (previous['at'] is not None and at<previous['at'])):return
            if previous and total==previous['usage']:return
            total_has_reasoning = 'reasoning_output_tokens' in info['total_token_usage']
            last_has_reasoning = last is not None and 'reasoning_output_tokens' in info['last_token_usage']
            self.previous_native=dict(at=at,usage=total,turn=ident,has_reasoning=total_has_reasoning)
            # A fork's first snapshot can simply repeat the parent's last response.
            # Retain it as history and use it as the baseline for future deltas.
            if self.forked_from and previous is None:
                self.inherited_snapshot = True
                return
            row=self._turn(ident);delta=None;complete=True
            if previous:
                has_reasoning = total_has_reasoning and previous['has_reasoning']
                delta={k:total[k]-previous['usage'][k] for k in FIELDS}
                if not has_reasoning:
                    delta['reasoning_output_tokens'] = 0
                if any(v<0 for v in delta.values()) or usage(delta) is None:
                    delta=last if last and all(last[k]<=total[k] for k in ('input_tokens','output_tokens')) else None
                    has_reasoning = last_has_reasoning
                    complete=False
                elif previous['turn']!=ident and (row['start'] is None or previous['at'] is None or previous['at']>row['start']):
                    complete=False
            else:
                delta=last;complete=last==total
                has_reasoning = last_has_reasoning
            if delta is None:complete=False
            row['fallback_complete'] &= complete
            row['fallback_verified'] &= bool(delta and last and delta['total_tokens'] == last['total_tokens'])
            row['fallback_observed'] |= delta is not None
            if delta:
                model, tier, effort = price_identity({**info, **p})
                if not has_reasoning and last_has_reasoning and all(delta[k] == last[k] for k in ('input_tokens','cached_input_tokens','output_tokens')):
                    delta['reasoning_output_tokens'] = last['reasoning_output_tokens']
                    has_reasoning = True
                row['price_fallback'].append((delta, at, model, tier, effort, has_reasoning))
                if model:self.price_models.add(model)
                for k in FIELDS:row['fallback'][k]+=delta[k]
                self.changed=True
            self._touch(row)
            return
        if typ!='token_usage_record':return
        if p.get('thread_id') and p['thread_id']!=self.session:return
        ident=p.get('turn_id') or context_turn or self.turn or 'unknown'
        row = self._turn(ident)
        rid = p.get('response_id')
        rid = rid if isinstance(rid, str) and rid else None
        model, tier, effort = price_identity(p)
        if model:
            self.price_models.add(model)
        values=usage(p.get('usage'))
        if values is None:
            self.rejected_records += 1
            if rid:
                if rid not in row['requests']:
                    row['unmeasured_requests'].setdefault(rid, (at, model, tier, effort))
            else:
                row['rejected_usage'] = True
            self._touch(row)
            return
        if rid is None:
            row['anonymous_requests'] = True
            rid = hashlib.sha256(json.dumps([obj.get('timestamp'),values,ident],sort_keys=True).encode()).hexdigest()
        key = (ident, rid)
        pending = row['unmeasured_requests'].pop(rid, None)
        if pending:
            old_at, old_model, old_tier, old_effort = pending
            model, tier, effort = model or old_model, tier or old_tier, effort or old_effort
        else:
            old_at = None
        has_reasoning = 'reasoning_output_tokens' in p['usage']
        if key in self.requests:
            old_at, old_model, old_tier, old_effort, old_has_reasoning = row['price_requests'][rid]
            prior = self.requests[key]
            if any(prior[k] != values[k] for k in FIELDS if k != 'reasoning_output_tokens' or (old_has_reasoning and has_reasoning)):
                self.rejected_records+=1;row['rejected_usage']=True;self._touch(row);return
            if not old_has_reasoning and has_reasoning:
                row['canonical']['reasoning_output_tokens'] += values['reasoning_output_tokens'] - prior['reasoning_output_tokens']
                self.requests[key] = values
                if self.last_exact and self.last_exact['response_id'] == rid:
                    self.last_exact['reasoning_output_tokens'] = values['reasoning_output_tokens']
                self._touch(row)
            enriched = (old_at if old_at is not None else at, old_model or model, old_tier or tier,
                        old_effort or effort, old_has_reasoning or has_reasoning)
            if row['price_requests'][rid] != enriched:
                row['price_requests'][rid] = enriched
                self.price_revision += 1
        else:
            row['price_requests'][rid] = (old_at if old_at is not None else at, model, tier, effort, has_reasoning)
            self.requests[key]=values;row['requests'].add(rid)
            row['request_times'].append(at)
            for k in FIELDS:row['canonical'][k]+=values[k]
            self.last_exact={'response_id':rid,'timestamp':obj.get('timestamp'),**values};self.changed=True
            self._touch(row)
        reported=usage(p.get('turn_token_usage'))
        if reported is not None and (row['reported_usage'] is None or
                                     reported['total_tokens'] >= row['reported_usage']['total_tokens']):
            if row['reported_usage']!=reported:self._touch(row)
            row['reported_usage']=reported;row['reported_at']=at or 0
        total=usage(p.get('thread_token_usage'))
        if total is not None and (self.request_checkpoint is None or (at or 0) >= self.request_checkpoint.at):
            checkpoint = RequestCheckpoint(at or 0, total, values)
            if checkpoint != self.request_checkpoint:
                self.request_checkpoint = checkpoint
                self.price_revision += 1
                self._select_thread_total()

    def performance(self,now=None):
        explicit_now=now
        now=time.time() if now is None else now
        # A failed current turn must stay unknown rather than showing a previous turn's rate.
        ident=self.turn or self.last_completed
        row=self.turns.get(ident)
        result={'tokens_per_second':None,'kind':'unavailable','turn_id':ident,'output_tokens':0,
                'duration_ms':None,'generation_tokens_per_second':None,'includes_tools_and_wait':True}
        if not row:return result
        if not row['requests'] and not row['fallback']['total_tokens']:return result
        output=self.turn_usage(ident)['output_tokens'];result['output_tokens']=output
        if row['failed'] or row['rejected_usage'] or row['unmeasured_requests']:return result
        if self.active:
            if row['start'] is None or not (row['requests'] or row['fallback']['total_tokens']):return result
            seconds=now-row['start']
            if explicit_now is None and row['elapsed_anchor']:
                elapsed,anchor=row['elapsed_anchor'];seconds=elapsed+time.monotonic()-anchor
            if seconds<=0:return result
            if row['requests'] and any(t is None or t<row['start'] or t>row['start']+seconds+5 for t in row['request_times']):return result
            result.update(tokens_per_second=output/seconds,kind='recorded_lower_bound',duration_ms=round(seconds*1000))
        else:return self.completed_performance(ident)
        return result

    def completed_performance(self,ident):
        """Validate a historical turn independently of whether the current turn is active."""
        row=self.turns.get(ident)
        if row and row['performance_cache'] is not None:return dict(row['performance_cache'])
        result={'tokens_per_second':None,'kind':'unavailable','turn_id':ident,'output_tokens':0,
                'duration_ms':None,'generation_tokens_per_second':None,'includes_tools_and_wait':True}
        if not row:return result
        if not row['requests'] and not row['fallback']['total_tokens']:return result
        output=self.turn_usage(ident)['output_tokens'];result['output_tokens']=output
        if (not row['complete'] or row['failed'] or row['rejected_usage'] or row['unmeasured_requests']
                or row['completion_conflict'] or not row['duration_ms']):return result
        if not row['requests'] and not row['fallback_complete']:return result
        if row['requests'] and self.turn_integrity(ident) == 'partial':
            # An unrelated thread counter jump must not override measured turn output.
            if row['reported_usage'] or row['anonymous_requests'] or row['fallback_verified']:
                return result
        if row['requests'] and any(t is None or row['end'] is None or t>row['end'] or (row['start'] is not None and t<row['start']) for t in row['request_times']):return result
        result.update(tokens_per_second=output*1000/row['duration_ms'],kind='completed_turn',duration_ms=row['duration_ms'])
        row['performance_cache']=dict(result)
        return result

    def recent_average(self):
        """Latest two finished turns only: sum(output) / sum(official duration).

        A failed/incomplete sample stays in the two-turn window and makes it
        unknown; never backfill an older good turn or include the active turn.
        """
        if self.recent_cache_revision==self.recent_revision and self.recent_cache is not None:return deepcopy(self.recent_cache)
        selected=nlargest(2,((ident,row) for ident,row in self.turns.items() if row['complete']),
                          key=lambda item:(item[1]['end'] if item[1]['end'] is not None else item[1]['start'] or 0,
                                           item[1]['start'] or 0,item[0]))[::-1]
        result=dict(tokens_per_second=None,kind='unavailable',turn_ids=[ident for ident,_ in selected],
                    required_turns=2,completed_turns=len(selected),output_tokens=0,duration_ms=None,
                    includes_tools_and_wait=True,generation_tokens_per_second=None,
                    method='sum_output_over_sum_duration',reason='insufficient_turns',invalid_turn_ids=[])
        if len(selected)<2:return self._save_average(result)
        samples=[self.completed_performance(ident) for ident,_ in selected]
        invalid=[s['turn_id'] for s in samples if s['tokens_per_second'] is None]
        if invalid:
            result.update(reason='invalid_turn_sample',invalid_turn_ids=invalid);return self._save_average(result)
        output=sum(s['output_tokens'] for s in samples);duration=sum(s['duration_ms'] for s in samples)
        result.update(tokens_per_second=output*1000/duration,kind='completed_turn_average',
                      output_tokens=output,duration_ms=duration,reason=None)
        return self._save_average(result)

    def _save_average(self,result):
        self.recent_cache=deepcopy(result);self.recent_cache_revision=self.recent_revision
        return result
