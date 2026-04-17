#Requires -RunAsAdministrator
<#
  Install cloudflared as a Windows service so dashboard.jo3vo.io stays connected across logouts/reboots.
  The service runs as LOCAL SYSTEM; config/certs are copied to:
    C:\Windows\System32\config\systemprofile\.cloudflared\
  Prerequisite: .\setup_cloudflare_tunnel.ps1 (user profile config + credentials).

  Usage (elevated PowerShell):
    cd E:\Projects\TradingDashboard
    .\install_jo3vo_tunnel_service.ps1
#>
$ErrorActionPreference = "Stop"

$cf = Join-Path $PSScriptRoot "bin\cloudflared.exe"
if (-not (Test-Path $cf)) {
    Write-Host "FAIL: bin\cloudflared.exe not found." -ForegroundColor Red
    exit 1
}

$userCf = Join-Path $env:USERPROFILE ".cloudflared"
$srcConfig = Join-Path $userCf "config-jo3vo-trading-dashboard.yml"
if (-not (Test-Path $srcConfig)) {
    Write-Host "FAIL: Missing $srcConfig - run .\setup_cloudflare_tunnel.ps1 first." -ForegroundColor Red
    exit 1
}

$certSrc = Join-Path $userCf "cert.pem"
if (-not (Test-Path $certSrc)) {
    Write-Host "FAIL: Missing cert.pem - run: $cf tunnel login" -ForegroundColor Red
    exit 1
}

$systemCf = Join-Path $env:SystemRoot "System32\config\systemprofile\.cloudflared"
New-Item -ItemType Directory -Path $systemCf -Force | Out-Null

# Parse tunnel UUID from source config
$raw = Get-Content -Path $srcConfig -Raw
if ($raw -notmatch '(?m)^\s*tunnel:\s*([a-f0-9-]+)') {
    Write-Host "FAIL: Could not read tunnel UUID from $srcConfig" -ForegroundColor Red
    exit 1
}
$tunnelId = $Matches[1].Trim()

$credSrc = Join-Path $userCf "$tunnelId.json"
if (-not (Test-Path $credSrc)) {
    Write-Host "FAIL: Missing credentials file: $credSrc" -ForegroundColor Red
    exit 1
}

$credDst = Join-Path $systemCf "$tunnelId.json"
$certDst = Join-Path $systemCf "cert.pem"
$configDst = Join-Path $systemCf "config.yml"

# Paths cloudflared expects in YAML (forward slashes)
$credFileYaml = "C:/Windows/System32/config/systemprofile/.cloudflared/$tunnelId.json"

Write-Host "Tunnel ID: $tunnelId" -ForegroundColor Cyan
Write-Host "Copying cert and credentials to SYSTEM profile .cloudflared ..." -ForegroundColor Cyan
Copy-Item -Path $credSrc -Destination $credDst -Force
Copy-Item -Path $certSrc -Destination $certDst -Force

# Build service config: same ingress as user file, credentials path for SYSTEM account
Get-Content -Path $srcConfig | ForEach-Object {
    if ($_ -match '^\s*credentials-file:\s*') {
        "credentials-file: $credFileYaml"
    } else {
        $_
    }
} | Set-Content -Path $configDst -Encoding utf8

Write-Host "Wrote: $configDst" -ForegroundColor Green

Write-Host "Validating ingress ..." -ForegroundColor Cyan
& $cf tunnel --config $configDst ingress validate
if ($LASTEXITCODE -ne 0) {
    Write-Host "FAIL: ingress validate exited with $LASTEXITCODE" -ForegroundColor Red
    exit $LASTEXITCODE
}

# Stop interactive/minimized tunnel processes so only the service owns the connector
Get-Process -Name "cloudflared" -ErrorAction SilentlyContinue | ForEach-Object {
    Write-Host "Stopping cloudflared PID $($_.Id) ..." -ForegroundColor Yellow
    Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Seconds 1

Write-Host "Installing Windows service (cloudflared) ..." -ForegroundColor Cyan
$svc = Get-Service -Name "Cloudflared" -ErrorAction SilentlyContinue
if ($svc) {
    if ($svc.Status -eq "Running") {
        Stop-Service -Name "Cloudflared" -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
    }
    & $cf service uninstall 2>&1 | Out-Null
    Start-Sleep -Seconds 1
}

& $cf service install
if ($LASTEXITCODE -ne 0) {
    Write-Host "FAIL: cloudflared service install exited with $LASTEXITCODE" -ForegroundColor Red
    exit $LASTEXITCODE
}

# Ensure the service uses our SYSTEM-profile config (official Windows tunnel docs)
$regPath = "HKLM:\SYSTEM\CurrentControlSet\Services\Cloudflared"
if (-not (Test-Path $regPath)) {
    Write-Host "FAIL: Registry key missing after install: $regPath" -ForegroundColor Red
    exit 1
}

$exeQuoted = '"' + $cf.Replace('"', '""') + '"'
$configArg = $configDst.Replace("\", "/")
$imagePath = "$exeQuoted --config=$configArg tunnel run"
Set-ItemProperty -LiteralPath $regPath -Name "ImagePath" -Value $imagePath -Type String
Write-Host "Set ImagePath on Cloudflared service." -ForegroundColor Green

Write-Host "Starting Cloudflared service ..." -ForegroundColor Cyan
try {
    Start-Service -Name "Cloudflared"
} catch {
    Write-Host "WARN: Start-Service failed: $_" -ForegroundColor Yellow
    sc.exe start Cloudflared | Out-Null
}

Start-Sleep -Seconds 3
$svc2 = Get-Service -Name "Cloudflared" -ErrorAction SilentlyContinue
if ($svc2 -and $svc2.Status -eq "Running") {
    Write-Host "OK: Cloudflared service is Running." -ForegroundColor Green
} else {
    Write-Host "WARN: Service status: $($svc2.Status). Check Event Viewer or run: sc.exe query Cloudflared" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Verify tunnel:" -ForegroundColor Cyan
& $cf tunnel info jo3vo-dashboard 2>&1

Write-Host ""
Write-Host "The dashboard app must still be running on http://127.0.0.1:8050 (e.g. .\run_dashboard.ps1 or your own startup)." -ForegroundColor DarkGray
Write-Host "To remove the service later: .\uninstall_jo3vo_tunnel_service.ps1" -ForegroundColor DarkGray
