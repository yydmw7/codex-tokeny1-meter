"""Forward an explicit open request to the single HUD for a local Codex home."""
import ctypes
from ctypes import wintypes
import hashlib
import os
from pathlib import Path
import time
import uuid

from lifecycle import runtime_dir
from routing import UUID


def instance_name(home):
    # Keep the mutex compatible with the pre-HUD widget during an upgrade.
    key = hashlib.sha256((str(home) + 'automatic-v04').encode()).hexdigest()[:24]
    return 'CodexUsageWidget_' + key


class WidgetRequests:
    def __init__(self, home):
        self.name = instance_name(home)
        self.folder = runtime_dir() / 'requests' / self.name

    def running(self):
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.OpenMutexW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenMutexW(0x00100000, False, 'Local\\' + self.name)
        if handle:
            kernel.CloseHandle(handle)
        return bool(handle)

    def send(self, thread_id, start):
        self.folder.mkdir(parents=True, exist_ok=True)
        token = f'{time.time_ns():020d}-{uuid.uuid4().hex}'
        request = self.folder / (token + '.request')
        pending = request.with_suffix('.tmp')
        try:
            pending.write_text(thread_id, encoding='ascii')
            pending.replace(request)
            child = None if self.running() else start()
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                for ack in self.folder.glob(token + '.*.ack'):
                    pid = int(ack.name.split('.')[1])
                    ack.unlink()
                    return pid, child is not None and child.pid == pid
                if child is not None and child.poll() not in (None, 0):
                    raise RuntimeError(f'浮窗启动失败（退出码 {child.returncode}）')
                time.sleep(.1)
            raise RuntimeError('浮窗未在 15 秒内确认打开请求')
        finally:
            pending.unlink(missing_ok=True)
            request.unlink(missing_ok=True)

    def receive(self, select):
        for request in sorted(self.folder.glob('*.request'), key=lambda p: p.name):
            try:
                if time.time() - request.stat().st_mtime > 15:
                    request.unlink(missing_ok=True)
                    continue
                ident = request.read_text(encoding='ascii')
                if not UUID.fullmatch(ident):
                    request.unlink(missing_ok=True)
                    continue
                select(ident)
                # A rename is also the acknowledgement. Only the mutex owner
                # receives these requests, so this is the actual window PID.
                request.replace(request.with_suffix(f'.{os.getpid()}.ack'))
            except (OSError, UnicodeError):
                continue
