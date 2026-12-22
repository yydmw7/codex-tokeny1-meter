"""Floating HUD meter: shared telemetry runtime + PySide6 Acrylic HUD + Tk fallback."""
import argparse
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

from accounts import AccountBoundary, snapshot, windows as quota_windows
from catalog import CatalogRefresh, read_catalog
from composer import ComposerStrip, composer_inks, free_composer_slot
from costs import estimate
from fingerprint import FingerprintPanel, target_for
from hud_model import (
    VIEW_MODES,
    build_hud_snapshot,
    cost_buttons,
    cost_detail_layout,
    cycle_view_mode,
    format_reset_countdown,
    normalize_view_mode,
)
from live import visible_reply
from meter import Meter, ROOT, VERSION, PARSER_VERSION
from native_window import (
    configure_overlay,
    foreground_window,
    restore_initial_focus,
    show_overlay as show_native_overlay,
)
from pixel import CARD, FG, LINE, digit_cells, digits
from placement import OverlayPlacement
from pricing import PriceCatalog
from rate_filter import StableRate
from round_history import RoundBrowser
from routing import IPCMonitor, chat_document_title, current_title_matches, needs_chat_selection, resolve_thread, title_owners
from sizing import ScaledCanvas, effective_scale, normalize_scale
from skins import (
    SKINS,
    fixed_palette,
    hud_theme,
    motion_cells,
    read_preferences,
    write_preferences,
)
from telemetry import SessionTelemetry
from widget_control import WidgetRequests, instance_name
from transparent import (
    DEFAULT_BG,
    KEY,
    DesktopColors,
    background_color,
    content_height,
    mix,
    palette,
    sample_points,
)


def compact(n):
    n = n or 0
    return f'{n/1e6:.2f}M' if n >= 1e6 else f'{n/1e3:.1f}K' if n >= 1000 else str(n)


def clock_left(ts):
    if not ts:
        return '未知'
    left = int(ts - time.time())
    if left <= 0:
        return '待刷新'
    if left >= 86400:
        return f'{left//86400}天 {(left%86400)//3600}小时'
    return f'{left//3600:02}:{left%3600//60:02}:{left%60:02}'


class RuntimeEngine:
    """Backend-agnostic telemetry, routing, lifecycle, and preference controller."""

    def _init_runtime_state(self, thread=None, home=None, data=None):
        self.meter = Meter(home, data)
        self.fingerprint = FingerprintPanel(self.meter.home)
        self.preferences_path = self.meter.data / 'ui-settings.json'
        prefs = read_preferences(self.preferences_path)
        self.skin = prefs['skin']
        self.minimal = prefs['minimal']
        self.compact = prefs['compact']
        self.view_mode = normalize_view_mode(prefs.get('view_mode'), self.minimal, self.compact)
        self.hover_opens_panel = prefs['hover_opens_panel']
        self.panel_open = False
        self._hold_pill = False
        self.price_catalog = PriceCatalog(self.meter.data)
        self.fetch_prices = False
        self.cost_key = self.cost = None
        self.cost_scope = None
        self.round_browser = RoundBrowser()
        self.pin = prefs['pin']
        self.scale = prefs['scale']
        self.render_scale = self.scale
        self.resize_state = None
        self.logical_width = 344
        self.logical_height = 338
        self.width = 344
        self.height = 338
        self.feedback_height = 0
        self.thread = thread
        self.notice = None
        self.loading_since = None
        self.catalog_busy = False
        self.catalog_cache = CatalogRefresh(self.meter.home)
        self.attached = False
        self.manual = False
        self.ever_matched = False
        self.placement = OverlayPlacement(prefs['position'], prefs.get('position_size'))
        self.auto_position = None
        self.last_position = None
        self.rate = None
        self.performance = {}
        self.recent = {}
        self.status = '正在准备本地索引…'
        self.route_status = ''
        self.rate_filter = StableRate()
        self.history = []
        self.last_render = None
        self.exact = None
        self.total = None
        self.today = 0
        self.windows = []
        self.official_at = None
        self.last_quota_observation = None
        self.quota_caption = '本地快照'
        self.tail = None
        self.current_turn = None
        self.last_exact = None
        self.last_body = None
        self.q = queue.Queue()
        self.capture = None
        self.capture_info = []
        self.misses = 0
        self.capture_diagnostic = {}
        self.capture_stop = threading.Event()
        self.sessions = []
        self.mutex = None
        self.selector = None
        self.closed = False
        self.exit_code = 0
        self.official_busy = False
        self.count_busy = False
        self.follow = True
        self.loading = True
        self.epoch = 0
        self.tails = {}
        self.load_target = None
        self.ipc = {'connected': False, 'ids': []}
        self.host = None
        self.composer_strip = None
        self.composer_background = '#2e2e2e'
        self.reconnecting_thread = None
        self.app_active = False
        self.route_source = '等待窗口'
        self.error = None
        self.visible = False
        self.read_locks = {}
        self.proposed = None
        self.proposed_at = 0
        self.proposed_samples = 0
        self.confirmed_thread = None
        self.retry_at = 0
        self.views = {}
        self.current_view = None
        self.no_hosts_since = None
        self.desktop_colors = DesktopColors()
        self.hover = False
        self.drag_offset = None
        self.themes = {name: palette(DEFAULT_BG) for name in ('header', 'speed', 'usage', 'quota')}
        self.color_sample_at = 0
        self.sample_valid = False
        self.native_handle = None
        self.sample_count = 0
        self.account_boundary = AccountBoundary(self.meter.home)
        self.monitor = None
        self.open_requests = None
        self.ui_backend = 'tk'

    # --- Backend hooks (overridden by Tk Widget & QtHUDWindow) ---
    def _ui_set_title(self, title):
        pass

    def _ui_show(self):
        self.visible = True

    def _ui_hide(self):
        self.visible = False

    def _ui_pos(self):
        return (0, 0)

    def _ui_move(self, x, y):
        pass

    def _ui_frame(self, frame):
        return frame

    def _ui_close_selector(self):
        if self.selector:
            try:
                self.selector.destroy()
            except Exception:
                pass
            self.selector = None

    def _ui_draw(self):
        self.draw()

    def _ui_schedule(self, ms, callback):
        pass

    def start_background_services(self):
        if not self.lock_instance():
            self._ui_schedule(100, self.close)
            return False
        if os.name == 'nt':
            self.open_requests = WidgetRequests(self.meter.home)
        self.monitor = IPCMonitor(lambda value: self.q.put(('ipc', value)))
        self.monitor.start()
        self.fetch_prices = True
        if os.name == 'nt':
            threading.Thread(target=self.capture_loop, daemon=True).start()
        threading.Thread(target=self.initialize, args=(self.catalog_cache,), daemon=True).start()
        return True

    def start_catalog_refresh(self):
        if self.catalog_busy:
            return
        self.catalog_busy = True
        cache, existing = self.catalog_cache, self.sessions
        max_age = 4 if self.loading and self.app_active else 30

        def work():
            try:
                rows = cache.poll(existing, max_age)
                if rows is not None:
                    self.q.put(('catalog_event', (cache, 'catalog', rows)))
            except Exception as exc:
                self.q.put(('catalog_event', (cache, 'read_notice', '目录读取失败 · ' + type(exc).__name__)))
            finally:
                self.q.put(('catalog_event', (cache, 'catalog_done', None)))

        threading.Thread(target=work, daemon=True).start()

    def initialize(self, cache):
        try:
            # Routing should not wait for a whole-history database scan.
            self.q.put(('catalog_event', (cache, 'catalog', read_catalog(self.meter.home))))
            self.meter.scan()
            names = {}
            index = self.meter.home / 'session_index.jsonl'
            if index.exists():
                with index.open(encoding='utf-8') as f:
                    for line in f:
                        try:
                            row = json.loads(line)
                            names[row.get('id')] = row.get('thread_name') or row.get('title')
                        except ValueError:
                            pass
            grouped = {}
            for row in self.meter.db.execute('SELECT path,state FROM files ORDER BY mtime DESC'):
                state = json.loads(row['state'])
                ident = state.get('session')
                if not ident:
                    continue
                item = grouped.setdefault(ident, dict(id=ident, files=[], name=names.get(ident) or ident[:18]))
                item['files'].append(row['path'])
            sessions = read_catalog(self.meter.home, list(grouped.values()))
            self.q.put(('catalog_event', (cache, 'sessions', sessions)))
        except Exception as exc:
            self.q.put(('catalog_event', (cache, 'read_notice', '历史索引读取失败 · ' + type(exc).__name__)))

    def lock_instance(self):
        if os.name != 'nt':
            return True
        import ctypes

        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel.CreateMutexW(None, False, 'Local\\' + instance_name(self.meter.home))
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        duplicate = ctypes.get_last_error() == 183
        if duplicate:
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel.CloseHandle(handle)
            return False
        if self.mutex:
            kernel.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel.CloseHandle(self.mutex)
        self.mutex = handle
        return True

    def bind(self, ident, manual=False):
        if manual:
            self.follow = False
            self.reconnecting_thread = None
        # A manual choice must dismiss the selector even if this thread is already loaded.
        self._ui_close_selector()
        if ident == self.load_target and (self.loading or self.tail) and not self.error:
            if manual and self.tail:
                self.loading = False
            self.draw()
            return
        candidate = next((s for s in self.sessions if s['id'] == ident), None)
        if ident != self.thread:
            self.fingerprint.pending = None
            self.cost_scope = None
            self.round_browser = RoundBrowser()
            self.reconnecting_thread = None
        self.epoch += 1
        generation = self.epoch
        self.load_target = ident
        self.thread = ident
        self._ui_set_title('Codex 用量浮窗 · ' + ident[:8])
        self.loading = True
        self.error = None
        self.tail = None
        self.total = None
        self.rate = None
        self.performance = {}
        self.recent = {}
        self.exact = None
        self.current_turn = None
        self.last_exact = None
        self.status = '读取当前对话数据中'
        self.cost_key = self.cost = None
        self.draw()

        def work():
            try:
                files = (
                    candidate['files']
                    if candidate and candidate['files']
                    else [
                        str(p)
                        for folder in ('sessions', 'archived_sessions')
                        for p in (self.meter.home / folder).rglob('*' + ident + '.jsonl')
                    ]
                )
                if not files:
                    raise FileNotFoundError('尚无该对话的本地用量记录')
                tail = self.tails.get(ident) or SessionTelemetry(files, ident)
                with self.read_locks.setdefault(ident, threading.Lock()):
                    tail.paths = list(dict.fromkeys([*tail.paths, *map(Path, files)]))
                    tail.poll()
                self.q.put(('loaded', (generation, ident, tail)))
            except Exception as exc:
                self.q.put(('load_error', (generation, '日志读取失败 · ' + type(exc).__name__)))

        threading.Thread(target=work, daemon=True).start()

    def enable_follow(self):
        self.follow = True
        self.reconnecting_thread = None
        self.route_status = '正在识别当前对话'
        self.loading = True
        self.load_target = None

    def open_requested_thread(self, ident):
        if self.follow and self.load_target == ident and not self.error:
            return
        self.enable_follow()
        self.confirmed_thread = None
        self.proposed = None
        self.bind(ident)

    def redock(self):
        if self.composer_strip:
            self.set_view_mode('floating')
        self.manual = False
        self.placement.reset(self.host)
        if self.host:
            self.position(self.host)
        self.save_preferences()

    def position(self, frame):
        if self.drag_offset or self.resize_state:
            return
        x, y = self._position_for_size(frame, self.width, self.height)
        self.auto_position = (x, y)
        self.manual = self.placement.is_manual(frame)
        if self._ui_pos() != (x, y):
            self._ui_move(x, y)

    def _position_for_size(self, frame, width, height):
        return self.placement.position(frame, width, height)

    def refresh_composer_strip(self):
        self.composer_strip = (ComposerStrip.fit(self.host)
                               if self.host and self.host.get('composer_slot') and self.view_mode == 'auto' else None)

    def capture_loop(self):
        delay = 1
        while not self.closed and not self.capture_stop.is_set():
            process = None
            try:
                process = subprocess.Popen(
                    ['powershell.exe', '-NoProfile', '-NonInteractive', '-File', str(ROOT / 'capture-visible.ps1')],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    encoding='utf-8',
                    text=True,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                self.capture = process
                for line in process.stdout:
                    if self.closed or self.capture_stop.is_set():
                        break
                    try:
                        value = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(value, dict) and isinstance(value.get('frames'), list):
                        self.q.put(('frames', value))
                        delay = 1
            except (OSError, UnicodeError):
                pass
            finally:
                if process:
                    if process.stdout:
                        try:
                            process.stdout.close()
                        except OSError:
                            pass
                    if process.poll() is None:
                        try:
                            process.terminate()
                            process.wait(timeout=1)
                        except subprocess.TimeoutExpired:
                            try:
                                process.kill()
                                process.wait(timeout=1)
                            except (OSError, subprocess.TimeoutExpired):
                                pass
                        except OSError:
                            pass
                if self.capture is process:
                    self.capture = None
            if self.closed or self.capture_stop.is_set():
                break
            self.q.put(('capture_lost', '窗口采集连接中断 · 正在自动重连'))
            if self.capture_stop.wait(delay):
                break
            delay = min(10, delay * 2)

    def on_capture_lost(self, message):
        # A dead collector cannot prove that the last observed chat is still
        # foreground. Keep telemetry intact but hide it until a fresh frame arrives.
        self.drag_end()
        self.loading = True
        self.confirmed_thread = None
        self.reconnecting_thread = None
        self.proposed = None
        self.app_active = False
        self.hover = False
        self.no_hosts_since = None
        self.status = str(message)
        self.route_status = str(message)
        self._ui_hide()

    def accept_frames(self, data):
        self.capture_diagnostic = {
            k: data.get(k) for k in ('targets', 'minimized', 'failures', 'error', 'foreground_pid', 'foreground_hwnd')
        }
        self.capture_info = [
            {
                'title': f.get('title'),
                'text_length': len(f.get('text', '')),
                'header_count': len(f.get('headers', [])),
                'is_codex': f.get('is_codex'),
                'pid': f.get('pid'),
            }
            for f in data.get('frames', [])
        ]
        frames = [f for f in data.get('frames', []) if f.get('is_codex')]
        if data.get('targets') == 0 and not data.get('error') and not data.get('failures'):
            if getattr(self, 'no_hosts_since', None) is None:
                self.no_hosts_since = time.monotonic()
            elif time.monotonic() - self.no_hosts_since >= 3:
                self.close()
                return
        else:
            self.no_hosts_since = None
        active = (
            [f for f in frames if f.get('hwnd') == data['foreground_hwnd']]
            if data.get('foreground_hwnd')
            else [f for f in frames if f.get('pid') == data.get('foreground_pid')]
        )
        if data.get('foreground_pid') == os.getpid():
            active = (
                [f for f in frames if f.get('hwnd') == self.host.get('hwnd')]
                if self.host
                else frames
                if len(frames) == 1
                else []
            )
        if len(active) != 1:
            self.drag_end()
            self.app_active = False
            self._confirm_background_target(frames, data)
            if not data.get('failures') and not data.get('error'):
                self._ui_hide()
            return
        frame = active[0]
        if 'composer_controls' in frame:
            frame = dict(frame, composer_slot=free_composer_slot(frame['composer_controls']))
            if frame['composer_slot'] and self.view_mode == 'auto':
                left, top, right, bottom = frame['composer_slot']
                points = sample_points(left, top, right-left, 0, bottom-top)
                background = background_color(self.desktop_colors.sample(points, {frame['hwnd']}))
                if background:
                    self.composer_background = background
        frame = self._ui_frame(frame)
        if self.host and self.host.get('hwnd') != frame.get('hwnd'):
            self.drag_end()
            self.manual = False
            if self.follow:
                self.confirmed_thread = None
                self.proposed = None
                self.loading = True
                self.reconnecting_thread = None
        self.host = frame
        self.app_active = True
        self.attached = True
        self.refresh_composer_strip()
        self._route_frame(frame)
        if 'composer_slot' in frame and self.view_mode == 'auto':
            self.manual = False
        else:
            self.position(frame)
        self.draw()

    def _confirm_background_target(self, frames, data):
        # A background window may corroborate an existing read, never select another chat.
        if not self.follow or not self.load_target or self.load_target != self.thread:
            return
        from_background = self.route_source == 'background-document'
        if self.confirmed_thread and not from_background:
            return
        title = ''
        if (len(frames) == 1 and data.get('targets') == 1 and not data.get('minimized')
                and not data.get('error') and not data.get('failures')):
            title = chat_document_title(frames[0])
        matches = title_owners(current_title_matches(self.sessions, {title})) if title else set()
        if matches == {self.load_target}:
            self.confirmed_thread = self.load_target
            self.route_source = 'background-document'
            self.route_status = '后台窗口标题已校验'
            if self.tail and not self.error:
                self.loading = False
        elif self.load_target in matches:
            self.confirmed_thread = None
            self.loading = True
            self.route_source = 'background-document'
            self.route_status = '同名对话待识别 · 右键可手动固定'
        elif from_background:
            self.confirmed_thread = None
            self.loading = True
            self.route_source = '等待窗口'
            self.route_status = '正在识别当前对话'

    def _route_frame(self, frame):
        if not self.follow:
            # Manual binding has no route-resolution pass, but must recover transient reads.
            if self.error and self.load_target and time.monotonic() >= self.retry_at:
                ident = self.load_target
                self.load_target = None
                self.bind(ident, manual=True)
            elif self.tail and not self.error:
                self.loading = False
            return
        view = (frame.get('hwnd'), tuple(frame['header_keys']), chat_document_title(frame)) if frame.get('header_keys') else None
        previous_view = self.current_view
        self.current_view = view
        if not hasattr(self, 'views'):
            self.views = {}
        frame = {
            **frame,
            'mapped_thread': self.views.get(view),
            'ipc_conflicts': [ident for key, ident in self.views.items() if key[0] == frame.get('hwnd') and key != view],
        }
        ident, reason = resolve_thread(frame, self.sessions, self.ipc)
        self.route_status = reason
        self.route_source = 'ipc+header' if self.ipc.get('ids') else 'visible-header'
        if (
            not ident
            and not frame.get('headers')
            and not chat_document_title(frame)
            and self.tail
            and visible_reply(frame.get('text', ''), self.tail.prompt) is not None
            and not self.ipc.get('ids')
        ):
            ident = self.thread
            self.route_source = 'explicit-prompt'
        if self.reconnecting_thread:
            if ident == self.reconnecting_thread:
                if self.ipc['connected'] and ident in self.ipc['ids']:
                    self.reconnecting_thread = None
            elif ident or frame.get('headers') or chat_document_title(frame) or view != previous_view:
                self.reconnecting_thread = None
        if ident:
            if view:
                self.views[view] = ident
            self.ever_matched = True
            if ident != self.load_target:
                self.loading = True
                self.confirmed_thread = None
                if self.proposed != ident:
                    self.proposed = ident
                    self.proposed_at = time.monotonic()
                    self.proposed_samples = 1
                else:
                    self.proposed_samples += 1
                if self.proposed_samples >= 2 and time.monotonic() - self.proposed_at >= 0.25:
                    self.confirmed_thread = ident
                    self.bind(ident)
                    self.proposed = None
            else:
                self.confirmed_thread = ident
                self.proposed = None
                if self.tail and not self.error:
                    self.loading = False
                elif self.error and time.monotonic() >= self.retry_at:
                    self.load_target = None
                    self.bind(ident)
        else:
            self.loading = True
            self.confirmed_thread = None

    def poll_logs_once(self):
        if self.closed:
            return
        if self.tail and not self.count_busy:
            tail = self.tail
            generation = self.epoch
            self.count_busy = True

            def work():
                try:
                    with self.read_locks.setdefault(tail.session, threading.Lock()):
                        tail.poll()
                    self.q.put(('polled', (generation, tail)))
                except Exception as exc:
                    self.q.put(('load_error', (generation, '日志读取失败 · ' + type(exc).__name__)))
                finally:
                    self.q.put(('poll_done', None))

            threading.Thread(target=work, daemon=True).start()

    def accept_tail(self, tail):
        self.tail = tail
        self.current_turn = tail.turn
        self.exact = tail.last_exact
        total = tail.totals['total_tokens'] if tail.totals else None
        # A new local usage record for the independently confirmed chat also restores live readings.
        if self.reconnecting_thread == self.confirmed_thread == tail.session and total is not None and total != self.total:
            self.reconnecting_thread = None
        self.total = total
        self.sync_performance()

    def sync_performance(self):
        if not self.tail:
            return
        lock = self.read_locks.setdefault(self.tail.session, threading.Lock())
        if not lock.acquire(blocking=False):
            return
        try:
            self.performance = self.tail.performance()
            self.recent = self.tail.recent_average()
            if isinstance(self.tail, SessionTelemetry):
                self.sync_costs(self.tail)
        finally:
            lock.release()
        kind = self.performance['kind']
        self.rate = self.rate_filter.update(
            (self.thread, self.performance['turn_id'], self.epoch),
            self.performance['tokens_per_second'],
            kind,
        )
        self.status = {
            'recorded_lower_bound': '平滑吞吐估计 · 含工具和等待',
            'completed_turn': '完成轮次吞吐 · 正式耗时已校准',
            'unavailable': '等待有效用量与耗时 · 未知不填零',
        }[kind]

    def sync_costs(self, tail):
        catalog = self.price_catalog
        if self.fetch_prices:
            catalog.refresh(tail.price_models, tail.model)
        state = catalog.state
        browser = self.round_browser
        if self.cost_scope == 'turn' and browser.request_turn != tail.turn:
            browser.close_requests()
        key = (tail.price_epoch, tail.price_revision, tail.turn, state, browser.request_turn)
        if key != self.cost_key:
            self.cost = estimate(tail, state, request_turn=browser.request_turn)
            self.cost_key = key

    def toggle_cost_detail(self, scope):
        self.cost_scope = None if self.cost_scope == scope else scope
        self.round_browser = RoundBrowser()
        self.draw()

    def navigate_cost_rounds(self, action):
        action = action.removeprefix('cost-round-')
        if self.cost and not self.loading and (self.cost_scope == 'session' or
                                               self.cost_scope == 'turn' and action.startswith('requests-')):
            current = self.cost.get('turn_id') if self.cost_scope == 'turn' else None
            self.round_browser.navigate(action, self.cost.get('rounds', ()), current=current)
            if self.round_browser.request_turn and action.startswith('requests-open-'):
                self.sync_performance()
            self.draw()

    def refresh_official(self):
        now = time.time()
        if self.tail:
            raw, at = self.tail.rate_limits, self.tail.rate_limits_at
            if (at is not None and self.account_boundary.not_before <= at <= now+5 and quota_windows(raw)
                    and (not self.last_quota_observation or at >= self.last_quota_observation[1])):
                self.last_quota_observation = (raw, at)
        raw, at = self.last_quota_observation or (None, None)
        value = snapshot(raw, at, self.account_boundary.not_before, now, allow_last_observation=True)
        self.windows = value['limits'][0]['windows'] if value else []
        self.official_at = value['observed_at'] if value else None
        self.quota_caption = ('上次记录 ' + time.strftime('%m-%d %H:%M', time.localtime(at))
                              if value and now-at > 600 else '本地快照')

    def reset_account(self):
        self.fingerprint.reset()
        self.epoch += 1
        self.views.clear()
        self.tails.clear()
        self.sessions = []
        self.follow = True
        self._ui_close_selector()
        self.confirmed_thread = None
        self.load_target = None
        self.proposed = None
        self.thread = None
        self.tail = None
        self.total = None
        self.rate = None
        self.performance = {}
        self.recent = {}
        self.exact = None
        self.windows = []
        self.official_at = None
        self.last_quota_observation = None
        self.quota_caption = '本地快照'
        self.error = None
        self.loading = True
        self.reconnecting_thread = None
        self.route_status = '登录状态变化 · 正在重新识别'
        self.cost_key = self.cost = None
        self.cost_scope = None
        self.round_browser = RoundBrowser()
        self.ipc = {'connected': False, 'ids': []}
        self.notice = None
        self.catalog_cache = CatalogRefresh(self.meter.home)
        self.catalog_busy = False
        self.start_catalog_refresh()

    def accept_ipc(self, value):
        previous = self.ipc
        self.ipc = value
        old_ids = set(previous['ids']) if previous['connected'] else set()
        ids = set(value['ids']) if value['connected'] else set()
        if self.reconnecting_thread and ids and self.reconnecting_thread not in ids:
            self.reconnecting_thread = None
        if not self.follow or not self.confirmed_thread:
            return
        lost_connection = previous['connected'] and not value['connected']
        if lost_connection or (self.confirmed_thread in old_ids and not ids):
            self.reconnecting_thread = self.confirmed_thread
        elif self.reconnecting_thread and value['connected']:
            same_header = (not previous['connected'] and not ids and self.host
                           and resolve_thread(self.host, self.sessions, {})[0] == self.confirmed_thread)
            if ids == {self.confirmed_thread} or same_header:
                self.reconnecting_thread = None
        if old_ids == ids or ids == {self.confirmed_thread}:
            return
        # A verified window title still identifies this chat across an IPC reconnect.
        if (not ids or self.confirmed_thread in ids) and self.host:
            visible, _ = resolve_thread(self.host, self.sessions, {})
            if visible == self.confirmed_thread:
                return
        self.confirmed_thread = None
        self.loading = True

    def pump_queue(self):
        # Bound routing backlog so window matching follows the newest observation.
        frames = None
        changed = False
        for _ in range(100):
            try:
                kind, value = self.q.get_nowait()
            except queue.Empty:
                break
            changed = True
            if kind == 'catalog_event':
                cache, kind, value = value
                if cache is not self.catalog_cache:
                    continue
                if kind == 'catalog' and (self.notice or '').startswith('目录读取失败'):
                    self.notice = None
            if kind == 'frames':
                frames = value
                continue
            if kind == 'capture_lost':
                frames = None
                self.on_capture_lost(value)
                continue
            if kind == 'sessions':
                self.sessions = value
                if self.thread:
                    self.bind(self.thread)
            elif kind == 'catalog':
                known = {s['id']: s for s in self.sessions}
                for row in value:
                    known[row['id']] = row
                self.sessions = list(known.values())
                if self.tail:
                    row = known.get(self.thread)
                    if row:
                        lock = self.read_locks.setdefault(self.thread, threading.Lock())
                        if lock.acquire(blocking=False):
                            try:
                                self.tail.paths = list(dict.fromkeys([*self.tail.paths, *map(Path, row['files'])]))
                            finally:
                                lock.release()
            elif kind == 'catalog_done':
                self.catalog_busy = False
            elif kind == 'read_notice':
                self.notice = value
            elif kind == 'names':
                known = {s['id']: s for s in self.sessions}
                for ident, name in value.items():
                    if ident in known:
                        known[ident]['name'] = name
                    else:
                        self.sessions.append(dict(id=ident, name=name, files=[]))
            elif kind == 'ipc':
                self.accept_ipc(value)
            elif kind == 'loaded':
                generation, ident, tail = value
                if generation == self.epoch:
                    self.tails[ident] = tail
                    if len(self.tails) > 8:
                        self.tails.pop(next(iter(self.tails)))
                    self.accept_tail(tail)
                    self.loading = self.follow and self.confirmed_thread != ident
                    self.error = None
            elif kind == 'polled':
                generation, tail = value
                if generation == self.epoch:
                    self.accept_tail(tail)
                    self.error = None
                    self.loading = self.follow and self.confirmed_thread != self.thread
            elif kind == 'load_error':
                generation, error = value
                if generation == self.epoch:
                    self.error = error
                    self.status = error
                    self.loading = True
                    self.retry_at = time.monotonic() + 2
            elif kind == 'poll_done':
                self.count_busy = False
            elif kind == 'counts':
                self.total, self.today = value
            elif kind == 'error':
                self.notice = str(value)
            elif kind == 'official_done':
                self.official_busy = False
            elif kind == 'official':
                buckets = value.get('limits') or []
                bucket = next((b for b in buckets if b['bucket'] == 'codex'), buckets[0] if buckets else None)
                self.windows = bucket['windows'] if bucket else []
                self.official_at = value.get('observed_at')
        if frames is not None:
            self.accept_frames(frames)
        elif changed:
            self.draw()

    def _awaiting_statistics(self):
        return self.loading or (self.thread is not None and self.reconnecting_thread == self.thread)

    def composer_readout(self, snap):
        if self._awaiting_statistics():
            return None
        speed, total = snap['turn']['speed_value'], snap['session']['total_text']
        prefix = '历史 ' if snap['session'].get('label') == '历史累计' else '累计 '
        cumulative = prefix + total if total != '—' else ''
        if speed != '--':
            return speed + ' tok/s', cumulative
        if cumulative:
            return cumulative, ''
        output = snap['turn'].get('output_text', '—')
        return ('输出 ' + output, '') if output != '—' else None

    def draw(self):
        # Both native windows must stay unmapped until their first useful frame.
        # A queued log update can arrive without a new foreground capture.
        blocked = (self._awaiting_statistics()
                   or (self.host and 'composer_slot' in self.host and self.view_mode == 'auto'
                       and not self.composer_strip))
        snap = None if blocked else self.hud_snapshot()
        # Request-only logs may have historical detail but no thread total yet.
        # Keep an open history usable while the next turn awaits its first sample.
        history_open = (snap and not snap['composer'] and (self.panel_open or self.view_mode == 'expanded')
                        and getattr(self.tail, 'requests', None))
        if not snap or not (snap['composer'] or history_open):
            self.fingerprint.pending = None
            if self.visible:
                self._ui_hide()
        else:
            self._draw_stats(snap)
            if self.app_active and not self.visible:
                self._ui_show()
        state = (self.thread, self.loading)
        if state != self.last_render:
            self.history.append(dict(at=time.time(), thread_id=self.thread, loading=self.loading, visible=self.visible))
            self.history = self.history[-30:]
            self.last_render = state

    def show_overlay(self):
        self.draw()

    def probe_target(self):
        if self.loading or getattr(self, '_demo_mode', False):
            return None
        return target_for(self.thread, self.tail)

    def probe_action(self, action):
        if self.closed or not (self.panel_open or self.view_mode == 'expanded'):
            return
        self.fingerprint.action(action, self.probe_target())
        self.draw()

    def hud_snapshot(self):
        snap = build_hud_snapshot(
            thread=self.thread,
            sessions=self.sessions,
            follow=self.follow,
            loading=self.loading,
            loading_since=getattr(self, 'loading_since', None),
            error=self.error,
            notice=getattr(self, 'notice', None),
            route_status=getattr(self, 'route_status', ''),
            tail=self.tail,
            rate=self.rate,
            performance=self.performance,
            recent=self.recent,
            total=self.total,
            windows=self.windows,
            quota_caption=self.quota_caption,
            cost=self.cost if self.tail else None,
        )
        snap['composer'] = self.composer_readout(snap)
        if not (self.panel_open or self.view_mode == 'expanded'):
            self.fingerprint.pending = None
        snap['probe'] = self.fingerprint.view(self.probe_target())
        return snap

    def build_status_payload(self, geometry_str=''):
        # Questions and per-request data belong in the panel, not the periodic status files.
        cost_status = None
        if self.cost and self.tail and not self.loading:
            cost_status = {k: v for k, v in self.cost.items() if k not in ('turn_id', 'rounds', 'current', 'accounting')}
        return {
            'pid': os.getpid(),
            'version': VERSION,
            'parser_version': PARSER_VERSION,
            'thread_id': self.thread,
            'visible_match': self.ever_matched,
            'status': self.status,
            'ui_backend': getattr(self, 'ui_backend', 'tk'),
            'view_mode': getattr(self, 'view_mode', 'auto'),
            'hover_opens_panel': self.hover_opens_panel,
            'panel_open': self.panel_open or self.view_mode == 'expanded',
            'estimated_cost_cny': cost_status,
            'composer_strip': (
                {'x': self.composer_strip.x, 'y': self.composer_strip.y,
                 'size': self.composer_strip.size, 'show_total': self.composer_strip.logical_width == ComposerStrip.wide}
                if self.composer_strip else None
            ),
            'throughput': self.performance,
            'exact_turn_output': self.tail.observed_output if self.tail else None,
            'display_rate': self.rate if not self.loading else None,
            'display_rate_smoothed': self.performance.get('kind') == 'recorded_lower_bound',
            'recent_two_turn_average': self.recent,
            'displayed_recent_average': self.recent if not self.loading else None,
            'accounting': (self.cost or {}).get('accounting') if self.tail and not self.loading else None,
            'session_snapshot': self.tail.totals if self.tail else None,
            'snapshot_source': self.tail.snapshot_source if self.tail else None,
            'skin': self.skin,
            'minimal': self.minimal,
            'speed_animation': 'pulse-hud',
            'animation_visual_only': True,
            'screen_text_used_for_tokens': False,
            'network_listener': False,
            'transparent_body': getattr(self, 'transparent_body', False),
            'background_key': KEY,
            'hover_controls': self.hover,
            'background_sampling': {
                'valid': self.sample_valid,
                'samples': self.sample_count,
                'screenshot_saved': False,
                'sections': self.themes,
            },
            'account_generation': self.account_boundary.generation,
            'limits_source': 'local_snapshot',
            'borderless': True,
            'loading': self.loading,
            'auto_follow': self.follow,
            'app_active': self.app_active,
            'geometry': geometry_str,
            'host_hwnd': self.host.get('hwnd') if self.host else None,
            'manual_position': self.manual,
            'host_bounds': {k: self.host.get(k) for k in ('x', 'y', 'width', 'height', 'work')} if self.host else None,
            'position_locked': self.pin,
            'taskbar_entry': False,
            'native_hwnd': self.native_handle,
            'window_scale': self.scale,
            'effective_window_scale': self.render_scale,
            'resizing': self.resize_state is not None,
            'read_message': self.read_message(),
            'read_error': self.error,
            'read_notice': self.notice,
            'routing_status': self.route_status,
            'route_source': self.route_source,
            'ipc': self.ipc,
            'session_count': len(self.sessions),
            'routing_history': self.history[-30:],
            'displayed_snapshot': self.tail.totals if self.tail and not self.loading else None,
            'displayed_output': self.tail.observed_output if self.tail and not self.loading else None,
            'active': self.tail.active if self.tail else False,
            'updated_at': time.time(),
            'capture': self.capture_info,
            'capture_diagnostic': self.capture_diagnostic,
            'prompt_length': len(self.tail.prompt) if self.tail else 0,
        }

    def tick_update(self, geometry_str=''):
        if self.closed:
            return
        if self.open_requests:
            self.open_requests.receive(self.open_requested_thread)
        if self.loading:
            if self.loading_since is None:
                self.loading_since = time.monotonic()
        else:
            self.loading_since = None
        if self.account_boundary.poll(time.time()):
            self.reset_account()
        self.refresh_official()
        self.sync_performance()
        self.draw()
        status = self.build_status_payload(geometry_str)
        try:
            serialized = json.dumps(status, ensure_ascii=False)
            if self.thread:
                (self.meter.data / ('widget-status-' + self.thread + '.json')).write_text(serialized, encoding='utf-8')
            (self.meter.data / 'widget-status.json').write_text(serialized, encoding='utf-8')
        except OSError:
            pass

    def read_message(self):
        if self.error:
            if self.error.endswith('FileNotFoundError'):
                return '暂未找到对话日志，正在重试。右键可重读。'
            if self.error.endswith('PermissionError'):
                return '暂时无法打开日志，正在重试。右键可重读。'
            return '日志读取失败，正在重试。右键可重读。'
        if getattr(self, 'notice', None):
            return self.notice
        if self.loading:
            if needs_chat_selection(self.route_status):
                return self.route_status
            since = getattr(self, 'loading_since', None)
            if since is not None and time.monotonic() - since >= 15:
                return '读取超时 · 右键重读或手动选对话'
            return self.route_status or '正在读取对话日志'
        warning = getattr(self.tail, 'read_warning', None)
        if warning:
            return warning
        if self.rate is None:
            if self.tail and self.tail.active:
                return '等待本轮用量落盘 · 尚无速度数据'
            return '本轮缺少有效用量或耗时'
        return None

    def retry_read(self):
        self.notice = None
        self.error = None
        self.loading_since = time.monotonic()
        ident = self.thread
        if ident:
            self.tails.pop(ident, None)
            self.load_target = None
            self.bind(ident, manual=not self.follow)
        else:
            self.enable_follow()

    def save_preferences(self):
        try:
            write_preferences(
                self.preferences_path,
                self.skin,
                self.minimal,
                self.compact,
                self.pin,
                self.placement.current_offset(self.host),
                self.scale,
                view_mode=getattr(self, 'view_mode', 'auto'),
                position_size=self.placement.reference_size(self.host),
                hover_opens_panel=self.hover_opens_panel,
            )
        except OSError:
            self.status = '外观已应用，偏好文件暂时不可写'

    def set_hover_opens_panel(self, enabled):
        self.hover_opens_panel = bool(enabled)
        self.save_preferences()

    def shutdown_background(self, manual=False):
        self.fingerprint.reset()
        self.exit_code = 10 if manual else 0
        self.closed = True
        self.capture_stop.set()
        if getattr(self, 'monitor', None):
            self.monitor.close()
        process = self.capture
        if process:
            try:
                process.terminate()
            except OSError:
                pass


class Widget(RuntimeEngine):
    """Tkinter HUD fallback (zero external dependencies; preserves full test compatibility)."""

    def __init__(self, thread=None, home=None, data=None):
        self._init_runtime_state(thread=thread, home=home, data=data)
        self.ui_backend = 'tk'
        if os.name == 'nt':
            import ctypes
            try:
                ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
            except (AttributeError, OSError):
                pass
        previous_focus = foreground_window()
        self.root = tk.Tk()
        self.root.report_callback_exception = self.callback_error
        self.root.withdraw()
        self.root.title('Codex 用量浮窗' + (' · ' + thread[:8] if thread else ''))
        self.root.overrideredirect(True)
        if os.name == 'nt':
            self.root.attributes('-toolwindow', True)
        self.root.attributes('-topmost', True)
        self.root.configure(bg=KEY)
        self.transparent_body = False
        if os.name == 'nt':
            self.root.attributes('-transparentcolor', KEY)
            self.transparent_body = True
        self.root.resizable(False, False)
        self.root.geometry(
            f'{self.width}x{self.height}+{max(20, self.root.winfo_screenwidth()-self.width-35)}+100'
        )
        self.canvas = ScaledCanvas(self.root, bg=KEY, highlightthickness=0, borderwidth=0)
        self.canvas.pack(fill='both', expand=True)
        # An unmapped canvas measures wrapped text with the same Tk renderer.
        self._measure_canvas = tk.Canvas(self.root)
        self._measure_text = self._measure_canvas.create_text(0, 0, anchor='nw')
        self._press_origin = None
        self._pressed_button = None
        self._drag_moved = False
        self.canvas.bind('<ButtonPress-1>', self.drag_start)
        self.canvas.bind('<B1-Motion>', self.drag)
        self.canvas.bind('<ButtonRelease-1>', self.drag_end)
        self.canvas.bind('<Double-Button-1>', self.double_click)
        self.canvas.bind('<Motion>', self.pointer_motion)
        self.canvas.bind('<Button-3>', self.context)
        self.root.bind('<Escape>', lambda e: self.toggle())
        self.root.bind('<Configure>', self.moved)
        self.root.bind(
            '<Map>',
            lambda e: self.root.after_idle(self.configure_borderless) if e.widget == self.root else None,
            add='+',
        )
        self.root.protocol('WM_DELETE_WINDOW', lambda: self.close(manual=True))
        self.root.withdraw()

        self.menu = tk.Menu(self.root, tearoff=False, bg=CARD, fg=FG, activebackground=LINE, activeforeground=FG)
        self.menu.add_command(label='重新读取当前对话数据', command=self.retry_read)
        self.menu.add_separator()
        self.panel_menu = tk.Menu(self.menu, tearoff=False)
        self.hover_open_var = tk.BooleanVar(value=self.hover_opens_panel)
        self.panel_menu.add_checkbutton(label='悬停打开详情面板', variable=self.hover_open_var,
                                        command=lambda: self.set_hover_opens_panel(self.hover_open_var.get()))
        self.menu.add_cascade(label='面板设置', menu=self.panel_menu)
        self.view_menu = tk.Menu(self.menu, tearoff=False)
        self.view_var = tk.StringVar(value=self.view_mode)
        for ident, label in VIEW_MODES.items():
            self.view_menu.add_radiobutton(
                label=label, variable=self.view_var, value=ident, command=lambda m=ident: self.set_view_mode(m)
            )
        self.menu.add_cascade(label='视图模式', menu=self.view_menu)
        self.skin_menu = tk.Menu(self.menu, tearoff=False)
        self.skin_var = tk.StringVar(value=self.skin)
        for ident, label in SKINS.items():
            self.skin_menu.add_radiobutton(
                label=label, variable=self.skin_var, value=ident, command=lambda key=ident: self.set_skin(key)
            )
        self.menu.add_cascade(label='皮肤主题', menu=self.skin_menu)
        self.size_menu = tk.Menu(self.menu, tearoff=False)
        self.scale_var = tk.DoubleVar(value=self.scale)
        for value in (0.75, 1.0, 1.25, 1.5, 2.0):
            self.size_menu.add_radiobutton(
                label=f'{value:.0%}' + (' · 默认' if value == 1 else ''),
                variable=self.scale_var,
                value=value,
                command=lambda size=value: self.set_scale(size),
            )
        self.menu.add_cascade(label='窗口大小', menu=self.size_menu)
        self.minimal_var = tk.BooleanVar(value=self.minimal)
        self.menu.add_checkbutton(
            label='极简模式', variable=self.minimal_var, command=lambda: self.set_minimal(self.minimal_var.get())
        )
        self.menu.add_command(label='展开 / 折叠', command=self.toggle)
        self.menu.add_separator()
        self.pin_var = tk.BooleanVar(value=self.pin)
        self.menu.add_checkbutton(label='锁定位置', variable=self.pin_var, command=self.toggle_pin)
        self.menu.add_command(label='恢复独立浮窗右下角位置', command=self.redock)
        self.session_menu = tk.Menu(self.menu, tearoff=False)
        self.session_menu.add_command(label='自动跟随当前对话', command=self.enable_follow)
        self.session_menu.add_command(label='手动选择对话…', command=self.choose)
        self.session_menu.add_command(label='刷新额度快照', command=self.refresh_official)
        self.session_menu.add_separator()
        self.session_menu.add_command(label='速度按整轮耗时计算，含工具与等待', state='disabled')
        self.menu.add_cascade(label='对话与额度', menu=self.session_menu)
        self.menu.add_separator()
        self.menu.add_command(label='退出此对话浮窗', command=lambda: self.close(manual=True))

        self.button_actions = {
            'cost-turn': lambda: self.toggle_cost_detail('turn'),
            'cost-session': lambda: self.toggle_cost_detail('session'),
            'expand': lambda: self.set_panel_open(True),
            'collapse': lambda: self.set_panel_open(False),
            'theme': self.cycle_skin,
            'mode': lambda: self.set_minimal(not self.minimal),
            'pin': self.toggle_pin,
            'fold': self.toggle,
            'chat': self.choose,
            'retry': self.retry_read,
            'close': lambda: self.close(manual=True),
        }
        self.motion_items = []
        self.motion_colors = ()
        self.motion_job = None
        self.hover_button = None
        self.apply_skin()
        self.draw()
        # Finish Tk's first wrapper while hidden, before any native show call.
        self.root.update_idletasks()
        self.configure_borderless()
        restore_initial_focus(previous_focus, self.native_handle)
        if not self.start_background_services():
            return
        self.root.after(100, self.pump)
        self.root.after(1000, self.tick)
        self.root.after(1000, self.poll_logs)
        self.root.after(10, self.configure_borderless)
        self.root.after(1000, self.refresh_names)
        self.root.after(120, self.update_appearance)

    # --- Backend hooks ---
    def _ui_set_title(self, title):
        self.root.title(title)

    def _ui_hide(self):
        self.root.withdraw()
        self.hover = False
        self.panel_open = self._hold_pill = False
        self.visible = False

    def _ui_pos(self):
        return (self.root.winfo_x(), self.root.winfo_y())

    def _ui_move(self, x, y):
        self.root.geometry(f'+{x}+{y}')

    def _ui_schedule(self, ms, callback):
        self.root.after(ms, callback)

    def refresh_names(self):
        if self.closed:
            return
        self.start_catalog_refresh()
        self.root.after(2000, self.refresh_names)

    def configure_borderless(self):
        if self.closed:
            return
        try:
            self.native_handle = configure_overlay(self.root)
        except OSError as exc:
            self.status = '浮窗样式暂时不可用：' + str(exc)

    def _ui_show(self):
        self.root.update_idletasks()
        self.configure_borderless()
        self.native_handle = show_native_overlay(self.root)
        self.configure_borderless()
        self.visible = True

    def choose(self):
        if self.selector:
            return
        self.show_overlay()
        panel = tk.Toplevel(self.root)
        self.selector = panel
        panel.title('选择要绑定的 Codex 对话')
        panel.transient(self.root)
        panel.attributes('-topmost', True)
        panel.geometry('540x160')
        tk.Label(panel, text='手动固定；右键菜单可以恢复自动跟随。', anchor='w').pack(padx=16, pady=(18, 9), fill='x')
        # Catalog refreshes continue while the picker is open. Bind against what it displays.
        choices = [(s['id'], s['name']) for s in self.sessions]
        choice = ttk.Combobox(panel, state='readonly', values=[name + ' · ' + ident[:8] for ident, name in choices])
        choice.pack(padx=16, fill='x')
        if choices:
            choice.current(0)

        def select():
            index = choice.current()
            if 0 <= index < len(choices):
                self.bind(choices[index][0], manual=True)

        ttk.Button(panel, text='固定到该对话', command=select).pack(pady=15)
        panel.protocol('WM_DELETE_WINDOW', lambda: (panel.destroy(), setattr(self, 'selector', None)))

    def poll_logs(self):
        if self.closed:
            return
        self.poll_logs_once()
        self.root.after(1000, self.poll_logs)

    def pump(self):
        try:
            self.pump_queue()
        except tk.TclError:
            if self.closed:
                return
            raise
        self.root.after(200, self.pump)

    def tick(self):
        if self.closed:
            return
        self.tick_update(self.root.geometry())
        self.root.after(1000, self.tick)

    def update_appearance(self):
        if self.closed:
            return
        changed = False
        if self.visible and self.app_active:
            point = self.desktop_colors.cursor()
            x, y = self.root.winfo_x(), self.root.winfo_y()
            allowed = {int(self.host['hwnd'])} if self.host else set()
            if self.native_handle:
                allowed.add(self.native_handle)
            hover = bool(
                point
                and ((x <= point[0] < x + self.width and y <= point[1] < y + self.height)
                     or (self.composer_strip and self.composer_strip.contains_anchor(*point)))
                and self.desktop_colors.foreground() in allowed
            )
            if hover != self.hover:
                self.hover = hover
                changed = True
            if not hover:
                self._hold_pill = False
            if self.hover_opens_panel and self.view_mode in ('auto', 'floating') and not self._hold_pill:
                if self.panel_open != hover:
                    self.panel_open = hover
                    changed = True
            if self.skin == 'transparent' and self.composer_strip and self.panel_open:
                theme = palette(self.composer_background)
                if self.themes['header'] != theme:
                    self.themes = dict.fromkeys(self.themes, theme)
                    changed = True
            elif self.skin == 'transparent' and not self.composer_strip and time.monotonic() - self.color_sample_at >= 1:
                self.color_sample_at = time.monotonic()
                valid = 0
                self.sample_count = 0
                hero_end = (96 if self.minimal else 114) + self.feedback_height
                bands = {'header': (0, 25), 'speed': (26, hero_end - 3)}
                if not self.compact and not self.minimal:
                    bands.update(
                        usage=(hero_end + 2, 199 + self.feedback_height),
                        quota=(202 + self.feedback_height, self.logical_height - 4),
                    )
                for name, (top, bottom) in bands.items():
                    top, bottom = round(top * self.render_scale), round(bottom * self.render_scale)
                    colors = self.desktop_colors.sample(sample_points(x-7, y, self.width+14, top, bottom), allowed)
                    self.sample_count += len(colors)
                    bg = background_color(colors)
                    if bg:
                        theme = palette(bg)
                        valid += 1
                        if theme != self.themes[name]:
                            self.themes[name] = theme
                            changed = True
                self.sample_valid = valid == len(bands)
        elif self.hover:
            self.hover = False
            changed = True
        if changed:
            self.draw()
        self.root.after(120, self.update_appearance)

    def text(self, x, y, value, size, color, *, anchor='nw', bold=False, mono=False, **options):
        family = 'Consolas' if mono else 'Microsoft YaHei UI'
        return self.canvas.create_text(
            x, y, text=value, fill=color, anchor=anchor, font=(family, -size, 'bold' if bold else 'normal'), **options
        )

    def button(self, x, action, label):
        theme = self.themes['header']
        tag = 'button-' + action
        fill = theme['dim'] if self.hover_button == action else theme['bg']
        self.canvas.create_rectangle(x, 6, x + 20, 25, fill=fill, outline=theme['dim'], tags=(tag,))
        self.text(x + 10, 15, label, 11, theme['fg'], anchor='center', mono=True, tags=(tag,))

    def speed_readout(self):
        if self.loading or self.rate is None:
            return '--'
        number = compact(self.rate) if self.rate >= 10000 else f'{self.rate:.1f}'
        return ('~' if self.performance.get('kind') == 'recorded_lower_bound' else '') + number

    def speed_status(self, feedback):
        if self.error or self.notice:
            return '读取异常'
        if self.loading:
            if needs_chat_selection(feedback):
                return '待选对话'
            return '读取超时' if feedback and '超时' in feedback else ''
        if self.tail and self.tail.read_warning:
            return '记录不全'
        if self.rate is None:
            return '等待用量' if self.tail and self.tail.active else '速度未知'
        return '生成中' if self.performance.get('kind') == 'recorded_lower_bound' else '已校准'

    def feedback_line(self):
        if self.error or self.notice or (self.tail and self.tail.read_warning and not self.loading):
            return self.read_message()
        if self.loading:
            message = self.read_message()
            if '超时' in message or '同名' in message or '冲突' in message:
                return message
        elif self.rate is None and not (self.tail and self.tail.active):
            return self.read_message()
        return None

    def _place_composer(self, position, width, height):
        x, y = position
        if (width, height) != (self.width, self.height) or self._ui_pos() != position:
            self.root.geometry(f'{width}x{height}+{x}+{y}')
        self.width, self.height = width, height

    def _draw_composer_strip(self, strip, snap):
        self.logical_width, self.logical_height = strip.logical_width, strip.height
        self.render_scale = self.canvas.ui_scale = strip.scale
        self._place_composer((strip.x, strip.y), *strip.size)
        speed, total = snap['composer']
        if strip.logical_width != strip.wide:
            total = ''
        bg = self.composer_background
        paint = ('composer', strip.logical_width, strip.scale, bg, speed, total, strip.x, strip.y)
        previous = getattr(self, 'last_paint', None)
        if paint == previous:
            return
        w, h = strip.logical_width, strip.height
        font = ('Segoe UI', -13)
        physical_font = (font[0], -round(13*strip.scale))
        speed_width = self.root.tk.call('font', 'measure', physical_font, speed) / strip.scale
        total_width = self.root.tk.call('font', 'measure', physical_font, total) / strip.scale
        speed_x, total_x = strip.text_positions(speed_width, total_width)
        if previous and previous[:4] == paint[:4]:
            for tag, label, pos in (('composer-speed', speed, speed_x), ('composer-total', total, total_x)):
                self.canvas.itemconfigure(tag, text=label)
                self.canvas.coords(tag, round(pos*strip.scale), round(h/2*strip.scale))
            self.last_paint = paint
            return
        self.canvas.delete('all')
        self.motion_items = []
        self.update_motion()
        primary, secondary = composer_inks(bg)
        hit = ('button-expand',)
        self.canvas.create_rectangle(0, 0, w, h, fill=bg, outline='', tags=hit)
        self.canvas.create_text(speed_x, h/2, text=speed, font=font, fill=primary, anchor='w', tags=hit+('composer-speed',))
        if strip.logical_width == strip.wide:
            self.canvas.create_text(total_x, h/2, text=total, font=font, fill=secondary, anchor='w', tags=hit+('composer-total',))
        self.last_paint = paint

    def _text_height(self, value, size, width, bold=False):
        self._measure_canvas.itemconfigure(self._measure_text, text=value, width=width-4,
                                           font=('Microsoft YaHei UI', -size, 'bold' if bold else 'normal'))
        box = self._measure_canvas.bbox(self._measure_text)
        return box[3]-box[1]+2 if box else 0

    def _draw_stats(self, snap):
        strip = self.composer_strip
        if strip and not self.panel_open:
            self._draw_composer_strip(strip, snap)
            return
        minimal = self.minimal and not strip and not self.panel_open
        compact_view = self.compact and not strip
        full = not minimal and not compact_view
        feedback = self.feedback_line()
        status = self.speed_status(feedback)
        speed = self.speed_readout()
        average = self.average_value()
        windows = self.windows[:2] if full and not self.loading else []
        usage = None
        if full:
            totals = self.tail.totals if self.tail and not self.loading else {}
            totals = totals or {}
            output = self.tail.observed_output if self.tail and not self.loading else None
            usage = tuple(
                compact(n) if n is not None else '—'
                for n in (
                    output,
                    self.total if not self.loading else None,
                    totals.get('input_tokens'),
                    totals.get('cached_input_tokens'),
                )
            )
        self.logical_width = 236 if minimal else 326
        self.feedback_height = 38 if feedback else 0
        self.detail_heading_height = 0
        base_height = 100 if minimal else 120
        if full:
            available = self.logical_width - 32
            title = snap['header']['full_title']
            model = snap['header']['model']
            self.detail_heading = f'{title} · {model}' if model else title
            self.detail_heading_height = self._text_height(self.detail_heading, 11, available, bold=True) + 4
            cost = snap['cost']
            self.amount_height = max(18, *(self._text_height(text, 12, available//2-6)
                                          for _, text in cost_buttons(cost, self.cost_scope)))
            self.cost_detail = cost_detail_layout(cost, self.cost_scope, available,
                                                 lambda text, space: self._text_height(text, 11, space), self.round_browser)
            note_height = max(14, self._text_height(cost['note'], 10, available))
            base_height = 236 + 24*len(windows) + self.detail_heading_height + 17 + self.amount_height + 2 + self.cost_detail.height + 14 + note_height + 14
            self.probe_top = base_height + self.feedback_height - 6
            self.probe_heights = [self._text_height(line, 11, available) + 3 for line in snap['probe'].lines]
            base_height += 32 + sum(self.probe_heights)
        self.logical_height = base_height + self.feedback_height
        self.render_scale = effective_scale(self.scale, self.logical_width, self.logical_height, self.host)
        if strip:
            self.render_scale = strip.panel_scale(self.render_scale, self.logical_width, self.logical_height)
            width, height = round(self.logical_width*self.render_scale), round(self.logical_height*self.render_scale)
            self._place_composer(strip.panel_position(width, height), width, height)
        active = bool(self.tail and self.tail.active)
        quota = tuple((row.get('window_minutes'), row.get('remaining_percent'), row.get('resets_at')) for row in windows)
        paint = (
            self.render_scale,
            self.skin,
            minimal,
            compact_view,
            bool(strip),
            self.hover,
            self.hover_button,
            self.pin,
            self.follow,
            self.thread,
            self.visible,
            self.app_active,
            active,
            self.loading,
            status,
            speed,
            snap['composer'],
            average,
            feedback,
            usage,
            quota,
            snap['quota_caption'],
            tuple(snap['cost'].get(k) for k in ('turn', 'session', 'fx_date', 'note')),
            (self.cost_scope, self.cost_detail) if full else None,
            snap['probe'] if full else None,
            snap['header']['model'],
            snap['header']['chat_title'],
            snap['header']['full_title'],
            snap['turn']['duration_text'],
            snap['turn']['reasoning_badge'],
            snap['session']['cache_hit_text'],
            tuple(tuple(theme.items()) for theme in self.themes.values()),
        )
        if paint == getattr(self, 'last_paint', None):
            return
        width = round(self.logical_width * self.render_scale)
        height = round(self.logical_height * self.render_scale)
        if (width, height) != (self.width, self.height):
            self.width, self.height = width, height
            self.root.geometry(f'{width}x{height}')
            if self.host:
                self.position(self.host)
        self.canvas.ui_scale = self.render_scale
        self.canvas.delete('all')
        self.motion_items = []
        self.motion_colors = ()
        if not self.transparent_body or full:
            border = self.themes['header'].get('border', self.themes['header']['dim'])
            self.canvas.create_rectangle(0, 0, self.logical_width-1, self.logical_height-1, outline=border,
                                         fill=self.themes['header']['bg'] if self.transparent_body else '', width=1)
        if not strip:
            self.draw_drag_handle()
        self.draw_heading(status, snap, minimal)
        self.draw_readout(speed, average, snap, minimal)
        if feedback:
            y = (96 if minimal else 116) + self.detail_heading_height
            ink = self.themes['speed']
            action_tag = 'button-retry' if snap['feedback']['action'] != 'choose' else 'button-chat'
            self.canvas.create_rectangle(
                14, y, self.logical_width - 28, y + 28, fill=ink.get('tile', ink['bg']), outline=ink['accent'], tags=(action_tag,)
            )
            self.text(
                22,
                y + 14,
                feedback,
                10,
                ink['fg'],
                anchor='w',
                width=self.logical_width - 56,
                justify='left',
                tags=('feedback', action_tag),
            )
        if full:
            self.draw_usage(usage, quota, snap)
        if not strip:
            self.draw_resize_handles()
        self.update_motion()
        self.last_paint = paint

    def draw_heading(self, status, snap, minimal):
        w = self.logical_width
        ink = self.themes['header']
        if self.hover:
            buttons = [('theme', '◐'), ('mode', '▫' if minimal else '▪'), ('pin', '锁' if self.pin else '移')]
            if not minimal:
                buttons.append(('fold', '+' if self.compact else '−'))
            buttons.append(('collapse', '⌄') if self.panel_open else ('close', '×'))
            for i, (action, label) in enumerate(buttons):
                self.button(w - 12 - (len(buttons) - i) * 23, action, label)
        else:
            dur = snap['turn']['duration_text']
            suffix = f' · {dur}' if dur != '—' and not minimal else ''
            label = (status if self.follow else '固定 · ' + status) + suffix
            self.text(w - 16, 8, label, 10, ink['muted'], anchor='ne')
        left = 28 if self.hover else 16
        heights = (3, 5, 9, 6, 4, 7, 10, 6, 4, 3, 5, 3) if minimal and not self.hover else (4, 7, 10)
        self.motion_palette = [mix(ink['accent'], ink['bg'], n / 12) for n in range(13)]
        for i, h in enumerate(heights):
            x = left + i * 5
            item = self.canvas.create_rectangle(x, 21 - h, x + 3, 21, outline='', tags=('speed-motion',))
            self.motion_items.append(item)
        if minimal and self.hover:
            self.text(48, 8, status, 10, ink['muted'])
        elif self.detail_heading_height:
            self.text(16, 28, self.detail_heading, 11, ink['fg'], bold=True, width=w-32)
        elif not minimal:
            title = snap['header']['chat_title']
            model = snap['header']['model']
            heading = f'{title} · {model}' if (model and not self.hover) else title
            self.text(left + 20, 7, heading[:16], 11, ink['fg'], bold=True)

    def draw_readout(self, value, average, snap, minimal):
        ink = self.themes['speed']
        w = self.logical_width
        top, step = (30, 5) if minimal else (36, 6)
        top += self.detail_heading_height
        if value == '--' and snap['composer']:
            self.text(16, top, snap['composer'][0], 18, ink['fg'], bold=True)
        else:
            step = max(1, min(step, (w - 82) // digit_cells(value)))
            end = digits(self.canvas, 16, top, value, step, ink['fg'])
            self.text(end + 4, top + 7 * step + 1, 'tok/s', 12, ink['muted'], anchor='sw', mono=True)
        y = (74 if minimal else 90) + self.detail_heading_height
        self.text(16, y, '近 2 轮均速', 11, ink['muted'])
        self.text(
            w - 28,
            y,
            average,
            12,
            ink['fg'],
            anchor='ne',
            mono=not self.loading and self.recent.get('tokens_per_second') is not None,
        )

    def draw_usage(self, values, quota, snap):
        usage, ink = self.themes['usage'], self.themes['quota']
        w, dy = self.logical_width, self.feedback_height + self.detail_heading_height
        self.canvas.create_line(16, 114 + dy, w - 16, 114 + dy, fill=usage['dim'])
        # Section 1: Current Turn vs Session Cumulative cleanly separated
        self.text(16, 122 + dy, '本轮输出', 11, usage['muted'])
        self.text(16, 138 + dy, values[0], 19, usage['fg'], bold=True, mono=True)
        self.text(16, 164 + dy, f"推理 {snap['turn']['reasoning_badge']}", 10, usage['muted'])

        col2 = w // 2 + 4
        self.text(col2, 122 + dy, snap['session']['label'], 11, usage['muted'])
        self.text(col2, 138 + dy, values[1], 19, usage['fg'], bold=True, mono=True)
        self.text(col2, 164 + dy, f"缓存命中 {snap['session']['cache_hit_text']}", 10, usage['muted'])

        self.text(16, 184 + dy, f'总输入 {values[2]}  ·  缓存 {values[3]}', 10, usage['faint'])
        self.canvas.create_line(16, 204 + dy, w - 16, 204 + dy, fill=ink['dim'])
        self.text(16, 214 + dy, '账户额度', 11, ink['muted'])
        self.text(w - 28, 214 + dy, snap['quota_caption'] if quota else snap['quota_empty_text'], 11, ink['muted'], anchor='ne')
        for i, q in enumerate(snap['quotas']):
            y = 235 + dy + 24 * i
            bar_color = ink.get(
                {'critical': 'danger', 'warn': 'warn'}.get(q['alert_level'], 'accent'), ink['accent']
            )
            self.text(16, y, q['label'], 11, ink['muted'])
            self.canvas.create_rectangle(96, y + 7, 192, y + 11, fill=ink['dim'], outline='')
            rem = q['remaining_percent']
            if rem is not None and rem > 0:
                self.canvas.create_rectangle(96, y + 7, 96 + round(min(100, rem) * 0.96), y + 11, fill=bar_color, outline='')
            self.text(w - 28, y, q['remaining_text'], 11, bar_color if q['alert_level'] != 'ok' else ink['fg'], anchor='ne')

        cost = snap['cost']
        y = 236 + dy + 24 * len(quota)
        self.text(16, y, '费用估算 · 人民币', 11, ink['muted'])
        for i, (key, text) in enumerate(cost_buttons(cost, self.cost_scope)):
            x, col = 16+i*((w-32)//2), (w-32)//2
            action = 'cost-' + key
            tags = ('button-' + action,)
            self.canvas.create_rectangle(x, y+17, x+col-2, y+17+self.amount_height,
                                         fill=ink['bg'], outline='', tags=tags)
            color = ink['accent'] if self.cost_scope == key or self.hover_button == action else ink['fg']
            self.text(x, y+17, text, 12, color, width=col-6, tags=tags)
        basis = 'Codex 企业公开价 · ' + ('汇率 ' + cost['fx_date'] if cost['fx_date'] else '等待汇率')
        basis_y = y+17+self.amount_height+2
        if self.cost_detail.height:
            line_y = basis_y + 3
            for cell in self.cost_detail.round_cells:
                x, top = 16+cell.x, line_y+cell.y
                tags = ('button-' + cell.action,) if cell.action else ()
                if cell.action:
                    fill = ink['dim'] if self.hover_button == cell.action else ink['bg']
                    self.canvas.create_rectangle(x, top, x+cell.width, top+cell.height, fill=fill, outline='', tags=tags)
                self.text(x+cell.width-4 if cell.right else x+4, top+2, cell.text, 11, ink[cell.tone],
                          anchor='ne' if cell.right else 'nw', justify='right' if cell.right else 'left',
                          width=cell.width-8, tags=tags)
            line_y += self.cost_detail.round_height
            for i, (row, height) in enumerate(self.cost_detail.rows):
                x = 16
                for j, (text, col) in enumerate(zip(row, self.cost_detail.widths)):
                    self.text(x if j == 0 else x+col-4, line_y, text, 11, ink['muted'] if i == 0 else ink['fg'],
                              anchor='nw' if j == 0 else 'ne', justify='left' if j == 0 else 'right', width=col-4)
                    x += col
                line_y += height
            for text, height in self.cost_detail.notes:
                self.text(16, line_y, text, 11, ink['muted'], width=w-36)
                line_y += height
            basis_y += self.cost_detail.height
        self.text(16, basis_y, basis, 10, ink['muted'])
        if cost['note']:
            self.text(16, basis_y+14, cost['note'], 10, ink['muted'], width=w-32)
        panel = snap['probe']
        y = self.probe_top
        self.canvas.create_line(16, y, w-16, y, fill=ink['dim'])
        self.text(16, y+10, panel.title, 11, ink['fg'], bold=True)
        right = w-16
        for action, label in reversed(panel.buttons):
            tags = ('button-' + action,)
            left = right - (66 if len(label) > 2 else 42)
            fill = ink['dim'] if self.hover_button == action else ink['bg']
            self.canvas.create_rectangle(left, y+5, right, y+27, fill=fill, outline=ink['dim'], tags=tags)
            self.text((left+right)/2, y+16, label, 11, ink['accent'], anchor='center', tags=tags)
            right = left-6
        y += 32
        for line, height in zip(panel.lines, self.probe_heights):
            self.text(16, y, line, 11, ink['muted'], width=w-32)
            y += height

    def drag_start(self, event):
        tags = self.canvas.gettags('current')
        self._press_origin = event.x_root, event.y_root
        self._last_drag_point = self._press_origin
        self._pressed_button = None
        self._drag_moved = False
        corner = next((tag.removeprefix('resize-') for tag in tags if tag.startswith('resize-')), None)
        if corner:
            self.drag_offset = None
            self.resize_state = dict(
                corner=corner,
                pointer=(event.x_root, event.y_root),
                scale=self.render_scale,
                origin=(self.root.winfo_x(), self.root.winfo_y()),
                size=(self.width, self.height),
                base=(self.logical_width, self.logical_height),
            )
            self.canvas.configure(cursor='size_nw_se')
            self.canvas.grab_set()
            return
        button = next((tag[7:] for tag in tags if tag.startswith('button-')), None)
        if button is not None:
            self.drag_offset = None
            self._pressed_button = button
            return 'break'
        if self.pin or getattr(self, 'composer_strip', None):
            self.drag_offset = None
            return
        self.drag_offset = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())
        self.canvas.configure(cursor='fleur')

    def moved(self, event):
        if event.widget != self.root:
            return
        position = (self.root.winfo_x(), self.root.winfo_y())
        self.last_position = position

    def drag(self, event):
        if self._press_origin is None:
            return
        if not self._drag_moved:
            px, py = self._press_origin
            if abs(event.x_root-px) + abs(event.y_root-py) < max(4, round(5*self.render_scale)):
                return
            self._drag_moved = True
        self._last_drag_point = event.x_root, event.y_root
        if self.resize_state:
            state = self.resize_state
            bw, bh = state['base']
            px, py = state['pointer']
            sign = -1 if state['corner'] == 'nw' else 1
            delta = sign * ((event.x_root - px) * bw + (event.y_root - py) * bh) / (bw * bw + bh * bh)
            self.scale = normalize_scale(state['scale'] + delta)
            self.scale_var.set(self.scale)
            self.draw()
            x, y = state['origin']
            if state['corner'] == 'nw':
                x += state['size'][0] - self.width
                y += state['size'][1] - self.height
            if self.host:
                anchor = OverlayPlacement([x - self.host['x'], y - self.host['y']])
                x, y = anchor.position(self.host, self.width, self.height)
            self.root.geometry(f'{self.width}x{self.height}+{x}+{y}')
            state['position'] = (x, y)
            return
        if self.drag_offset and not self.pin:
            self.manual = True
            x, y = event.x_root - self.drag_offset[0], event.y_root - self.drag_offset[1]
            if self.host:
                x, y = self.placement.move(self.host, x, y, self.width, self.height)
            self.root.geometry(f'+{x}+{y}')

    def drag_end(self, event=None):
        click = None
        if event is not None and self._press_origin is not None:
            if (self.drag_offset or self.resize_state) and self._last_drag_point != (event.x_root, event.y_root):
                self.drag(event)
            px, py = self._press_origin
            distance = abs(event.x_root-px) + abs(event.y_root-py)
            if self._pressed_button and not self._drag_moved and distance < max(4, round(5*self.render_scale)):
                hits = self.canvas.find_overlapping(event.x, event.y, event.x, event.y)
                if hits and 'button-' + self._pressed_button in self.canvas.gettags(hits[-1]):
                    action = self._pressed_button
                    if action.startswith('probe-'):
                        click = lambda: self.probe_action(action)
                    elif action.startswith('cost-round-'):
                        click = lambda: self.navigate_cost_rounds(action)
                    else:
                        click = self.button_actions.get(action)
            elif (not self._pressed_button and not self.resize_state and not self._drag_moved
                  and distance < max(4, round(5*self.render_scale)) and self.view_mode == 'floating' and not self.panel_open):
                click = self.button_actions.get('expand')
        self._press_origin = None
        self._pressed_button = None
        if self.resize_state:
            state = self.resize_state
            self.resize_state = None
            self.canvas.grab_release()
            if self.host and 'position' in state:
                self.placement.move(self.host, *state['position'], self.width, self.height)
                self.manual = True
            if 'position' in state:
                self.save_preferences()
            self.draw()
        if self.drag_offset:
            self.drag_offset = None
            if self._drag_moved:
                self.save_preferences()
        self.canvas.configure(cursor='')
        if click:
            click()

    def double_click(self, event):
        tags = self.canvas.gettags('current')
        if any(tag.startswith('button-cost-') for tag in tags):
            return self.drag_start(event)
        if not any(tag.startswith(('button-', 'resize-')) for tag in tags):
            self.cycle_view()
        return 'break'

    def pointer_motion(self, event):
        if self.resize_state or self.drag_offset:
            return
        tags = self.canvas.gettags('current')
        hovered = next((t[7:] for t in tags if t.startswith('button-')), None)
        if hovered != self.hover_button:
            self.hover_button = hovered
            self.draw()
        if any(t.startswith('resize-') for t in tags):
            self.canvas.configure(cursor='size_nw_se')
        elif hovered:
            self.canvas.configure(cursor='hand2')
        else:
            self.canvas.configure(cursor='')

    def draw_resize_handles(self):
        theme = self.themes['header']
        w = self.logical_width
        h = self.logical_height
        inset = max(6, 6 / self.render_scale)
        size = max(14, 16 / self.render_scale)
        corners = [('se', w - inset - size, h - inset - size)]
        if self.hover:
            corners.append(('nw', inset, inset))
        for corner, x, y in corners:
            tag = 'resize-' + corner
            self.canvas.create_rectangle(x, y, x + size, y + size, fill=theme['bg'], outline='', tags=(tag,))
            if corner == 'se':
                points = (x + 4, y + size - 4, x + size - 4, y + size - 4, x + size - 4, y + 4)
            else:
                points = (x + size - 4, y + 4, x + 4, y + 4, x + 4, y + size - 4)
            self.canvas.create_line(*points, fill=theme['muted'], width=1, tags=(tag,))

    def set_scale(self, value):
        self.drag_end()
        self.scale = normalize_scale(value)
        self.refresh_composer_strip()
        self.scale_var.set(self.scale)
        self.color_sample_at = 0
        self.draw()
        self.save_preferences()

    def draw_drag_handle(self):
        if self.hover and not self.pin:
            theme = self.themes['header']
            self.canvas.create_rectangle(
                28,
                3,
                self.logical_width - (124 if self.minimal else 148),
                29,
                fill=theme['bg'],
                outline=theme['muted'],
                tags=('drag-grip',),
            )

    def toggle(self):
        if self.minimal:
            self.set_minimal(False)
            return
        self.compact = not self.compact
        self.view_mode = 'compact' if self.compact else 'expanded'
        self.save_preferences()
        self.draw()

    def set_panel_open(self, opened):
        self.panel_open = opened
        self._hold_pill = not opened
        self.draw()

    def set_view_mode(self, mode):
        if mode not in VIEW_MODES:
            return
        self.view_mode = mode
        self.panel_open = self._hold_pill = False
        if hasattr(self, 'view_var'):
            self.view_var.set(mode)
        self.minimal = mode in ('auto', 'floating')
        self.compact = mode == 'compact'
        self.refresh_composer_strip()
        if hasattr(self, 'minimal_var'):
            self.minimal_var.set(self.minimal)
        self.save_preferences()
        self.draw()

    def cycle_view(self):
        self.set_view_mode(cycle_view_mode(self.view_mode))

    def apply_skin(self):
        self.transparent_body = self.skin == 'transparent' and os.name == 'nt'
        bg = KEY if self.transparent_body else fixed_palette(self.skin)['bg']
        if os.name == 'nt':
            self.root.attributes('-transparentcolor', KEY if self.transparent_body else '')
        self.root.configure(bg=bg)
        self.canvas.configure(bg=bg)
        if self.skin != 'transparent':
            self.themes = {name: fixed_palette(self.skin) for name in self.themes}
            self.sample_valid = False
            self.sample_count = 0
        else:
            self.themes = {name: palette(DEFAULT_BG) for name in self.themes}
            self.color_sample_at = 0
        self.skin_var.set(self.skin)
        ink = self.themes['header']
        for menu in (self.menu, self.view_menu, self.skin_menu, self.size_menu, self.session_menu):
            menu.configure(
                bg=ink['bg'],
                fg=ink['fg'],
                activebackground=ink['dim'],
                activeforeground=ink['fg'],
                font=('Microsoft YaHei UI', 9),
            )

    def set_skin(self, skin):
        if skin not in SKINS:
            return
        self.skin = skin
        self.apply_skin()
        self.save_preferences()
        self.draw()

    def cycle_skin(self):
        keys = list(SKINS)
        self.set_skin(keys[(keys.index(self.skin) + 1) % len(keys)])

    def set_minimal(self, enabled):
        self.minimal = bool(enabled)
        self.minimal_var.set(self.minimal)
        if hasattr(self, 'view_mode'):
            self.view_mode = 'auto' if self.minimal else ('compact' if getattr(self, 'compact', False) else 'expanded')
            self.refresh_composer_strip()
        self.save_preferences()
        self.color_sample_at = 0
        self.draw()

    def average_value(self):
        if self.loading:
            return '—'
        rate = self.recent.get('tokens_per_second')
        if rate is not None:
            return f'{rate:.1f} tok/s'
        if self.recent.get('reason') == 'invalid_turn_sample':
            return '记录不完整'
        return f"待满 2 轮（{self.recent.get('completed_turns', 0)}/2）"

    def callback_error(self, kind, value, tb):
        self.notice = '界面更新失败 · ' + kind.__name__ + ' · 右键重读'
        if self.closed:
            return
        callbacks = {
            'pump': 200,
            'tick': 1000,
            'poll_logs': 1000,
            'refresh_names': 2000,
            'update_appearance': 120,
            'animate_speed': 65,
        }
        while tb:
            name = tb.tb_frame.f_code.co_name
            if name in callbacks:
                if name == 'animate_speed':
                    if self.motion_job is None:
                        self.motion_job = self.root.after(callbacks[name], self.animate_speed)
                else:
                    self.root.after(callbacks[name], getattr(self, name))
                break
            tb = tb.tb_next
        try:
            self.draw()
        except Exception:
            pass

    def update_motion(self):
        """Tint existing bars only when a frame changes. Idle windows have no animation timer."""
        running = self.loading or bool(self.tail and self.tail.active)
        if self.motion_items:
            count = len(self.motion_items)
            if running:
                cells = motion_cells(self.rate, True, self.loading, time.monotonic(), count)
                colors = tuple(round(cell * 12) for cell in cells)
            else:
                colors = tuple(3 + i * 8 // max(1, count - 1) for i in range(count))
            for i, (item, level) in enumerate(zip(self.motion_items, colors)):
                if not self.motion_colors or self.motion_colors[i] != level:
                    self.canvas.itemconfigure(item, fill=self.motion_palette[level])
            self.motion_colors = colors
        animate = self.visible and self.app_active and self.motion_items and running
        if animate and self.motion_job is None:
            self.motion_job = self.root.after(65, self.animate_speed)
        elif not animate and self.motion_job is not None:
            self.root.after_cancel(self.motion_job)
            self.motion_job = None

    def animate_speed(self):
        self.motion_job = None
        if not self.closed:
            self.update_motion()

    def toggle_pin(self):
        self.drag_end()
        self.pin = not self.pin
        self.pin_var.set(self.pin)
        self.save_preferences()
        self.draw()

    def context(self, event):
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    def close(self, manual=False):
        self.shutdown_background(manual=manual)
        if self.motion_job is not None:
            self.root.after_cancel(self.motion_job)
            self.motion_job = None
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def launch(thread=None, home=None, data=None, backend='auto', demo=False):
    if backend in ('auto', 'qt'):
        try:
            from hud_qt import run_qt_hud
        except ImportError:
            if backend == 'qt':
                raise
        else:
            return run_qt_hud(thread=thread, home=home, data=data, demo=demo)
    widget = Widget(thread, home, data)
    widget.run()
    return getattr(widget, 'exit_code', 0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--thread')
    parser.add_argument('--home', type=Path)
    parser.add_argument('--data', type=Path)
    parser.add_argument('--backend', choices=('auto', 'qt', 'tk'), default='auto')
    parser.add_argument('--demo', action='store_true', help='直接显示交互式磨砂浮窗体验模式（不依赖 Codex 窗口）')
    args = parser.parse_args()
    sys.exit(launch(args.thread, args.home, args.data, args.backend, demo=args.demo))
