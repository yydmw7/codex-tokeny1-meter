param([int]$IntervalMs = 650)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Text;
using System.Runtime.InteropServices;
public static class MeterWindow {
 [DllImport("user32.dll")] public static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
 [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
 [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
 [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
 [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
 [DllImport("user32.dll", CharSet=CharSet.Unicode)] static extern int GetWindowText(IntPtr h, StringBuilder text, int size);
 delegate bool EnumProc(IntPtr h, IntPtr p);
 [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc fn, IntPtr p);
 public static IntPtr[] Windows() {
  var result=new List<IntPtr>();
  EnumWindows((h,p)=>{if(IsWindowVisible(h))result.Add(h);return true;},IntPtr.Zero);
  return result.ToArray();
 }
 public static uint ProcessId(IntPtr h) {uint pid;GetWindowThreadProcessId(h,out pid);return pid;}
 public static string Title(IntPtr h) {var b=new StringBuilder(512);GetWindowText(h,b,512);return b.ToString();}
}
'@
try { [void][MeterWindow]::SetThreadDpiAwarenessContext([IntPtr](-4)) } catch [System.Management.Automation.MethodInvocationException] { }
$textCondition = [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::Text)
$documentCondition = [System.Windows.Automation.AndCondition]::new(
    [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::Document),
    [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::AutomationIdProperty,'RootWebArea')
)

# Read the composer's accessibility controls without focusing the editor. Cache
# the small group's properties in one UIA request per window sample.
$nameProperty = [System.Windows.Automation.AutomationElement]::NameProperty
$typeProperty = [System.Windows.Automation.AutomationElement]::ControlTypeProperty
$permissionNames = '更改权限','更改權限','变更权限','完全访问','Change permissions','Change permission mode','Full access','Default permissions'
$permissionConditions = foreach ($name in $permissionNames) {
    [System.Windows.Automation.PropertyCondition]::new($nameProperty, $name, [System.Windows.Automation.PropertyConditionFlags]::IgnoreCase)
}
$permissionCondition = [System.Windows.Automation.AndCondition]::new(
    [System.Windows.Automation.PropertyCondition]::new($typeProperty, [System.Windows.Automation.ControlType]::Button),
    [System.Windows.Automation.OrCondition]::new([System.Windows.Automation.Condition[]]$permissionConditions)
)
$rowTypes = 'Button','ComboBox','CheckBox','Hyperlink','Edit','RadioButton','Text','SplitButton','MenuItem','Image','ProgressBar','Slider'
$rowConditions = foreach ($type in $rowTypes) {
    [System.Windows.Automation.PropertyCondition]::new($typeProperty, [System.Windows.Automation.ControlType]::$type)
}
$rowCondition = [System.Windows.Automation.OrCondition]::new([System.Windows.Automation.Condition[]]$rowConditions)
$rowCache = [System.Windows.Automation.CacheRequest]::new()
$rowCache.Add($nameProperty)
$rowCache.Add($typeProperty)
$rowCache.Add([System.Windows.Automation.AutomationElement]::BoundingRectangleProperty)
$rowCache.Add([System.Windows.Automation.AutomationElement]::IsOffscreenProperty)

$toolbarCondition = [System.Windows.Automation.PropertyCondition]::new($typeProperty, [System.Windows.Automation.ControlType]::ToolBar)
function Get-MainChatBounds($root, $documentTitle) {
    if (-not $documentTitle -or $documentTitle -in 'ChatGPT','Codex') { return }
    $titleCondition = [System.Windows.Automation.PropertyCondition]::new($nameProperty, $documentTitle)
    $matchesFound = @(
        foreach ($bar in $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $toolbarCondition)) {
            if ($bar.Current.IsOffscreen) { continue }
            $label = $bar.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $titleCondition)
            if ($null -ne $label -and -not $label.Current.IsOffscreen) { $bar.Current.BoundingRectangle }
        }
    )
    if ($matchesFound.Count -eq 1 -and $matchesFound[0].Width -gt 0) { $matchesFound[0] }
}

function Get-ComposerControls($anchors) {
    if ($anchors.Count -ne 1) { return }
    $permission = $anchors[0].Current.BoundingRectangle
    if ($permission.IsEmpty -or $permission.Height -le 0) { return }
    $group = [System.Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($anchors[0])
    if ($null -eq $group) { return }
    $scope = $rowCache.Activate()
    try { $controls = $group.FindAll([System.Windows.Automation.TreeScope]::Descendants, $rowCondition) }
    finally { $scope.Dispose() }
    foreach ($control in $controls) {
        $item = $control.Cached
        $bounds = $item.BoundingRectangle
        if ($item.IsOffscreen -or $bounds.IsEmpty -or $bounds.Width -le 0 -or $bounds.Height -le 0 -or
            $bounds.Bottom -le $permission.Top -or $bounds.Top -ge $permission.Bottom) { continue }
        $role = 'occupied'
        if ($item.ControlType -in [System.Windows.Automation.ControlType]::Button,[System.Windows.Automation.ControlType]::ComboBox) {
            if ($permissionNames -contains $item.Name) { $role = 'permission' }
            elseif ($item.Name -match '^(?:GPT[ -]?\d|o\d(?:[- ]|$)|(?:select|change|choose) model\b|(?:选择|切换|更改|選擇|切換)模型)') { $role = 'model' }
        }
        @{ role=$role; bounds=@($bounds.Left,$bounds.Top,$bounds.Right,$bounds.Bottom) }
    }
}

while ($true) {
    $frames = @()
    $failures = @()
    $minimized = 0
    try {
        $processIds = @{}
        Get-Process | Where-Object { $_.ProcessName -match '^(Codex|ChatGPT)$' -and $_.Path -match '(OpenAI[.\\]Codex|OpenAI\\Codex)' } | ForEach-Object { $processIds[[uint32]$_.Id]=$true }
        $targets = [MeterWindow]::Windows() | Where-Object { $processIds.ContainsKey([MeterWindow]::ProcessId($_)) }
        foreach ($handle in $targets) {
            try {
                if ([MeterWindow]::IsIconic($handle)) { $minimized++; continue }
                $root = [System.Windows.Automation.AutomationElement]::FromHandle($handle)
                $rect = $root.Current.BoundingRectangle
                $documentTitle = ''
                try {
                    $document = $root.FindFirst([System.Windows.Automation.TreeScope]::Descendants,$documentCondition)
                    if ($null -ne $document) {
                        $doc = $document.Current
                        if (-not $doc.IsOffscreen -and $doc.BoundingRectangle.Width -ge $rect.Width*0.8 -and $doc.BoundingRectangle.Height -ge $rect.Height*0.75) {
                            $documentTitle = $doc.Name
                        }
                    }
                } catch { $documentTitle = '' }
                # Side chats have their own composer. Only use the column under the
                # toolbar that names the current document, never mix the two chats.
                $mainChat = $null
                $anchors = @()
                try {
                    $anchors = @($root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $permissionCondition) | Where-Object { -not $_.Current.IsOffscreen })
                    if ($anchors.Count -gt 1) {
                        $mainChat = Get-MainChatBounds $root $documentTitle
                        if ($null -ne $mainChat) {
                            $anchors = @($anchors | Where-Object {
                                $box = $_.Current.BoundingRectangle
                                $box.Left -ge $mainChat.Left -and $box.Right -le $mainChat.Right -and $box.Top -ge $mainChat.Bottom
                            })
                        }
                    }
                } catch { $anchors = @() }
                $nodes = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants,$textCondition)
                $names = [System.Collections.Generic.List[string]]::new()
                $headers = [System.Collections.Generic.List[string]]::new()
                $headerKeys = [System.Collections.Generic.List[string]]::new()
                for ($i=0; $i -lt [Math]::Min($nodes.Count,2500); $i++) {
                    $cur=$nodes.Item($i).Current
                    if (-not $cur.IsOffscreen -and $cur.Name) {
                        $nr=$cur.BoundingRectangle
                        if ($null -ne $mainChat -and ($nr.X -lt $mainChat.Left -or $nr.X -ge $mainChat.Right)) { continue }
                        $names.Add($cur.Name)
                        if ($nr.X -ge ($rect.X+$rect.Width*0.16) -and $nr.X -lt ($rect.X+$rect.Width*0.84) -and $nr.Y -lt ($rect.Y+145)) {
                            $headers.Add($cur.Name)
                            $headerKeys.Add(($nodes.Item($i).GetRuntimeId() -join '.'))
                        }
                    }
                }
                $text = $names -join "`n"
                if ($text.Length -gt 200000) { $text=$text.Substring($text.Length-200000) }
                $work = [System.Windows.Forms.Screen]::FromHandle($handle).WorkingArea
                try { $composer = @(Get-ComposerControls $anchors) } catch { $composer = @() }
                $frames += @{ hwnd=$handle.ToInt64(); pid=[MeterWindow]::ProcessId($handle); title=[MeterWindow]::Title($handle); document_title=$documentTitle; text=$text; headers=@($headers); header_keys=@($headerKeys);
                    composer_controls=$composer;
                    is_codex=$true; work=@($work.Left,$work.Top,$work.Right,$work.Bottom);
                    x=[int]$rect.X; y=[int]$rect.Y; width=[int]$rect.Width; height=[int]$rect.Height }
            } catch { $failures += $_.Exception.GetType().Name }
        }
        @{ at=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds(); foreground_hwnd=[MeterWindow]::GetForegroundWindow().ToInt64(); foreground_pid=[MeterWindow]::ProcessId([MeterWindow]::GetForegroundWindow()); frames=@($frames); targets=@($targets).Count; minimized=$minimized; failures=@($failures) } | ConvertTo-Json -Depth 7 -Compress
    } catch {
        '{"frames":[],"error":"Windows UI Automation unavailable"}'
    }
    Start-Sleep -Milliseconds $IntervalMs
}
