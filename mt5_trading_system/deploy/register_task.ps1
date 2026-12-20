<#
  Registers a Windows Task Scheduler entry that starts the bot runner when you log on.
  Run once from PowerShell (no admin needed for your own user):
      powershell -ExecutionPolicy Bypass -File deploy\register_task.ps1
  Remove it again with:
      Unregister-ScheduledTask -TaskName "MT5 Trading Bot" -Confirm:$false
#>
param([string]$TaskName = "MT5 Trading Bot", [string]$Mode = "live")

$Runner = Join-Path $PSScriptRoot "run_bot.ps1"
$Action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File `"$Runner`" -Mode $Mode" `
    -WorkingDirectory (Split-Path -Parent $PSScriptRoot)
$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -StartWhenAvailable -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings `
    -Description "Runs the MT5 dual-agent trading bot (auto-restart)." -Force | Out-Null
Write-Host "Registered task '$TaskName'. It starts at your next logon, or now with:"
Write-Host "    Start-ScheduledTask -TaskName `"$TaskName`""
