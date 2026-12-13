"""Read-only desktop routing. Never infer a conversation from log recency."""
import json
import os
import re
import struct
import threading
import time
import uuid

UUID=re.compile(r'^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$',re.I)

def normalized(value):return re.sub(r'\s+','',value or '').casefold()

def chat_document_title(frame):
    title = normalized(frame.get('document_title'))
    return '' if title in ('codex', 'chatgpt') else title


def current_title_matches(sessions, titles):
    return [s for s in sessions if normalized(s.get('name')) in titles]


def title_owners(candidates):
    """An unused attached draft inherits its parent's name until it starts a chat."""
    owners = {s['id']: normalized(s.get('name')) for s in candidates
              if not s.get('empty_attachment_parent')}
    return {s['id'] for s in candidates
            if owners.get(s.get('empty_attachment_parent')) != normalized(s.get('name'))}


def needs_chat_selection(status):
    return (status or '').startswith(('同名对话待识别', '同名标识冲突'))

class ActiveRoutes:
    def __init__(self):self.connected=False;self.routes={};self.version=0
    def reset(self,connected):
        if self.connected == connected and not self.routes:
            return False
        self.connected = connected
        self.routes.clear()
        self.version += 1
        return True
    def consume(self,message):
        if message.get('type')!='broadcast':return False
        method=message.get('method');p=message.get('params') or {}
        before=dict(self.routes)
        if method=='thread-stream-following-changed':
            ident=p.get('conversationId');client=message.get('sourceClientId');host=p.get('hostId')
            if not isinstance(ident,str) or not UUID.fullmatch(ident) or not client or not host:return False
            key=(client,host)
            if p.get('following') is True:self.routes[key]=ident.lower()
            elif p.get('following') is False and self.routes.get(key)==ident.lower():self.routes.pop(key,None)
        elif method=='client-status-changed' and p.get('status')=='disconnected':
            self.routes={k:v for k,v in self.routes.items() if k[0]!=p.get('clientId')}
        if before!=self.routes:self.version+=1;return True
        return False
    def snapshot(self):return dict(connected=self.connected,ids=sorted(set(self.routes.values())),version=self.version)

def resolve_thread(frame,sessions,ipc):
    """The active window's unique header outranks IPC, which can retain cached routes."""
    document = chat_document_title(frame)
    headers = {normalized(v) for v in frame.get('headers', []) if v}
    titles = {document} if document else headers.copy()
    window_title = normalized(frame.get('title'))
    if not document and window_title not in ('', 'codex', 'chatgpt'):
        titles.add(window_title)
    candidates = current_title_matches(sessions, titles)
    current = bool(candidates)
    if not candidates:
        candidates = [s for s in sessions if any(normalized(alias) in titles for alias in s.get('aliases', []))]
    matches={s['id'] for s in candidates}
    ids=set(ipc.get('ids',[])) if ipc.get('connected') else set()
    if len(matches)>1:
        lines={normalized(v) for v in frame.get('text','').splitlines()}
        anchored={s['id'] for s in candidates if any(a in lines for a in s.get('anchors',[]))}
        if len(anchored)==1:return next(iter(anchored)),'同名对话 · 消息锚点已校验'
        mapped=frame.get('mapped_thread')
        native=(matches & ids)-set(frame.get('ipc_conflicts',[]))
        if mapped in matches:
            if len(native)==1 and mapped not in native:return None,'同名标识冲突 · 右键可手动固定'
            return mapped,'同名对话 · 页面标识已校验'
        if len(native)==1:return next(iter(native)),'同名对话 · IPC 标识已校验'
        if current and not native and not anchored:
            owners = title_owners(candidates)
            if len(owners)==1:
                return next(iter(owners)),'同名对话 · 已排除空白附属对话'
        return None,'同名对话待识别 · 右键可手动固定'
    if len(matches)==1:
        ident=next(iter(matches))
        return ident,'当前窗口标题已校验'
    if document or headers:return None,'等待当前对话的本地记录'
    if len(ids)==1:return next(iter(ids)),'本地 IPC 对话已同步'
    return None,'正在识别当前对话'

def dock_position(frame,width,height):
    left=frame['x'];top=frame['y'];right=left+frame['width'];bottom=top+frame['height']
    work=frame.get('work') or [left,top,right,bottom]
    left=max(left,work[0]);top=max(top,work[1]);right=min(right,work[2]);bottom=min(bottom,work[3])
    return (max(left+8,right-width-28),max(top+48,bottom-height-max(24,round(frame['height']*.06))))

def read_exact(stream,size):
    data=bytearray()
    while len(data)<size:
        block=stream.read(min(size-len(data),65536))
        if not block:raise EOFError('IPC disconnected')
        data.extend(block)
    return bytes(data)

def read_message(stream):
    size=struct.unpack('<I',read_exact(stream,4))[0]
    if size==0 or size>256*1024*1024:raise ValueError('Invalid IPC frame')
    if size>4*1024*1024:
        remaining=size
        while remaining:
            chunk=min(remaining,65536);read_exact(stream,chunk);remaining-=chunk
        return None
    try:return json.loads(read_exact(stream,size))
    except (ValueError,UnicodeError):return None

class IPCMonitor:
    """Only initialize + observe routing broadcasts; no model or conversation mutations."""
    def __init__(self,callback):
        self.callback=callback;self.stopped=threading.Event();self.stream=None;self.router=ActiveRoutes()
    def publish(self):self.callback(self.router.snapshot())
    def start(self):
        if os.name=='nt':threading.Thread(target=self.run,daemon=True).start()
    def run(self):
        delay=.35
        while not self.stopped.is_set():
            try:
                with open(r'\\.\pipe\codex-ipc','r+b',buffering=0) as stream:
                    self.stream=stream
                    if self.router.reset(True):self.publish()
                    delay=.35
                    message=dict(type='request',requestId=str(uuid.uuid4()),sourceClientId='initializing-client',version=0,
                                 method='initialize',params={'clientType':'codex-usage-meter'})
                    payload=json.dumps(message,separators=(',',':')).encode()
                    stream.write(struct.pack('<I',len(payload))+payload)
                    while not self.stopped.is_set():
                        event=read_message(stream)
                        if isinstance(event,dict) and self.router.consume(event):self.publish()
            except (OSError,EOFError,ValueError):pass
            finally:
                self.stream=None
                if self.router.reset(False):self.publish()
            self.stopped.wait(delay);delay=min(5,delay*2)
    def close(self):
        self.stopped.set()
        # The reader is a daemon. Avoid blocking Tk while a native pipe read completes.
