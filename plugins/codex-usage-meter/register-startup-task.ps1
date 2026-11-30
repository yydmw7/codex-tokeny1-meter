param([string]$Python,[string]$Launcher,[string]$Config,[string]$Backup,[switch]$Remove)
$ErrorActionPreference='Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$taskName='CodexUsagePixelMeter'
if ($Remove) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    if ((Test-Path -LiteralPath ($Backup+'.baseline.json')) -and (Test-Path -LiteralPath $Backup)) {
        $baseline=Get-Content -LiteralPath ($Backup+'.baseline.json') -Raw | ConvertFrom-Json
        if ($baseline.had_previous) { Register-ScheduledTask -TaskName $taskName -Xml (Get-Content -LiteralPath $Backup -Raw) -Force | Out-Null }
    }
    @{autostart_removed=$true} | ConvertTo-Json -Compress
    exit
}
$identity=[System.Security.Principal.WindowsIdentity]::GetCurrent()
$user=$identity.Name
function Test-CurrentIdentity([string]$name) {
    if (-not $name) { return $false }
    if ($name -eq $identity.User.Value) { return $true }
    try {
        return ([System.Security.Principal.NTAccount]$name).Translate([System.Security.Principal.SecurityIdentifier]).Value -eq $identity.User.Value
    } catch [System.Security.Principal.IdentityNotMappedException] { return $false }
}
$old=Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if (-not (Test-Path -LiteralPath ($Backup+'.baseline.json'))) {
    if ($old) { Export-ScheduledTask -TaskName $taskName | Set-Content -LiteralPath $Backup -Encoding Unicode }
    @{had_previous=[bool]$old} | ConvertTo-Json -Compress | Set-Content -LiteralPath ($Backup+'.baseline.json') -Encoding UTF8
}
$arguments='"'+$Launcher+'"'
$directory=Split-Path -Parent $Launcher
# The task calls a stable launcher. Its owner may grant Run without granting Write.
if ($old -and $old.Actions.Count -eq 1 -and $old.Triggers.Count -eq 1) {
    $action=$old.Actions[0]
    $trigger=$old.Triggers[0]
    $settings=$old.Settings
    if ($action.Execute -eq $Python -and $action.Arguments -eq $arguments -and $action.WorkingDirectory -eq $directory -and
        $trigger.CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger' -and $trigger.Enabled -and (Test-CurrentIdentity $trigger.UserId) -and
        $old.Principal.LogonType -eq 'Interactive' -and $old.Principal.RunLevel -eq 'Limited' -and (Test-CurrentIdentity $old.Principal.UserId) -and
        $settings.Enabled -and $settings.AllowDemandStart -and $settings.MultipleInstances -eq 'IgnoreNew' -and $settings.ExecutionTimeLimit -eq 'PT0S' -and
        -not $settings.DisallowStartIfOnBatteries -and -not $settings.StopIfGoingOnBatteries) {
        @{reused=$true;task_name=$taskName} | ConvertTo-Json -Compress
        exit
    }
}
$action=New-ScheduledTaskAction -Execute $Python -Argument $arguments -WorkingDirectory $directory
$trigger=New-ScheduledTaskTrigger -AtLogOn -User $user
$principal=New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
@{registered=$true;task_name=$taskName;interactive_user=$user} | ConvertTo-Json -Compress
