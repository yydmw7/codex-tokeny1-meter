"""Exercise mouse gestures, animation and host polling together on a real Qt HUD."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from placement import OverlayPlacement
from skins import read_preferences

if importlib.util.find_spec('PySide6'):
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QTimer
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid
    from hud_qt import QtHUDWindow


@unittest.skipUnless(importlib.util.find_spec('PySide6'), 'Qt HUD requires PySide6')
class HUDInteractionTests(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        root = Path(self.folder.name)
        self.w = QtHUDWindow(home=root/'home', data=root/'data', start_services=False)
        self.addCleanup(self.w.meter.db.close)
        self.addCleanup(self.dispose_window)
        w = self.w
        # Keep the synthetic monitor away from real screens so Windows cannot change the test window's DPI.
        host_height = 1104
        host_top = min(screen.geometry().top() for screen in self.app.screens()) - 2 * host_height
        w.host = dict(hwnd=101, x=-4000, y=host_top, width=2048, height=host_height,
                      work=[-4000, host_top, -1952, host_top + host_height], device_pixel_ratio=1.25)
        w.placement = OverlayPlacement([2029, 879])
        w.scale = 1.2222672202554166
        w.pin = False
        w.app_active = True
        w.loading, w.rate = False, 42.2
        w.show_overlay()
        self.pointer = w.geometry().center()
        cursor = patch('hud_qt.QCursor')
        cursor.start().pos.side_effect = lambda: self.pointer
        self.addCleanup(cursor.stop)
        self.app.processEvents()

    def dispose_window(self):
        self.w.close()
        self.w.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def finish_animation(self):
        anim = self.w._morph_anim
        anim.setCurrentTime(anim.duration())
        self.w.repaint()

    def expand(self):
        self.w.set_hover_opens_panel(True)
        self.w._set_hover(True, force=True)
        self.w._commit_hover_expand()
        self.finish_animation()

    def collapse(self):
        self.w._set_hover(False, force=True)
        self.w._commit_hover_collapse()
        self.finish_animation()

    def hit(self, action):
        self.w.repaint()
        rect = next(rect for rect, key, _ in self.w._hit_regions if key == action)
        return self.w.mapToGlobal((rect.center()*self.w.render_scale).toPoint())

    def mouse(self, kind, point):
        w = self.w
        self.pointer = point
        button = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
        buttons = Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton
        event = QMouseEvent(kind, QPointF(w.mapFromGlobal(point)), QPointF(point), button, buttons, Qt.NoModifier)
        QApplication.sendEvent(w, event)

    def assert_stable(self, geometry):
        w = self.w
        for _ in range(3):
            w.position(w.host)
            w.draw()
            self.assertEqual(w.geometry(), geometry)

    def test_probe_requires_two_separate_clicks_in_expanded_panel(self):
        from fingerprint import Target
        w = self.w
        w.set_hover_opens_panel(False)
        def click(action):
            point = self.hit(action)
            self.mouse(QEvent.MouseButtonPress, point)
            self.mouse(QEvent.MouseButtonRelease, point)
            w.repaint()
        target = Target('demo', 'gpt-6.3-astra', 'high')
        with patch.object(w, 'probe_target', return_value=target), patch('fingerprint.threading.Thread') as worker:
            w.repaint()
            self.assertFalse(any(key.startswith('probe-') for _, key, _ in w._hit_regions))
            w._trigger_action('expand-pill')
            self.finish_animation()
            click('probe-open')
            confirm = w.hud_snapshot()['probe']
            self.assertIn('3.5 万 Token', confirm.lines[1])
            self.assertIn('80 秒', confirm.lines[1])
            click('probe-cancel')
            worker.assert_not_called()
            click('probe-open')
            w._trigger_action('collapse')
            self.finish_animation()
            self.assertIsNone(w.fingerprint.pending)
            w._trigger_action('expand-pill')
            self.finish_animation()
            click('probe-open')
            click('probe-start')
            worker.return_value.start.assert_called_once()
            self.assertFalse(w.hud_snapshot()['probe'].buttons)
            self.assertNotIn('probe', w.build_status_payload())

    def test_amount_click_toggles_and_switches_scopes_and_survives_a_live_refresh(self):
        w = self.w
        w.set_hover_opens_panel(False)
        snap = w.hud_snapshot()
        def detail(count):
            return dict(categories=[dict(tokens=count, amount='¥2.00') for _ in range(3)], speeds=[], efforts=[])
        snap['cost'] = dict(turn='¥6.00', session='¥12.00', note='', fx_date='2026-11-27',
                            breakdown=dict(turn=detail(100), session=detail(200)))
        def click(action):
            point = self.hit(action)
            self.mouse(QEvent.MouseButtonPress, point)
            self.mouse(QEvent.MouseButtonRelease, point)
            w.repaint()
        with patch.object(w, 'hud_snapshot', return_value=snap):
            w._trigger_action('expand-pill')
            self.finish_animation()
            collapsed = w.logical_height
            click('cost-turn')
            self.assertEqual(w.cost_scope, 'turn')
            self.assertGreater(w.logical_height, collapsed)
            click('cost-session')
            self.assertEqual(w.cost_scope, 'session')
            snap['cost']['breakdown']['session']['categories'][1]['tokens'] = 123456789
            w.draw()
            w.repaint()
            table = w._cost_detail(snap['cost'], w.logical_width)
            self.assertEqual(table.rows[2][0], ('缓存命中', '123,456,789', '¥2.00'))
            layout = w._detail_layout(snap, w.logical_width)
            self.assertEqual(layout.basis_top - layout.detail_top, table.height)
            self.assertLess(layout.basis_top, w.logical_height)
            point = self.hit('cost-session')
            self.mouse(QEvent.MouseButtonDblClick, point)
            self.mouse(QEvent.MouseButtonRelease, point)
            self.assertIsNone(w.cost_scope)
            self.assertEqual(w.logical_height, collapsed)

    def test_click_through_session_to_an_older_round_and_back(self):
        w = self.w
        w.set_hover_opens_panel(False)
        w.loading = False
        snap = w.hud_snapshot()
        cats = [dict(tokens=17, amount='¥1.23') for _ in range(3)]
        detail = dict(categories=cats, speeds=[], efforts=[])
        rows = [dict(id=f'turn-{n}',number=n,amount='¥3.69',question=f'用户问题 {n}',categories=cats,
                     speeds=[('fast','2')],efforts=['max']) for n in range(1,6)]
        w.cost = snap['cost'] = dict(turn='¥3.69',session='¥18.45',fx_date='2026-11-27',note='',
                                     breakdown=dict(turn=detail,session=detail),rounds=rows)
        def click(key):
            where = self.hit(key)
            self.mouse(QEvent.MouseButtonPress, where)
            self.mouse(QEvent.MouseButtonRelease, where)
            w.repaint()
        with patch.object(w, 'hud_snapshot', return_value=snap):
            w._trigger_action('expand-pill')
            self.finish_animation()
            click('cost-session')
            click('cost-round-open')
            click('cost-round-older')
            click('cost-round-pick-turn-1')
            w.draw()
            sheet = w._cost_detail(w.cost,w.logical_width)
            self.assertEqual(w.round_browser.selected, 'turn-1')
            self.assertIn('用户问题 1', [c.text for c in sheet.round_cells])
            self.assertEqual([row[0][2] for row in sheet.rows[1:]], ['¥1.23']*3)
            click('cost-round-list')
            click('cost-round-newer')
            click('cost-round-summary')
            self.assertFalse(w.round_browser.opened)
            self.assertEqual(w.cost_scope, 'session')

    def test_hover_polling_and_dynamic_content_always_return_to_same_pill(self):
        w = self.w
        for offset in ([2029, 879], [1240, 650], [20, 25], None):
            with self.subTest(offset=offset):
                w.placement = OverlayPlacement(offset)
                self.collapse()
                w.position(w.host)
                pill = w.geometry()
                self.expand()
                self.assert_stable(w.geometry())
                w.error = 'PermissionError'
                w.draw()
                self.assert_stable(w.geometry())
                self.collapse()
                self.assert_stable(pill)
                w.error = None

    def test_current_request_click_during_poll_then_advance_to_next_turn(self):
        from telemetry import SessionTelemetry
        from test_costs import state, usage
        w = self.w
        w.set_hover_opens_panel(False)
        w.loading = False
        w.thread = w.confirmed_thread = w.load_target = 'chat'
        w.price_catalog.state = state()
        tail = SessionTelemetry('unused', w.thread)
        def record(kind, second, **payload):
            tail.consume(dict(type=kind, timestamp=f'2026-11-27T12:00:{second:02}Z', payload=payload))
        def click(action):
            point = self.hit(action)
            self.mouse(QEvent.MouseButtonPress, point)
            self.mouse(QEvent.MouseButtonRelease, point)
            w.repaint()
        def labels():
            return [c.text for c in w._cost_detail(w.cost, w.logical_width).round_cells]
        record('event_msg', 0, type='task_started', turn_id='one')
        record('turn_context', 1, turn_id='one', model='gpt-a', effort='max', service_tier='priority')
        record('token_usage_record', 2, turn_id='one', response_id='first', usage=usage())
        w.accept_tail(tail)
        w._trigger_action('expand-pill')
        self.finish_animation()
        click('cost-turn')
        with w.read_locks['chat']:
            click('cost-round-requests-open-one')
            self.assertIn('正在读取请求明细…', labels())
        w.sync_performance()
        w.draw()
        self.assertIn('gpt-a · 思考 Max · 快速档 ×2', labels())
        self.assertNotIn('rounds', w.build_status_payload()['estimated_cost_cny'])
        record('event_msg', 3, type='task_started', turn_id='two')
        w.q.put(('polled', (w.epoch, tail)))
        w.pump_queue()
        self.assertIsNone(w.round_browser.request_turn)
        self.assertIn('等待记录', labels())
        click('cost-round-requests-open-two')
        self.assertIn('等待本轮请求用量落盘。', labels())
        w._trigger_action('collapse')
        self.assertFalse(w.isVisible())  # Still no speed, total or output for a collapsed pill.
        record('token_usage_record', 4, turn_id='two', response_id='second', usage=usage())
        w.q.put(('polled', (w.epoch, tail)))
        w.pump_queue()
        self.assertTrue(w.isVisible())

    def test_dragging_title_previews_drop_and_survives_release_polling_and_restart(self):
        w = self.w
        self.expand()
        press = self.hit('chat-title')
        with patch.object(w, 'choose') as choose:
            self.mouse(QEvent.MouseButtonPress, press)
            self.mouse(QEvent.MouseMove, press+QPoint(2, 1))
            self.assertEqual(w._display_state, 'expanded')
            drop = press+QPoint(-290, -145)
            self.mouse(QEvent.MouseMove, drop)
            preview = w.geometry()
            self.assertEqual(w._display_state, 'pill')
            self.assertTrue(preview.contains(drop))
            self.mouse(QEvent.MouseButtonRelease, drop)
            self.assert_stable(preview)
            w._commit_hover_expand()
            self.assertEqual(w._display_state, 'pill')
            choose.assert_not_called()
        self.collapse()
        self.expand()
        self.collapse()
        self.assert_stable(preview)
        prefs = read_preferences(w.preferences_path)
        restored = OverlayPlacement(prefs['position'], prefs['position_size'])
        size = (preview.width(), preview.height())
        self.assertEqual(restored.anchored_position(w.host, *size, size), (preview.x(), preview.y()))
        moved = dict(w.host, x=w.host['x']+15)
        w.position(moved)
        self.assertEqual(w.pos(), preview.topLeft()+QPoint(15, 0))

    def test_release_activates_the_original_button_once_and_drag_away_cancels_it(self):
        w = self.w
        self.expand()
        pos = self.hit('theme')
        old = w.skin
        self.mouse(QEvent.MouseButtonPress, pos)
        self.assertEqual(w.skin, old)
        self.mouse(QEvent.MouseMove, pos+QPoint(50, 35))
        self.mouse(QEvent.MouseButtonRelease, pos)
        self.assertEqual(w.skin, old)
        self.mouse(QEvent.MouseButtonPress, pos)
        self.mouse(QEvent.MouseButtonRelease, pos+QPoint(1, 0))
        self.assertNotEqual(w.skin, old)
        with patch.object(w, 'choose') as choose:
            pos = self.hit('chat-title')
            self.mouse(QEvent.MouseButtonPress, pos)
            choose.assert_not_called()
            self.mouse(QEvent.MouseButtonRelease, pos)
            choose.assert_called_once()
            w._trigger_action('choose')
            self.assertEqual(choose.call_count, 2)

    def test_drag_during_expansion_and_locked_drag(self):
        w = self.w
        w.set_hover_opens_panel(True)
        w.hover = True
        w._commit_hover_expand()
        w._morph_anim.setCurrentTime(75)
        w.repaint()
        press = w.mapToGlobal(QPoint(32, w.geometry().height()//2))
        self.mouse(QEvent.MouseButtonPress, press)
        held = w.geometry()
        w.position(w.host)
        self.assertEqual(w.geometry(), held)
        drop = press+QPoint(-150, 90)
        self.mouse(QEvent.MouseButtonRelease, drop)  # Last motion may be coalesced.
        self.assertEqual(w._display_state, 'pill')
        self.assertTrue(w.geometry().contains(drop))
        self.assert_stable(w.geometry())
        w.pin = True
        held = w.geometry()
        press = held.center()
        self.mouse(QEvent.MouseButtonPress, press)
        self.mouse(QEvent.MouseMove, press+QPoint(-80, 40))
        self.mouse(QEvent.MouseButtonRelease, press+QPoint(-80, 40))
        self.assert_stable(held)

    def test_single_click_is_default_and_open_panel_survives_pointer_exit(self):
        w = self.w
        self.assertFalse(w.hover_opens_panel)
        w._set_hover(True, force=True)
        w._commit_hover_expand()
        self.assertFalse(w._expand_timer.isActive())
        self.assertEqual(w._display_state, 'pill')
        pos = w.geometry().center()
        self.mouse(QEvent.MouseButtonPress, pos)
        self.mouse(QEvent.MouseButtonRelease, pos)
        self.finish_animation()
        self.collapse()  # Just a pointer exit and its timer.
        self.assertTrue(w.panel_open)
        pos = self.hit('collapse')
        self.mouse(QEvent.MouseButtonPress, pos)
        self.mouse(QEvent.MouseButtonRelease, pos)
        self.finish_animation()
        self.assertEqual(w._display_state, 'pill')

    def test_selecting_a_chat_finishes_after_mouse_release_then_disposes_the_picker(self):
        w = self.w
        w.sessions = [dict(id='chat-a', name='对话甲'), dict(id='chat-b', name='对话乙')]
        with patch.object(w, 'bind') as bind:
            w.choose()
            picker = w.selector
            self.assertIs(picker.parentWidget(), w)
            picker._search.setText('对话乙')
            point = picker._list.visualItemRect(picker._list.item(0)).center()
            during_click = []
            picker._list.itemClicked.connect(lambda _: during_click.append((w.selector is picker, bind.called)))
            QTest.mouseClick(picker._list.viewport(), Qt.LeftButton, Qt.NoModifier, point)
            self.app.processEvents()
            self.assertEqual(during_click, [(True, False)])
            bind.assert_called_once_with('chat-b', manual=True)
            self.assertIsNone(w.selector)
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)
            self.assertFalse(isValid(picker))
            w.choose()
            # Cancelling a queued choice must not bind a chat after closing the window.
            w.selector._pick_item(w.selector._list.item(0))
            w._ui_close_selector()
            self.app.processEvents()
            bind.assert_called_once()
        with patch.object(w, 'enable_follow') as follow:
            w.choose()
            QTest.mouseClick(w.selector._follow_btn, Qt.LeftButton)
            self.app.processEvents()
            follow.assert_called_once()
            self.assertIsNone(w.selector)

    def test_settings_menu_enables_and_persists_hover(self):
        w = self.w
        def change_setting():
            menu = QApplication.activePopupWidget()
            settings = next(action.menu() for action in menu.actions() if action.text() == '面板设置')
            settings.actions()[0].trigger()
            menu.close()
        QTimer.singleShot(0, change_setting)
        w._show_context_menu(w.geometry().center())
        self.assertTrue(read_preferences(w.preferences_path)['hover_opens_panel'])
        w._set_hover(True, force=True)
        w._commit_hover_expand()
        self.finish_animation()
        self.assertTrue(w.panel_open)
        self.collapse()
        self.assertFalse(w.panel_open)

    def test_context_menu_does_not_expand_a_pill_or_change_its_drop(self):
        w = self.w
        pill = w.geometry()
        observed = []
        def dismiss():
            w._commit_hover_expand()
            w.position(w.host)
            w.draw()
            observed.append((w._display_state, w.geometry()))
            QApplication.activePopupWidget().close()
        QTimer.singleShot(0, dismiss)
        w._show_context_menu(pill.center())
        self.assertEqual(observed, [('pill', pill)])
        self.assert_stable(pill)
