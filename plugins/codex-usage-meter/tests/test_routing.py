import io
import json
from pathlib import Path
import struct
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from routing import ActiveRoutes,resolve_thread,dock_position,read_message

A='00000001-0000-7000-8000-000000000001'
B='00000002-0000-7000-8000-000000000002'
def event(ident=A,following=True,client='w1'):
    return dict(type='broadcast',sourceClientId=client,method='thread-stream-following-changed',
                params=dict(conversationId=ident,hostId='local',following=following))

class RoutingTests(unittest.TestCase):
    def setUp(self):self.r=ActiveRoutes();self.r.reset(True)
    def test_switch_transient_false_never_guesses_a_thread(self):
        self.r.consume(event());self.r.consume(event(following=False))
        self.assertEqual(self.r.snapshot()['ids'],[])
        self.r.consume(event(B));self.assertEqual(self.r.snapshot()['ids'],[B])
    def test_stale_unfollow_does_not_clear_new_thread(self):
        for e in (event(),event(B),event(following=False)):self.r.consume(e)
        self.assertEqual(self.r.snapshot()['ids'],[B])
    def test_two_native_windows_do_not_use_most_recent(self):
        self.r.consume(event());self.r.consume(event(B,client='w2'))
        sessions=[dict(id=A,name='对话甲'),dict(id=B,name='对话乙')]
        self.assertEqual(resolve_thread(dict(headers=['对话甲']),sessions,self.r.snapshot())[0],A)
        self.assertIsNone(resolve_thread(dict(headers=[]),sessions,self.r.snapshot())[0])
    def test_current_header_outranks_cached_ipc_route(self):
        self.r.consume(event(B))
        self.assertEqual(resolve_thread(dict(headers=['甲']),[dict(id=A,name='甲')],self.r.snapshot())[0],A)
    def test_duplicate_titles_are_ambiguous(self):
        self.assertIsNone(resolve_thread(dict(headers=['相同']),[dict(id=A,name='相同'),dict(id=B,name='相同')],dict(ids=[]))[0])
    def test_duplicate_generated_title_uses_native_id(self):
        sessions=[dict(id=A,name='sample topic'),dict(id=B,name='sample topic')]
        self.assertEqual(resolve_thread(dict(headers=['sample topic']),sessions,dict(connected=True,ids=[B]))[0],B)
    def test_short_message_anchor_overrides_stale_ipc_and_page_mapping(self):
        sessions=[dict(id=A,name='sample topic',anchors=['ping']),dict(id=B,name='sample topic',anchors=['pingg'])]
        frame=dict(headers=['sample topic'],text='sample topic\npingg\nPong!',mapped_thread=A)
        self.assertEqual(resolve_thread(frame,sessions,dict(connected=True,ids=[A]))[0],B)
    def test_known_native_page_can_resolve_duplicate_title(self):
        sessions=[dict(id=A,name='sample topic'),dict(id=B,name='sample topic')]
        self.assertEqual(resolve_thread(dict(headers=['sample topic'],mapped_thread=B,ipc_conflicts=[A]),sessions,dict(connected=True,ids=[A]))[0],B)
    def test_reused_page_identifier_conflicting_with_new_native_identity_stays_unknown(self):
        sessions=[dict(id=A,name='sample topic'),dict(id=B,name='sample topic')]
        self.assertIsNone(resolve_thread(dict(headers=['sample topic'],mapped_thread=A),sessions,dict(connected=True,ids=[B]))[0])
    def test_ipc_bound_to_different_known_page_is_not_reused(self):
        sessions=[dict(id=A,name='sample topic'),dict(id=B,name='sample topic')]
        self.assertIsNone(resolve_thread(dict(headers=['sample topic'],ipc_conflicts=[A]),sessions,dict(connected=True,ids=[A]))[0])
    def test_unique_header_works_without_ipc(self):
        self.assertEqual(resolve_thread(dict(headers=['甲']),[dict(id=A,name='甲')],dict(connected=False,ids=[]))[0],A)
    def test_current_document_title_outranks_a_renamed_chats_alias_and_content(self):
        sessions = [dict(id=A, name='原对话', aliases=['最初标题']),
                    dict(id=B, name='改名后的对话', aliases=['原对话'])]
        frame = dict(document_title='原对话', headers=['改名后的对话', '原对话'])
        self.assertEqual(resolve_thread(frame, sessions, dict(connected=True, ids=[B]))[0], A)
        self.assertEqual(resolve_thread(dict(headers=['原对话']), sessions, {})[0], A)
        self.assertEqual(resolve_thread(dict(document_title='最初标题'), sessions, {})[0], A)
        self.assertEqual(resolve_thread(dict(document_title='ChatGPT', headers=['改名后的对话']), sessions, {})[0], B)
        frame['document_title'] = '尚未入库的新对话'
        self.assertIsNone(resolve_thread(frame, sessions, dict(connected=True, ids=[A]))[0])

    def test_duplicate_current_document_titles_still_require_independent_evidence(self):
        sessions = [dict(id=A, name='同名'), dict(id=B, name='同名')]
        frame = dict(document_title='同名', headers=['其他文字'])
        self.assertIsNone(resolve_thread(frame, sessions, {})[0])
        self.assertEqual(resolve_thread(frame, sessions, dict(connected=True, ids=[B]))[0], B)
    def test_single_ipc_thread_needs_no_visible_prompt(self):
        self.r.consume(event());self.assertEqual(resolve_thread({},[],self.r.snapshot())[0],A)
    def test_unknown_header_never_shows_old_ipc_thread(self):
        self.r.consume(event());self.assertIsNone(resolve_thread(dict(headers=['新聊天']),[],self.r.snapshot())[0])
    def test_disconnect_removes_only_own_window(self):
        self.r.consume(event());self.r.consume(event(B,client='w2'))
        self.r.consume(dict(type='broadcast',method='client-status-changed',params=dict(clientId='w1',status='disconnected')))
        self.assertEqual(self.r.snapshot()['ids'],[B]);self.r.reset(False);self.assertEqual(self.r.snapshot()['ids'],[])
    def test_unknown_broadcasts_and_bad_ids_ignored(self):
        self.r.consume(event('chatgpt:hello'));self.r.consume(dict(type='broadcast',method='other',params={}))
        self.assertEqual(self.r.snapshot()['ids'],[])

    def test_repeated_disconnect_does_not_publish_a_new_route(self):
        self.assertTrue(self.r.reset(False))
        offline = self.r.snapshot()
        for _ in range(4):
            self.assertFalse(self.r.reset(False))
            self.assertEqual(self.r.snapshot(), offline)
        self.assertTrue(self.r.reset(True))
    def test_target_region_matches_reference_at_native_resolution(self):
        x,y=dock_position(dict(x=0,y=0,width=2560,height=1440,work=[0,0,2560,1400]),344,448)
        self.assertGreaterEqual(x,2175);self.assertLessEqual(x+344,2535)
        self.assertGreaterEqual(y,680);self.assertLessEqual(y+448,1356)
    def test_negative_monitor_coordinates_remain_on_same_monitor(self):
        x,y=dock_position(dict(x=-1920,y=0,width=1920,height=1080,work=[-1920,0,0,1040]),344,448)
        self.assertLess(x,0);self.assertGreaterEqual(x,-1920);self.assertGreaterEqual(y,0)
    def test_partial_utf8_wire_reads_and_ignored_large_frame(self):
        class Partial(io.BytesIO):
            def read(self,size):return super().read(min(2,size))
        data=json.dumps(event(),ensure_ascii=False).encode()
        self.assertEqual(read_message(Partial(struct.pack('<I',len(data))+data)),event())
        self.assertIsNone(read_message(io.BytesIO(struct.pack('<I',4*1024*1024+1)+b'x'*(4*1024*1024+1))))
    def test_invalid_and_truncated_frames_reject(self):
        with self.assertRaises(ValueError):read_message(io.BytesIO(struct.pack('<I',0)))
        with self.assertRaises(EOFError):read_message(io.BytesIO(struct.pack('<I',20)+b'a'))

if __name__=='__main__':unittest.main()
