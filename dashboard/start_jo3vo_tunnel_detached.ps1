# Start cloudflared in a separate minimized window so the tunnel stays up without blocking this shell.
# Use after: .\setup_cloudflare_tunnel.ps1  (one-time) and keep dashboard running: .\run_dashboard.ps1
$ErrorActionPreference = "Stop"

$cf = Join-Path $PSScriptRoot "bin\cloudflared.exe"
if (-not (Test-Path $cf)) {
    if (Get-Command cloudflared -ErrorAction SilentlyContinue) { $cf = "cloudflared" }
    else {
        Write-Host "cloudflared not found." -ForegroundColor Red
        exit 1
    }
}

$svc = Get-Service -Name "Cloudflared" -ErrorAction SilentlyContinue
if ($svc -and $svc.Status -eq "Running") {
    Write-Host "Cloudflared Windows service is already running. No need for this script." -ForegroundColor Green
    Write-Host "To use a manual tunnel instead: Administrator: .\uninstall_jo3vo_tunnel_service.ps1" -ForegroundColor DarkGray
    exit 0
}

$config = Join-Path $env:USERPROFILE ".cloudflared\config-jo3vo-trading-dashboard.yml"
if (-not (Test-Path $config)) {
    Write-Host "Missing $config - run .\setup_cloudflare_tunnel.ps1 first." -ForegroundColor Red
    exit 1
}

$existing = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine -like "*cloudflared*tunnel*" -and $_.CommandLine -like "*config-jo3vo-trading-dashboard*" }
if ($existing) {
    Write-Host "cloudflared already appears to be running for this config (PID(s): $($existing.ProcessId -join ', '))." -ForegroundColor Yellow
    Write-Host "If Error 1033 persists, end those processes and run this script again." -ForegroundColor DarkGray
    exit 0
}

Write-Host "Starting tunnel (minimized window) -> $config" -ForegroundColor Cyan
Write-Host "Dashboard must listen on http://127.0.0.1:8050 — use .\run_dashboard.ps1" -ForegroundColor DarkGray

Start-Process -FilePath $cf -ArgumentList @(
    "tunnel",
    "--config", $config,
    "run"
) -WorkingDirectory $PSScriptRoot -WindowStyle Minimized

Start-Sleep -Seconds 3
& $cf tunnel info jo3vo-dashboard 2>&1
