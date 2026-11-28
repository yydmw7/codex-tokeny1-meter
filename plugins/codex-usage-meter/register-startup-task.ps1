param([string]$Python,[string]$Launcher,[string]$Config,[string]$Backup,[switch]$Remove)
$ErrorActionPreference='Stop'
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
$user=[System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$old=Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if (-not (Test-Path -LiteralPath ($Backup+'.baseline.json'))) {
    if ($old) { Export-ScheduledTask -TaskName $taskName | Set-Content -LiteralPath $Backup -Encoding Unicode }
    @{had_previous=[bool]$old} | ConvertTo-Json -Compress | Set-Content -LiteralPath ($Backup+'.baseline.json') -Encoding UTF8
}
$action=New-ScheduledTaskAction -Execute $Python -Argument ('"'+$Launcher+'"') -WorkingDirectory (Split-Path -Parent $Launcher)
$trigger=New-ScheduledTaskTrigger -AtLogOn -User $user
$principal=New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
@{registered=$true;task_name=$taskName;interactive_user=$user} | ConvertTo-Json -Compress
