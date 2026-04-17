# Expose the Trading Dashboard via Cloudflare Tunnel (TLS) without binding a public port.
# Dashboard must still listen on 127.0.0.1 only — tunnel connects inbound HTTPS to localhost.
#
# Install: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/
# This repo can ship a copy at .\bin\cloudflared.exe (downloaded from GitHub releases); the script uses it automatically.
#
# Quick test (random *.trycloudflare.com URL, not jo3vo.io):
#   .\run_cloudflare_tunnel.ps1 -Quick
#
# Custom hostname (e.g. dashboard.jo3vo.io): create a tunnel in Zero Trust, add a public hostname
# pointing to http://127.0.0.1:8050, download credentials, then either:
#   - Put ingress in %USERPROFILE%\.cloudflared\config.yml and run:
#       cloudflared tunnel run <tunnel-name>
#   - Or set CLOUDFLARED_CONFIG to your config file and run:
#       .\run_cloudflare_tunnel.ps1 -Config "C:\path\to\config.yml"
#
# Docs: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/get-started/create-local-tunnel/
#
# For dashboard.jo3vo.io (CLI create + DNS + config): .\setup_cloudflare_tunnel.ps1 then .\run_jo3vo_tunnel.ps1

param(
    [switch]$Quick,
    [string]$Config = ""
)

$ErrorActionPreference = "Stop"
$port = if ($env:DASHBOARD_PORT) { $env:DASHBOARD_PORT.Trim() } else { "8050" }
$local = "http://127.0.0.1:$port"

$cloudflaredExe = $null
$localBin = Join-Path $PSScriptRoot "bin\cloudflared.exe"
if (Test-Path $localBin) {
    $cloudflaredExe = $localBin
} elseif (Get-Command cloudflared -ErrorAction SilentlyContinue) {
    $cloudflaredExe = "cloudflared"
}
if (-not $cloudflaredExe) {
    Write-Host "cloudflared not found. Place cloudflared-windows-amd64.exe as .\bin\cloudflared.exe or add to PATH." -ForegroundColor Red
    Write-Host "Download: https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe" -ForegroundColor Yellow
    exit 1
}

if ($Quick) {
    Write-Host "Quick tunnel -> $local (ephemeral URL printed by cloudflared; not your custom domain)." -ForegroundColor Cyan
    & $cloudflaredExe tunnel --url $local
    exit $LASTEXITCODE
}

$cfg = $Config
if (-not $cfg) { $cfg = $env:CLOUDFLARED_CONFIG }
if ($cfg) {
    if (-not (Test-Path $cfg)) {
        Write-Host "Config not found: $cfg" -ForegroundColor Red
        exit 1
    }
    Write-Host "Running tunnel with config: $cfg" -ForegroundColor Cyan
    & $cloudflaredExe tunnel --config $cfg run
    exit $LASTEXITCODE
}

Write-Host @"
No -Quick switch and no CLOUDFLARED_CONFIG / -Config set.

1) Start the dashboard: .\run_dashboard.ps1
2) Quick test: .\run_cloudflare_tunnel.ps1 -Quick
3) For jo3vo.io: create a Cloudflare Tunnel + public hostname to $local in Zero Trust,
   save config.yml, then:
   `$env:CLOUDFLARED_CONFIG = 'C:\Users\YOU\.cloudflared\config.yml'
   .\run_cloudflare_tunnel.ps1
"@ -ForegroundColor Yellow
exit 1
