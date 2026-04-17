# Register a Scheduled Task so the Trading Dashboard starts at logon and stays up (via run_dashboard_daemon.ps1).
# Does not require Administrator for a per-user logon task.
#
#   .\install_dashboard_autostart.ps1
#   .\uninstall_dashboard_autostart.ps1
$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
$daemon = Join-Path $root "run_dashboard_daemon.ps1"
if (-not (Test-Path $daemon)) {
    Write-Host "FAIL: Missing $daemon" -ForegroundColor Red
    exit 1
}

$taskName = "TradingDashboardJo3vo"
$ps = (Get-Command powershell.exe).Source
$argLine = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$daemon`""

$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
}

$action = New-ScheduledTaskAction -Execute $ps -Argument $argLine
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive

Register-ScheduledTask `
    -TaskName $taskName `
    -Action $action `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Description "Trading Command Center (uvicorn) auto-restart - localhost:8050 for Cloudflare tunnel"

Write-Host ""
Write-Host "OK: Scheduled task '$taskName' runs at logon for $env:USERNAME." -ForegroundColor Green
Write-Host "Test now:  Start-ScheduledTask -TaskName '$taskName'" -ForegroundColor DarkGray
Write-Host "Remove:    .\uninstall_dashboard_autostart.ps1" -ForegroundColor DarkGray
Write-Host ""
Write-Host 'Do not also run run_dashboard.ps1 in another window (port 8050 conflict).' -ForegroundColor Yellow
