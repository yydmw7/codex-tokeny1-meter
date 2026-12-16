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
function Get-MainChatToolbar($root, $documentTitle) {
    # The header moves all the way to the left when the navigation sidebar closes.
    # Prefer the actual title element, independent of the window width or zoom.
    $hasTitle = $documentTitle -and $documentTitle -notin 'ChatGPT','Codex'
    $labelCondition = $textCondition
    if ($hasTitle) {
        $labelCondition = [System.Windows.Automation.PropertyCondition]::new($nameProperty, $documentTitle)
    }
    $matchesFound = @(
        foreach ($bar in $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $toolbarCondition)) {
            $info = $bar.Current
            $bounds = $info.BoundingRectangle
            if ($info.IsOffscreen -or $bounds.IsEmpty -or $bounds.Width -le 0 -or $bounds.Height -le 0) { continue }
            if (-not $hasTitle -and $info.Name -notin '聊天工具栏','聊天工具列','Chat toolbar') { continue }
            $labels = @($bar.FindAll([System.Windows.Automation.TreeScope]::Descendants, $labelCondition) |
                Where-Object { -not $_.Current.IsOffscreen -and $_.Current.Name -and -not $_.Current.BoundingRectangle.IsEmpty })
            # A named button and its text child can both match the document title.
            if ($labels.Count -eq 0 -or (-not $hasTitle -and $labels.Count -ne 1)) { continue }
            $label = $labels[-1]
            @{ title=$label.Current.Name; key=($label.GetRuntimeId() -join '.'); bounds=$bounds }
        }
    )
    if ($matchesFound.Count -eq 1) { $matchesFound[0] }
}

function Get-ComposerRow($controls) {
    # Use one cached layout for both anchors and all occupied spaces. The live
    # permission button can move while the sidebar is animating.
    $items = foreach ($control in $controls) {
        $item = $control.Cached
        $bounds = $item.BoundingRectangle
        if ($item.IsOffscreen -or $bounds.IsEmpty -or $bounds.Width -le 0 -or $bounds.Height -le 0) { continue }
        $role = 'occupied'
        if ($item.ControlType -in [System.Windows.Automation.ControlType]::Button,[System.Windows.Automation.ControlType]::ComboBox) {
            if ($permissionNames -contains $item.Name) { $role = 'permission' }
            elseif ($item.Name -match '^(?:GPT[ -]?\d|o\d(?:[- ]|$)|(?:select|change|choose) model\b|(?:选择|切换|更改|選擇|切換)模型)') { $role = 'model' }
        }
        @{ role=$role; bounds=@($bounds.Left,$bounds.Top,$bounds.Right,$bounds.Bottom) }
    }
    $permissions = @($items | Where-Object role -eq 'permission')
    if ($permissions.Count -ne 1) { return }
    $permission = $permissions[0].bounds
    $items | Where-Object { $_.bounds[3] -gt $permission[1] -and $_.bounds[1] -lt $permission[3] }
}

function Get-ComposerControls($root, $toolbar, $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker) {
    $anchors = @(
        foreach ($anchor in $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $permissionCondition)) {
            $item = $anchor.Current
            $box = $item.BoundingRectangle
            if ($item.IsOffscreen -or $box.IsEmpty -or $box.Width -le 0 -or $box.Height -le 0) { continue }
            if ($toolbar -and ($box.Left -lt $toolbar.bounds.Left -or $box.Right -gt $toolbar.bounds.Right -or
                $box.Top -lt $toolbar.bounds.Bottom)) { continue }
            $anchor
        }
    )
    if ($anchors.Count -ne 1) { return }
    $group = $walker.GetParent($anchors[0])
    # A compact layout can put the left buttons in a separate nested group.
    # Stop at the editor rather than looking for a model in the message history.
    for ($depth = 0; $depth -lt 2 -and $null -ne $group; $depth++) {
        $scope = $rowCache.Activate()
        try { $controls = $group.FindAll([System.Windows.Automation.TreeScope]::Descendants, $rowCondition) }
        finally { $scope.Dispose() }
        $row = @(Get-ComposerRow $controls)
        if ($depth -eq 0 -and $row.role -contains 'model') { return $row }
        $editors = @($controls | Where-Object { $_.Cached.ControlType -eq [System.Windows.Automation.ControlType]::Edit -and -not $_.Cached.IsOffscreen })
        if ($depth -eq 1) {
            if ($editors.Count -eq 1 -and $row.role -contains 'model') { return $row }
            return
        }
        if ($editors.Count -gt 0) { return }
        $group = $walker.GetParent($group)
    }
}

if ($MyInvocation.InvocationName -eq '.') { return }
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
                $toolbar = $null
                try {
                    $toolbar = Get-MainChatToolbar $root $documentTitle
                } catch { $toolbar = $null }
                $mainChat = $toolbar.bounds
                try { $composer = @(Get-ComposerControls $root $toolbar) } catch { $composer = @() }
                $nodes = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants,$textCondition)
                $names = [System.Collections.Generic.List[string]]::new()
                $headers = [System.Collections.Generic.List[string]]::new()
                $headerKeys = [System.Collections.Generic.List[string]]::new()
                if ($toolbar) {
                    $headers.Add($toolbar.title)
                    $headerKeys.Add($toolbar.key)
                }
                for ($i=0; $i -lt [Math]::Min($nodes.Count,2500); $i++) {
                    $cur=$nodes.Item($i).Current
                    if (-not $cur.IsOffscreen -and $cur.Name) {
                        $nr=$cur.BoundingRectangle
                        if ($null -ne $mainChat -and ($nr.X -lt $mainChat.Left -or $nr.X -ge $mainChat.Right)) { continue }
                        $names.Add($cur.Name)
                        if (-not $toolbar -and $nr.X -ge ($rect.X+$rect.Width*0.16) -and $nr.X -lt ($rect.X+$rect.Width*0.84) -and $nr.Y -lt ($rect.Y+145)) {
                            $headers.Add($cur.Name)
                            $headerKeys.Add(($nodes.Item($i).GetRuntimeId() -join '.'))
                        }
                    }
                }
                $text = $names -join "`n"
                if ($text.Length -gt 200000) { $text=$text.Substring($text.Length-200000) }
                $work = [System.Windows.Forms.Screen]::FromHandle($handle).WorkingArea
                # A sidebar transition can replace the button group mid-sample.
                # Check the fresh tree once before reporting an absent row.
                if ($toolbar -and -not $composer.Count -and $handle -eq [MeterWindow]::GetForegroundWindow()) {
                    try {
                        $fresh = Get-MainChatToolbar $root $documentTitle
                        if ($fresh.title -eq $toolbar.title) { $composer = @(Get-ComposerControls $root $fresh) }
                    } catch { $composer = @() }
                }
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
