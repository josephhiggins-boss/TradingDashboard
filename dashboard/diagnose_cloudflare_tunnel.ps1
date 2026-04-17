# Diagnose Cloudflare Tunnel for dashboard.jo3vo.io (Error 1033 = no active connector).
# Run from: E:\Projects\TradingDashboard
$ErrorActionPreference = "Continue"

$cf = Join-Path $PSScriptRoot "bin\cloudflared.exe"
if (-not (Test-Path $cf)) {
    if (Get-Command cloudflared -ErrorAction SilentlyContinue) { $cf = "cloudflared" }
    else {
        Write-Host "FAIL: cloudflared not found. Add bin\cloudflared.exe or install cloudflared." -ForegroundColor Red
        exit 1
    }
}

$config = Join-Path $env:USERPROFILE ".cloudflared\config-jo3vo-trading-dashboard.yml"
$cert = Join-Path $env:USERPROFILE ".cloudflared\cert.pem"

Write-Host "=== Cloudflare tunnel diagnostics ===" -ForegroundColor Cyan
Write-Host ""

if (-not (Test-Path $cert)) {
    Write-Host "FAIL: Missing cert.pem - run: $cf tunnel login" -ForegroundColor Red
} else {
    Write-Host "OK:   Origin cert: $cert" -ForegroundColor Green
}

if (-not (Test-Path $config)) {
    Write-Host "FAIL: Missing config - run: .\setup_cloudflare_tunnel.ps1" -ForegroundColor Red
} else {
    Write-Host "OK:   Config file: $config" -ForegroundColor Green
}

$listening = $false
try {
    $c = Get-NetTCPConnection -LocalPort 8050 -State Listen -ErrorAction SilentlyContinue
    if ($c) { $listening = $true }
} catch {}
if ($listening) {
    Write-Host "OK:   Dashboard listening on 127.0.0.1:8050" -ForegroundColor Green
} else {
    Write-Host "WARN: Nothing listening on port 8050 - start: .\run_dashboard.ps1" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Tunnel status (needs login + network):" -ForegroundColor Cyan
& $cf tunnel list 2>&1

$tunnelName = "jo3vo-dashboard"
$info = & $cf tunnel info $tunnelName 2>&1 | Out-String
Write-Host $info
if ($info -match "does not have any active connection") {
    Write-Host ""
    Write-Host "FAIL: No active connector - Cloudflare shows Error 1033 for dashboard.jo3vo.io" -ForegroundColor Red
    Write-Host "       Fix: .\start_jo3vo_tunnel_detached.ps1   (or .\run_jo3vo_tunnel.ps1)" -ForegroundColor Yellow
    exit 2
}

Write-Host "OK:   Tunnel has active connection(s)." -ForegroundColor Green
exit 0
