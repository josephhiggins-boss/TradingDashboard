#Requires -RunAsAdministrator
<#
  Stop and remove the Cloudflared Windows service installed by install_jo3vo_tunnel_service.ps1
#>
$ErrorActionPreference = "Stop"

$cf = Join-Path $PSScriptRoot "bin\cloudflared.exe"
if (-not (Test-Path $cf)) {
    if (Get-Command cloudflared -ErrorAction SilentlyContinue) { $cf = "cloudflared" }
    else {
        Write-Host "cloudflared not found - uninstall via sc.exe if needed." -ForegroundColor Yellow
    }
}

$svc = Get-Service -Name "Cloudflared" -ErrorAction SilentlyContinue
if ($svc) {
    if ($svc.Status -eq "Running") {
        Stop-Service -Name "Cloudflared" -Force
    }
}

if (Test-Path $cf) {
    & $cf service uninstall
} else {
    sc.exe delete Cloudflared 2>&1 | Out-Null
}

Write-Host "OK: Cloudflared service removed (if it was present)." -ForegroundColor Green
Write-Host "SYSTEM profile files were left at:" -ForegroundColor DarkGray
Write-Host "  $($env:SystemRoot)\System32\config\systemprofile\.cloudflared\" -ForegroundColor DarkGray
Write-Host "Delete that folder manually if you no longer need them." -ForegroundColor DarkGray
