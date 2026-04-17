# Remove the Trading Dashboard scheduled task created by install_dashboard_autostart.ps1
$ErrorActionPreference = "Stop"
$taskName = "TradingDashboardJo3vo"
$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if (-not $existing) {
    Write-Host "No task named '$taskName'." -ForegroundColor Yellow
    exit 0
}
Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
Write-Host "OK: Removed scheduled task '$taskName'." -ForegroundColor Green
