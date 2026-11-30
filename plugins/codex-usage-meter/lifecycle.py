"""Windows desktop lifecycle: a small logon watcher starts/stops only our widget tree."""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

RUN_NAME='CodexUsagePixelMeter'

def runtime_dir():
    base=Path(os.environ.get('LOCALAPPDATA',str(Path.home()/'.local/share')))
    target=base/'CodexUsagePixelMeter'
    if target.exists():return target.resolve()
    # Store-packaged Codex can redirect AppData writes. Native Task Scheduler needs
    # the physical path, and uninstall from a normal terminal must find it too.
    for candidate in (base/'Packages').glob('OpenAI.Codex_*/LocalCache/Local/CodexUsagePixelMeter'):
        if (candidate/'config.json').exists():return candidate.resolve()
    return target

def desktop_windows():
    if os.name!='nt':return []
    u=ctypes.WinDLL('user32',use_last_error=True);k=ctypes.WinDLL('kernel32',use_last_error=True)
    u.GetWindow.argtypes=[wintypes.HWND,wintypes.UINT];u.GetWindow.restype=wintypes.HWND
    u.IsWindowVisible.argtypes=[wintypes.HWND];u.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    u.GetClassNameW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    u.GetWindowTextW.argtypes=[wintypes.HWND,wintypes.LPWSTR,ctypes.c_int]
    k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];k.OpenProcess.restype=wintypes.HANDLE
    k.QueryFullProcessImageNameW.argtypes=[wintypes.HANDLE,wintypes.DWORD,wintypes.LPWSTR,ctypes.POINTER(wintypes.DWORD)]
    k.CloseHandle.argtypes=[wintypes.HANDLE]
    result=[];paths={}
    @ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    def visit(hwnd,_):
        if not u.IsWindowVisible(hwnd) or u.GetWindow(hwnd,4):return True
        cls=ctypes.create_unicode_buffer(256);u.GetClassNameW(hwnd,cls,256)
        if cls.value!='Chrome_WidgetWin_1':return True
        title=ctypes.create_unicode_buffer(512);u.GetWindowTextW(hwnd,title,512)
        if title.value not in ('ChatGPT','Codex') and not title.value.startswith('Codex '):return True
        pid=wintypes.DWORD();u.GetWindowThreadProcessId(hwnd,ctypes.byref(pid))
        if pid.value not in paths:
            handle=k.OpenProcess(0x1000,False,pid.value);path=''
            if handle:
                buf=ctypes.create_unicode_buffer(32768);size=wintypes.DWORD(len(buf))
                if k.QueryFullProcessImageNameW(handle,0,buf,ctypes.byref(size)):path=buf.value.casefold()
                k.CloseHandle(handle)
            paths[pid.value]=path
        path=paths[pid.value]
        if ('openai.codex' in path or '\\openai\\codex\\' in path) and Path(path).name in ('chatgpt.exe','codex.exe'):
            result.append(dict(hwnd=int(hwnd),pid=pid.value))
        return True
    u.EnumWindows(visit,0)
    return result

class LifecyclePolicy:
    def __init__(self,grace=2):self.session=False;self.absent_since=None;self.grace=grace
    def sample(self,present,now):
        if present:
            self.absent_since=None
            if not self.session:self.session=True;return 'start'
        else:
            if self.absent_since is None:self.absent_since=now
            if self.session and now-self.absent_since>=self.grace:self.session=False;return 'stop'
        return None

class KillJob:
    """Close/terminate this job to reclaim the widget and its collector subprocesses."""
    def __init__(self,process):
        self.handle=None
        if os.name!='nt':return
        k=self.k=ctypes.WinDLL('kernel32',use_last_error=True)
        class Basic(ctypes.Structure):
            _fields_=[('a',ctypes.c_int64),('b',ctypes.c_int64),('flags',wintypes.DWORD),('min',ctypes.c_size_t),('max',ctypes.c_size_t),('count',wintypes.DWORD),('affinity',ctypes.c_size_t),('priority',wintypes.DWORD),('scheduling',wintypes.DWORD)]
        class IO(ctypes.Structure):_fields_=[('v',ctypes.c_uint64*6)]
        class Extended(ctypes.Structure):_fields_=[('basic',Basic),('io',IO),('process_memory',ctypes.c_size_t),('job_memory',ctypes.c_size_t),('peak_process',ctypes.c_size_t),('peak_job',ctypes.c_size_t)]
        k.CreateJobObjectW.argtypes=[ctypes.c_void_p,wintypes.LPCWSTR];k.CreateJobObjectW.restype=wintypes.HANDLE
        k.SetInformationJobObject.argtypes=[wintypes.HANDLE,ctypes.c_int,ctypes.c_void_p,wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes=[wintypes.HANDLE,wintypes.HANDLE];k.CloseHandle.argtypes=[wintypes.HANDLE]
        handle=k.CreateJobObjectW(None,None);info=Extended();info.basic.flags=0x2000
        if handle and k.SetInformationJobObject(handle,9,ctypes.byref(info),ctypes.sizeof(info)) and k.AssignProcessToJobObject(handle,int(process._handle)):
            self.handle=handle
        elif handle:k.CloseHandle(handle)
    def close(self):
        if self.handle:self.k.CloseHandle(self.handle);self.handle=None

def request_close(pid):
    if os.name!='nt':return
    u=ctypes.WinDLL('user32',use_last_error=True)
    u.GetWindowThreadProcessId.argtypes=[wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    u.PostMessageW.argtypes=[wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM]
    @ctypes.WINFUNCTYPE(wintypes.BOOL,wintypes.HWND,wintypes.LPARAM)
    def visit(hwnd,_):
        owner=wintypes.DWORD();u.GetWindowThreadProcessId(hwnd,ctypes.byref(owner))
        if owner.value==pid:u.PostMessageW(hwnd,0x10,0,0)
        return True
    u.EnumWindows(visit,0)

class Runner:
    def __init__(self,config,grace=2,stop_timeout=2):
        self.config=config;self.policy=LifecyclePolicy(grace);self.child=None;self.job=None;self.stop_timeout=stop_timeout
        self.paused=False;self.retry_at=0;self.failures=0;self.started_at=0
    def step(self,present,now):
        if self.child and self.child.poll() is not None:
            code=self.child.returncode
            if self.job:self.job.close();self.job=None
            self.child=None
            self.paused=code==10
            if not self.paused:
                self.failures=1 if now-self.started_at>30 else self.failures+1
                self.retry_at=now+min(30,2**min(self.failures,5))
        action=self.policy.sample(present,now)
        if action=='start':self.paused=False;self.failures=0;self.retry_at=0
        if not action and present and self.policy.session and not self.child and not self.paused and now>=self.retry_at:action='restart'
        if action in ('start','restart'):
            root=Path(self.config['plugin_root'])
            env=dict(os.environ)
            if self.config.get('codex_home'):env['CODEX_HOME']=self.config['codex_home']
            self.child=subprocess.Popen([self.config['pythonw'],str(root/'widget.py'),'--data',self.config['data']],env=env,
                cwd=root,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            self.job=KillJob(self.child)
            self.started_at=now
        elif action=='stop':self.stop()
        return action
    def stop(self):
        child=self.child
        if child:
            request_close(child.pid)
            try:child.wait(timeout=self.stop_timeout)
            except subprocess.TimeoutExpired:
                if self.job and self.job.handle:self.job.close()
                else:child.terminate()
                try:child.wait(timeout=2)
                except subprocess.TimeoutExpired:child.kill();child.wait(timeout=2)
        if self.job:self.job.close();self.job=None
        self.child=None

def mutex(name):
    if os.name!='nt':return True
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    k.CreateMutexW.argtypes=[ctypes.c_void_p,wintypes.BOOL,wintypes.LPCWSTR];k.CreateMutexW.restype=wintypes.HANDLE
    handle=k.CreateMutexW(None,False,'Local\\'+name)
    return None if ctypes.get_last_error()==183 else handle

def read_config(path):
    c=json.loads(Path(path).read_text(encoding='utf-8'))
    if not Path(c['plugin_root'],'widget.py').is_file() or not Path(c['pythonw']).is_file():raise ValueError('Invalid installed runtime')
    return c

def supervise(path):
    path=Path(path);lock=mutex('CodexUsageLifecycle_'+hashlib.sha256(str(path).encode()).hexdigest()[:20])
    if not lock:return
    config=read_config(path);runner=Runner(config);status=path.with_name('supervisor-state.json')
    def signature():
        try:
            s=(Path(config.get('codex_home',str(Path.home()/'.codex')))/'auth.json').stat()
            return (s.st_ino,s.st_mtime_ns,s.st_size)
        except OSError:return None
    auth=signature();last_hosts=None
    try:
        while True:
            try:
                if path.with_name('stop.request').exists():break
                new=read_config(path)
                if new!=config:runner.stop();config=new;runner=Runner(config)
                hosts=desktop_windows();current_auth=signature();identities=tuple(sorted({h['pid'] for h in hosts}))
                if current_auth!=auth or (last_hosts and identities and identities!=last_hosts):
                    runner.paused=False;runner.retry_at=0
                auth=current_auth;last_hosts=identities
                action=runner.step(bool(hosts),time.monotonic())
                value=dict(pid=os.getpid(),widget_pid=runner.child.pid if runner.child else None,desktop_windows=len(hosts),
                           managed_session=runner.policy.session,action=action,updated_at=time.time(),version=config.get('version'),
                           child_job_managed=bool(runner.job and runner.job.handle),plugin_root=config['plugin_root'],
                           paused=runner.paused,retries=runner.failures,network_listener=False)
                tmp=status.with_suffix('.tmp');tmp.write_text(json.dumps(value),encoding='utf-8');tmp.replace(status)
            except (OSError,ValueError):pass
            time.sleep(1)
    finally:runner.stop()

def stop_watcher(target):
    (target/'stop.request').write_text('stop',encoding='utf-8')
    try:pid=json.loads((target/'supervisor-state.json').read_text())['pid']
    except (OSError,ValueError,KeyError):return
    k=ctypes.WinDLL('kernel32',use_last_error=True)
    k.OpenProcess.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.DWORD];k.OpenProcess.restype=wintypes.HANDLE
    k.WaitForSingleObject.argtypes=[wintypes.HANDLE,wintypes.DWORD];k.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=k.OpenProcess(0x100000,False,pid)
    if handle:
        result=k.WaitForSingleObject(handle,6000);k.CloseHandle(handle)
        if result==258:raise RuntimeError('The existing lifecycle watcher did not stop')

def restore_run_entry(target):
    import winreg
    backup=target/'startup-backup.json'
    previous=json.loads(backup.read_text(encoding='utf-8')).get('previous') if backup.exists() else None
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER,r'Software\Microsoft\Windows\CurrentVersion\Run') as key:
        try:current=winreg.QueryValueEx(key,RUN_NAME)[0]
        except FileNotFoundError:current=None
        if current and 'codexusagepixelmeter\\lifecycle.py' in current.casefold():
            if previous is not None:winreg.SetValueEx(key,RUN_NAME,0,winreg.REG_SZ,previous)
            else:winreg.DeleteValue(key,RUN_NAME)

def install(root=None):
    if os.name!='nt':raise RuntimeError('Automatic desktop lifecycle requires Windows')
    target=runtime_dir();target.mkdir(parents=True,exist_ok=True);target=target.resolve()
    root=Path(root or Path(__file__).parent).resolve();python=Path(sys.executable)
    if python.with_name('pythonw.exe').exists():python=python.with_name('pythonw.exe')
    python=python.resolve()
    launcher=target/'lifecycle.py'
    if launcher.resolve()!=Path(__file__).resolve():shutil.copy2(__file__,launcher)
    startup=target/'startup.py'
    if (root/startup.name).resolve()!=startup.resolve():shutil.copy2(root/startup.name,startup)
    task_script=target/'register-startup-task.ps1'
    if (root/task_script.name).resolve()!=task_script.resolve():shutil.copy2(root/task_script.name,task_script)
    version=json.loads((root/'.codex-plugin/plugin.json').read_text(encoding='utf-8'))['version']
    config=dict(plugin_root=str(root),pythonw=str(python),data=str(target/'data'),version=version,autostart='scheduled_task',
                codex_home=str(Path(os.environ.get('CODEX_HOME',str(Path.home()/'.codex'))).resolve()))
    path=target/'config.json'
    result=subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-File',str(task_script),'-Python',str(python),
                          '-Launcher',str(startup),'-Config',str(path),'-Backup',str(target/'task-backup.xml')],
                          capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,timeout=20)
    if result.returncode:raise RuntimeError('Could not register the user lifecycle task: '+result.stderr.decode(errors='replace')[-1200:])
    restore_run_entry(target)
    # Keep the serving version and its config live until the task is usable.
    pending=target/f'config-{os.getpid()}.tmp'
    try:
        pending.write_text(json.dumps(config,ensure_ascii=False,indent=2),encoding='utf-8')
        try:
            stop_watcher(target)
            pending.replace(path)
        finally:
            (target/'stop.request').unlink(missing_ok=True)
    finally:
        pending.unlink(missing_ok=True)
    # Task Scheduler owns this process, so closing Codex cannot terminate the launcher.
    launch_at=time.time()
    subprocess.run(['schtasks.exe','/Run','/TN',RUN_NAME],check=True,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW,timeout=10)
    deadline=time.monotonic()+8
    while time.monotonic()<deadline:
        try:
            state=json.loads((target/'supervisor-state.json').read_text(encoding='utf-8'))
            if state.get('updated_at',0)>=launch_at and state.get('version')==version:
                return dict(installed=True,watcher_pid=state['pid'],startup_task=RUN_NAME,config=str(path),version=version,independent_of_codex=True)
        except (OSError,ValueError):pass
        time.sleep(.2)
    raise RuntimeError('The logon task was registered but its launcher did not become ready')

def uninstall():
    target=runtime_dir();stop_watcher(target)
    subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-File',str(target/'register-startup-task.ps1'),
                    '-Backup',str(target/'task-backup.xml'),'-Remove'],check=True,capture_output=True,
                    creationflags=subprocess.CREATE_NO_WINDOW,timeout=20)
    restore_run_entry(target)
    return dict(autostart_removed=True)

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('mode',choices=['install','uninstall','supervise'])
    parser.add_argument('--config');parser.add_argument('--root');args=parser.parse_args()
    if args.mode=='install':print(json.dumps(install(args.root),ensure_ascii=False))
    elif args.mode=='uninstall':print(json.dumps(uninstall(),ensure_ascii=False))
    else:supervise(args.config)
