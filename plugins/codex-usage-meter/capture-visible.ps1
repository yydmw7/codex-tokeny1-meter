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
                $nodes = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants,$textCondition)
                $names = [System.Collections.Generic.List[string]]::new()
                $headers = [System.Collections.Generic.List[string]]::new()
                $headerKeys = [System.Collections.Generic.List[string]]::new()
                for ($i=0; $i -lt [Math]::Min($nodes.Count,2500); $i++) {
                    $cur=$nodes.Item($i).Current
                    if (-not $cur.IsOffscreen -and $cur.Name) {
                        $names.Add($cur.Name)
                        $nr=$cur.BoundingRectangle
                        if ($nr.X -ge ($rect.X+$rect.Width*0.16) -and $nr.X -lt ($rect.X+$rect.Width*0.84) -and $nr.Y -lt ($rect.Y+145)) {
                            $headers.Add($cur.Name)
                            $headerKeys.Add(($nodes.Item($i).GetRuntimeId() -join '.'))
                        }
                    }
                }
                $text = $names -join "`n"
                if ($text.Length -gt 200000) { $text=$text.Substring($text.Length-200000) }
                $work = [System.Windows.Forms.Screen]::FromHandle($handle).WorkingArea
                $frames += @{ hwnd=$handle.ToInt64(); pid=[MeterWindow]::ProcessId($handle); title=[MeterWindow]::Title($handle); text=$text; headers=@($headers); header_keys=@($headerKeys);
                    is_codex=$true; work=@($work.Left,$work.Top,$work.Right,$work.Bottom);
                    x=[int]$rect.X; y=[int]$rect.Y; width=[int]$rect.Width; height=[int]$rect.Height }
            } catch { $failures += $_.Exception.GetType().Name }
        }
        @{ at=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds(); foreground_hwnd=[MeterWindow]::GetForegroundWindow().ToInt64(); foreground_pid=[MeterWindow]::ProcessId([MeterWindow]::GetForegroundWindow()); frames=@($frames); targets=@($targets).Count; minimized=$minimized; failures=@($failures) } | ConvertTo-Json -Depth 4 -Compress
    } catch {
        '{"frames":[],"error":"Windows UI Automation unavailable"}'
    }
    Start-Sleep -Milliseconds $IntervalMs
}
