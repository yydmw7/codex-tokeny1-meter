"""Offline account-boundary detection. Auth files are stat'ed, never opened."""
from datetime import datetime,timezone
import json
import math
from pathlib import Path

def auth_signature(home):
    try:
        s=(Path(home)/'auth.json').stat()
        return (s.st_ino,s.st_mtime_ns,s.st_ctime_ns,s.st_size)
    except OSError:return None

class AccountBoundary:
    def __init__(self,home):
        self.home=Path(home);self.signature=auth_signature(home);self.generation=0
        self.not_before=self.signature[1]/1e9 if self.signature else float('inf')
    def poll(self,now):
        current=auth_signature(self.home)
        if current==self.signature:return False
        self.signature=current;self.generation+=1
        self.not_before=max(now,current[1]/1e9) if current else float('inf')
        return True

def timestamp(value):
    try:return datetime.fromisoformat(value.replace('Z','+00:00')).timestamp()
    except (AttributeError,ValueError):return None

def windows(raw):
    result=[]
    if not isinstance(raw,dict):return result
    for key in ('primary','secondary'):
        value=raw.get(key)
        if not isinstance(value,dict):continue
        used=value.get('used_percent',value.get('usedPercent'));minutes=value.get('window_minutes',value.get('windowDurationMins'))
        reset=value.get('resets_at',value.get('resetsAt'))
        if isinstance(used,bool) or not isinstance(used,(int,float)) or not math.isfinite(used) or not 0<=used<=100:continue
        if not isinstance(minutes,(int,float)) or isinstance(minutes,bool) or minutes<=0:continue
        result.append(dict(name=key,used_percent=used,remaining_percent=100-used,window_minutes=minutes,resets_at=reset))
    return result

def snapshot(raw,at,not_before,now,*,allow_last_observation=False):
    if not isinstance(raw,dict) or at is None or at<not_before or at>now+5:return None
    parsed=windows(raw)
    if not parsed:return None
    # A reset time is a freshness boundary, not proof the quota has refilled.
    if allow_last_observation:
        # A dated reading remains useful until that particular window resets.
        parsed = [w for w in parsed if (math.isfinite(w['resets_at']) and w['resets_at'] > now
                  if type(w['resets_at']) in (float, int) else now-at <= 600)]
        if not parsed:return None
    elif now-at>600 or any(isinstance(w['resets_at'],(int,float)) and w['resets_at']<=now for w in parsed):
        return None
    return dict(observed_at=datetime.fromtimestamp(at,timezone.utc).isoformat(),source='local_session_rate_limit_snapshot',
                live=False,limits=[dict(bucket=raw.get('limit_id') or 'codex',plan=raw.get('plan_type'),windows=parsed)],usage=None,errors={})

def read_local_limits(home,now=None):
    import time
    now=time.time() if now is None else now
    boundary=AccountBoundary(home);best=None;best_at=0
    # Bounded tail reads inspect usage events only; do not open credentials or start any service.
    paths=[p for folder in ('sessions','archived_sessions') for p in (Path(home)/folder).rglob('*.jsonl')]
    paths.sort(key=lambda p:p.stat().st_mtime,reverse=True)
    for p in paths[:24]:
        try:
            with p.open('rb') as f:
                size=p.stat().st_size;start=max(0,size-512*1024);f.seek(start)
                if start:f.readline()
                lines=f.read().splitlines(keepends=True)
            for line in lines:
                if not line.endswith(b'\n') or b'"token_count"' not in line:continue
                try:r=json.loads(line)
                except (ValueError,UnicodeError):continue
                payload=r.get('payload') or {}
                if r.get('type')!='event_msg' or payload.get('type')!='token_count':continue
                at=timestamp(r.get('timestamp'));value=snapshot(payload.get('rate_limits'),at,boundary.not_before,now)
                if value and at>=best_at:best=value;best_at=at
        except OSError:continue
    if auth_signature(home)!=boundary.signature:best=None
    return best or dict(observed_at=datetime.fromtimestamp(now,timezone.utc).isoformat(),source='local_session_rate_limit_snapshot',live=False,
                        limits=None,usage=None,errors={'limits':'无当前登录状态之后的有效额度快照；等待 Codex 自己记录，不启动登录或账户服务。'})
