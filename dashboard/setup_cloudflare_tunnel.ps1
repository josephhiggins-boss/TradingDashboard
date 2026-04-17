# One-time + idempotent CLI setup for dashboard.jo3vo.io -> http://127.0.0.1:8050
# Prerequisite: jo3vo.io must be in the Cloudflare account you log into.
# If the zone is already proxied / WAF-protected, that is fine — see CLOUDFLARE.md.
#
# Step A (once, interactive — browser):  cloudflared tunnel login
# Step B (this script):                  .\setup_cloudflare_tunnel.ps1
# Step C (whenever PC is on):            .\run_jo3vo_tunnel.ps1   (+ run_dashboard.ps1)

param(
    [string]$TunnelName = "jo3vo-dashboard",
    [string]$Hostname = "dashboard.jo3vo.io",
    [string]$LocalService = "http://127.0.0.1:8050"
)

$ErrorActionPreference = "Stop"

$cf = Join-Path $PSScriptRoot "bin\cloudflared.exe"
if (-not (Test-Path $cf)) {
    $cf = "cloudflared"
    if (-not (Get-Command cloudflared -ErrorAction SilentlyContinue)) {
        Write-Host "cloudflared not found. Use bin\cloudflared.exe or install cloudflared." -ForegroundColor Red
        exit 1
    }
}

$cdDir = Join-Path $env:USERPROFILE ".cloudflared"
$cert = Join-Path $cdDir "cert.pem"
$configOut = Join-Path $cdDir "config-jo3vo-trading-dashboard.yml"

if (-not (Test-Path $cert)) {
    Write-Host @"

No origin certificate yet. Run this ONCE in PowerShell (a browser will open):

  & `"$cf`" tunnel login

1. Log into Cloudflare.
2. When asked, pick the zone that contains jo3vo.io (so DNS can be created).

Then run this script again:

  .\setup_cloudflare_tunnel.ps1

"@ -ForegroundColor Yellow
    exit 1
}

if (-not (Test-Path $cdDir)) {
    New-Item -ItemType Directory -Path $cdDir -Force | Out-Null
}

function Get-TunnelByName {
    param([string]$Name)
    $jsonText = (-join (& $cf tunnel list -o json -n $Name 2>$null)).Trim()
    if (-not $jsonText) { return $null }
    try {
        $data = $jsonText | ConvertFrom-Json
    } catch {
        return $null
    }
    if ($data -is [System.Array]) {
        return $data | Where-Object { $_.name -eq $Name } | Select-Object -First 1
    }
    if ($data.name -eq $Name) { return $data }
    return $null
}

$existing = Get-TunnelByName -Name $TunnelName

if (-not $existing) {
    Write-Host "Creating tunnel '$TunnelName'..." -ForegroundColor Cyan
    $createOut = & $cf tunnel create $TunnelName 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Host $createOut
        if ($createOut -notmatch "already|exist|duplicate") {
            exit $LASTEXITCODE
        }
    }
    $existing = Get-TunnelByName -Name $TunnelName
}

if (-not $existing -or -not $existing.id) {
    Write-Host "Could not resolve tunnel id for '$TunnelName'. Run: & `"$cf`" tunnel list" -ForegroundColor Red
    exit 1
}

$tunnelId = $existing.id
$credFile = Join-Path $cdDir "$tunnelId.json"
if (-not (Test-Path $credFile)) {
    Write-Host "Missing credentials file: $credFile" -ForegroundColor Red
    exit 1
}

Write-Host "Routing DNS: $Hostname -> tunnel $TunnelName ($tunnelId)..." -ForegroundColor Cyan
$routeOut = (& $cf tunnel route dns $TunnelName $Hostname 2>&1 | Out-String).Trim()
$routeOk = $routeOut -match "Added CNAME|already|duplicate|exist|INF.*route"
if ($LASTEXITCODE -ne 0 -and -not $routeOk) {
    Write-Host $routeOut
    Write-Host "route dns may have failed (exit $LASTEXITCODE). If DNS already exists, continuing." -ForegroundColor Yellow
} else {
    Write-Host $routeOut
}

$credForward = ($credFile -replace "\\", "/")
$configYaml = @"
tunnel: $tunnelId
credentials-file: $credForward

ingress:
  - hostname: $Hostname
    service: $LocalService
  - service: http_status:404
"@

Set-Content -Path $configOut -Value $configYaml -Encoding utf8
Write-Host ""
Write-Host "Wrote: $configOut" -ForegroundColor Green
Write-Host ""
Write-Host "Next:" -ForegroundColor Cyan
Write-Host "  1. Start dashboard:  .\run_dashboard.ps1"
Write-Host "  2. Start tunnel:     .\run_jo3vo_tunnel.ps1"
Write-Host ""
Write-Host "Optional: in TradingDashboard\.env set DASHBOARD_SESSION_HTTPS_ONLY=true" -ForegroundColor DarkGray
