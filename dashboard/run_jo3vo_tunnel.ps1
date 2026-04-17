# Run the Trading Dashboard Cloudflare tunnel (after setup_cloudflare_tunnel.ps1).
$ErrorActionPreference = "Stop"

$cf = Join-Path $PSScriptRoot "bin\cloudflared.exe"
if (-not (Test-Path $cf)) {
    if (Get-Command cloudflared -ErrorAction SilentlyContinue) { $cf = "cloudflared" }
    else {
        Write-Host "cloudflared not found." -ForegroundColor Red
        exit 1
    }
}

$config = Join-Path $env:USERPROFILE ".cloudflared\config-jo3vo-trading-dashboard.yml"
if (-not (Test-Path $config)) {
    Write-Host "Missing $config - run .\setup_cloudflare_tunnel.ps1 first." -ForegroundColor Red
    exit 1
}

Write-Host "Tunnel -> $config (Ctrl+C to stop). Start dashboard on :8050 first." -ForegroundColor Cyan
& $cf tunnel --config $config run
