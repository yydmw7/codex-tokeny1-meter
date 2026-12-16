"""Replay the Windows collector against in-memory UIA elements, without desktop input."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from composer import ComposerStrip, free_composer_slot
from routing import resolve_thread


FIXTURE = r"""
. .\capture-visible.ps1
function New-Element($type, $name, $x, $y, $w, $h = 28, $children = @()) {
    $info = [pscustomobject]@{
        Name=$name; IsOffscreen=$false; ControlType=[System.Windows.Automation.ControlType]::$type
        BoundingRectangle=[System.Windows.Rect]::new($x,$y,$w,$h)
    }
    $node = [pscustomobject]@{ Current=$info; Cached=$info; Children=$children; Parent=$null }
    $node | Add-Member ScriptMethod GetRuntimeId { 1,2,3 }
    $node | Add-Member ScriptMethod FindAll {
        param($scope, $condition)
        if ($condition.Property -eq $nameProperty) {
            return $this.Children | Where-Object { $_.Current.Name -eq $condition.Value }
        }
        $this.Children
    }
    $node
}
$walker = [pscustomobject]@{}
$walker | Add-Member ScriptMethod GetParent { param($element) $element.Parent }
$root = [pscustomobject]@{ Bars=@(); Buttons=@() }
$root | Add-Member ScriptMethod FindAll {
    param($scope, $condition)
    if ($condition -eq $toolbarCondition) { return $this.Bars }
    $this.Buttons
}
function Read-Layout($doc) {
    $bar = Get-MainChatToolbar $root $doc
    $row = @(Get-ComposerControls $root $bar $walker)
    @{ document_title=$doc; headers=@($bar.title); header_keys=@($bar.key); composer_controls=$row }
}
$label = New-Element Text '项目对话' 43 50 130 17
$chat = New-Element ToolBar '聊天工具栏' 36 36 1835 46 @($label)
$root.Bars = @($chat)
$permission = New-Element Button '更改权限' 628 998 70
$model = New-Element Button 'GPT-6.3 Astra Max' 1124 998 124
$ring = New-Element Image '上下文用量' 1104 1004 17 16
$editor = New-Element Edit '和 Codex 一起工作' 604 950 712 40
$group = New-Element Group '' 592 936 736 98 @($editor,$permission,$ring,$model)
$permission.Parent = $group
$empty = New-Element Button '更改权限' 830 998 0
$root.Buttons = @($permission,$empty)
$collapsed = Read-Layout 'ChatGPT'
$permission.Parent = New-Element Group '' 600 998 98 28 @($permission)
$permission.Parent.Parent = $group
$nested = Read-Layout '项目对话'
$other = New-Element Button '更改权限' 1480 998 70
$root.Buttons = @($permission,$other)
$ambiguous = Read-Layout '项目对话'
$chat.Current.BoundingRectangle = [System.Windows.Rect]::new(36,36,1260,46)
$split = Read-Layout '项目对话'
$root.Bars += New-Element ToolBar '聊天工具栏' 1300 36 600 46 @($label)
$duplicate = Read-Layout 'ChatGPT'
@{ collapsed=$collapsed; nested=$nested; ambiguous=$ambiguous; split=$split; duplicate=$duplicate } |
    ConvertTo-Json -Compress -Depth 8
"""


@unittest.skipUnless(os.name == 'nt', 'Windows UI Automation collector')
class CaptureLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        result = subprocess.run(
            ['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', FIXTURE],
            cwd=ROOT, capture_output=True, encoding='utf-8', errors='replace', timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if result.returncode:
            raise AssertionError(result.stderr)
        cls.frames = json.loads(result.stdout)

    def test_collapsed_toolbar_recovers_left_title_even_with_generic_document(self):
        frame = self.frames['collapsed']
        self.assertEqual(frame['header_keys'], ['1.2.3'])
        self.assertEqual(resolve_thread(frame, [dict(id='main', name='项目对话')], {})[0], 'main')

    def test_visible_row_survives_empty_anchor_nested_buttons_and_side_chat(self):
        for layout in ('collapsed', 'nested', 'split'):
            with self.subTest(layout=layout):
                slot = free_composer_slot(self.frames[layout]['composer_controls'])
                self.assertEqual(slot, (698, 998, 1104, 1026))
                strip = ComposerStrip.fit(dict(x=0, y=0, width=1920, height=1050,
                                               work=[0, 0, 1920, 1032], composer_slot=slot))
                self.assertEqual((strip.x, strip.y, strip.size), (888, 1000, (212, 24)))

    def test_ambiguous_rows_do_not_pick_an_arbitrary_chat(self):
        for layout in ('ambiguous', 'duplicate'):
            self.assertEqual(self.frames[layout]['composer_controls'], [])
