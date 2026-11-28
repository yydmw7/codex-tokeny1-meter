import sys
from pathlib import Path
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from live import visible_reply

class RoutingTests(unittest.TestCase):
    def test_other_chat_and_short_prompt_are_not_identifiers(self):
        self.assertIsNone(visible_reply('另一个对话','请统计当前这个项目的用量数据'))
        self.assertIsNone(visible_reply('继续 这是正文','继续'))
    def test_long_prompt_identifies_bound_window(self):
        prompt='帮我分析这个项目的性能问题'
        self.assertIsNotNone(visible_reply('菜单 '+prompt+' 这是输出',prompt))

if __name__=='__main__':unittest.main()
