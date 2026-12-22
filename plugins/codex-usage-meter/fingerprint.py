"""Opt-in, ephemeral Codex probes. No meter writes, API client or conversation input."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time

from hud_model import clean_model_name
from round_history import effort_name

BANK = Path(__file__).resolve().parent / 'dubias'
WHEEL = 'lmfpd-0.4.0-py3-none-any.whl'
HASHES = {
    WHEEL: '2dd1cdd661c22415a71ca665cbeb90da91a21552f3d25659043ac368d53b84f9',
    'shared_detector.bin': '5c4d26ea355a49dc4833cd3ad6054e5d1007be6bb1c86fc9f498d0ab064d5457',
    'unified_bank.json': '6db1a363b3352447531eb0f408efd6ca8d973e2716bf8f5cb2cd084405e25ced',
}
NOTICE = ('Under-development features enabled: skip_host_skill_discovery. '
          'Under-development features are incomplete and may behave unpredictably.')
EFFORTS = {'none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'persistent', 'ultra', 'max'}
FLAGS = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


class ProbeError(Exception):
    """Safe short text for the panel. Never display arbitrary CLI output."""


@dataclass(frozen=True)
class Target:
    thread: str
    model: str
    effort: str

    @property
    def label(self):
        return f'{clean_model_name(self.model)} · {effort_name(self.effort)}'


def target_for(thread, tail):
    if not thread or getattr(tail, 'session', None) != thread or not getattr(tail, 'turn', None):
        return None
    selection = tail.turns.get(tail.turn, {}).get('selection')
    if not selection:
        return None
    _, model, effort = selection
    if effort == 'extra_high':
        effort = 'xhigh'
    if model and effort in EFFORTS:
        return Target(thread, model, effort)


def load_bank(model):
    for filename, digest in HASHES.items():
        path = BANK / filename
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ProbeError('离线库校验失败，请重新安装插件')
    bank = json.loads((BANK / 'unified_bank.json').read_bytes())
    if model not in {m['id'] for m in bank['models']}:
        raise ProbeError('参考库未收录所选模型，未发送请求')
    # Load the original pure-Python wheel only on demand.
    wheel = str(BANK / WHEEL)
    sys.path.insert(0, wheel)
    try:
        import lmfpd
        if not lmfpd.__file__.startswith(wheel + os.sep):
            raise ProbeError('检测器版本冲突，请重启浮窗')
        return lmfpd, lmfpd.load(source=str(BANK))
    except ImportError:
        raise ProbeError('缺少检测依赖，请按插件手册安装') from None
    finally:
        sys.path.remove(wheel)


def desktop_cli():
    # The old standalone CLI in LocalAppData may lack --no-subagents.
    powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    query = '[Console]::OutputEncoding=[Text.Encoding]::UTF8; (Get-AppxPackage -Name OpenAI.Codex).InstallLocation'
    result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-Command', query],
                            capture_output=True, timeout=12, creationflags=FLAGS)
    folder = result.stdout.decode('utf-8-sig').strip()
    cli = Path(folder) / 'app/resources/codex.exe'
    if result.returncode or not cli.is_absolute() or not cli.is_file():
        raise ProbeError('找不到 Codex 桌面版 CLI')
    return str(cli)


def cli_args(cli, target):
    return [cli, 'exec', '--ephemeral', '--json', '--ignore-user-config', '--skip-git-repo-check',
            '--sandbox', 'read-only', '--no-subagents', '--model', target.model,
            '-c', f'model_reasoning_effort="{target.effort}"', '-c', 'project_doc_max_bytes=0',
            '-c', 'web_search="disabled"', '--disable', 'apps', '--disable', 'plugins',
            '--disable', 'hooks', '--disable', 'memories', '--disable', 'multi_agent_v2',
            '--disable', 'shell_tool', '--enable', 'skip_host_skill_discovery', '-']


def score(detector, replies):
    result = detector.analyze(replies, strict=True)
    if (result['decision'] != 'scored' or result['used_outputs'] != 3
            or any(d['raw_out_of_range_count'] for d in result['diagnostics'])):
        raise ProbeError('样本不足以判断')
    return result['prediction']


class Probe:
    """A single, in-memory run. Worker threads never call the GUI."""
    def __init__(self, target, home):
        self.target = target
        self.home = home
        self.started = time.monotonic()
        self.elapsed = None
        self.lock = threading.Lock()
        self.children = set()
        self.cancelled = False
        self.ids = set()
        self.sent = self.completed = self.measured = self.tokens = 0
        self.error = self.candidate = ''

    def cancel(self):
        with self.lock:
            self.cancelled = True
            for child in self.children:
                try:
                    child.kill()
                except OSError:
                    pass

    def request(self, challenge):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith(
            ('CODEX_', 'OPENAI_', 'CHATGPT_', 'MCP_', 'GIT_', 'PYTHONPATH'))}
        env['CODEX_HOME'] = str(self.home)
        with tempfile.TemporaryDirectory(prefix='codex-fingerprint-') as cwd:
            with self.lock:
                if self.cancelled:
                    raise ProbeError('已停止')
                proc = subprocess.Popen(cli_args(self.cli, self.target), cwd=cwd, env=env,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, creationflags=FLAGS)
                self.children.add(proc)
                self.sent += 1
            try:
                raw, _ = proc.communicate(challenge['prompt'].encode('utf-8'), timeout=180)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                raise ProbeError('单组检测超时，已停止') from None
            finally:
                with self.lock:
                    self.children.discard(proc)
        return self.parse(raw, proc.returncode, challenge['expected_count'])

    def parse(self, raw, exit_code, expected):
        events = [json.loads(line) for line in raw.splitlines()]
        ids = [e['thread_id'] for e in events if e['type'] == 'thread.started']
        usages = [e['usage'] for e in events if e['type'] == 'turn.completed']
        if len(usages) != 1:
            raise ProbeError('未收到完整用量，请检查登录及 CLI')
        usage = usages[0]
        inp, out = usage['input_tokens'], usage['output_tokens']
        if not all(type(n) is int and n > 0 for n in (inp, out)):
            raise ProbeError('用量异常，已停止')
        with self.lock:
            self.tokens += inp + out
            self.measured += 1
            if len(ids) != 1 or not ids[0] or ids[0] == self.target.thread or ids[0] in self.ids:
                raise ProbeError('临时线程异常，已停止')
            self.ids.add(ids[0])
        if inp > 40000:
            raise ProbeError('输入超出预期，已停止')
        if exit_code or any(e['type'] in ('error', 'turn.failed') for e in events):
            raise ProbeError('Codex 请求失败')
        texts = []
        for event in events:
            if event['type'] not in ('item.started', 'item.completed'):
                continue
            item = event['item']
            kind = item['type']
            if kind == 'error' and item.get('message', '').startswith(NOTICE):
                continue
            if kind not in ('agent_message', 'reasoning'):
                raise ProbeError('出现异常事件，已停止')
            if kind == 'agent_message' and event['type'] == 'item.completed':
                texts.append(item['text'])
        if len(texts) != 1 or len(self.sdk.parse_numbers(texts[0])) != expected:
            raise ProbeError('数字样本不完整，无法判断')
        with self.lock:
            self.completed += 1
        return dict(text=texts[0], expected_count=expected)

    def run(self):
        try:
            self.sdk, detector = load_bank(self.target.model)
            self.cli = desktop_cli()
            a, b, c = self.sdk.generate_challenges(3)
            first = self.request(a)
            with ThreadPoolExecutor(max_workers=2) as pool:
                rest = list(pool.map(self.request, (b, c)))
            self.candidate = score(detector, [first, *rest])
        except ProbeError as exc:
            self.error = str(exc)
        except Exception:
            self.error = '检测失败，请检查桌面版 CLI 和依赖'
        finally:
            with self.lock:
                self.elapsed = time.monotonic() - self.started


@dataclass(frozen=True)
class Panel:
    title: str
    lines: tuple = ()
    buttons: tuple = ()


class FingerprintPanel:
    """One confirmation per target, one active batch and only the latest result."""
    def __init__(self, home):
        self.home = home
        self.pending = self.job = None

    def reset(self):
        self.pending = None
        if self.job:
            self.job.cancel()
            self.job = None

    def action(self, action, target):
        if not target or (self.job and self.job.elapsed is None):
            return
        if action == 'probe-open':
            self.pending = target
        elif action == 'probe-cancel':
            self.pending = None
        elif action == 'probe-start' and self.pending == target:
            self.pending = None
            self.job = Probe(target, self.home)
            threading.Thread(target=self.job.run, daemon=True, name='model-probe').start()

    def view(self, target):
        if self.pending != target:
            self.pending = None
        job = self.job
        if job and job.elapsed is None:
            if job.target != target:
                return Panel('其他对话或档位正在检测')
            return Panel(f'指纹检测中 · {job.completed}/3 组 · {int(time.monotonic()-job.started)} 秒',
                         (target.label + ' · 可收起面板',))
        if not target:
            return Panel('模型指纹 · 本轮未记录模型或档位')
        if self.pending:
            return Panel('确认检测', (target.label + ' · 3 组独立请求',
                         '约 80 秒 · 约 3.5 万 Token，消耗账号额度'),
                         (('probe-start', '开始检测'), ('probe-cancel', '取消')))
        if job and job.target == target:
            usage = f'{job.tokens:,} Token'
            if job.measured < job.sent:
                usage = '已回传 ' + usage + '（不完整）'
            lines = [f'所选 {target.label}']
            if job.error:
                title = '指纹 · 无法判断'
                lines.append(job.error)
            else:
                title = '指纹 · 行为相符' if job.candidate == target.model else '指纹 · 存在差异，待复核'
                lines.append('指纹最接近 ' + clean_model_name(job.candidate) + ' · 仅供参考')
            lines.append(f'{job.elapsed:.1f} 秒 · {usage}')
            return Panel(title, tuple(lines), (('probe-open', '重新检测'),))
        return Panel('模型指纹', (), (('probe-open', '手动检测'),))
