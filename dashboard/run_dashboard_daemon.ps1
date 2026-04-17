# Keep Trading Dashboard (uvicorn) running: restart a few seconds after any exit/crash.
# Logs restarts under .\logs\dashboard-daemon.log
$ErrorActionPreference = "Stop"

$root = $PSScriptRoot
Set-Location $root

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    foreach ($ver in @("Python312", "Python311", "Python310")) {
        $p = Join-Path $env:LOCALAPPDATA "Programs\Python\$ver\python.exe"
        if (Test-Path $p) {
            $dir = Split-Path $p -Parent
            $env:PATH = "$dir;$dir\Scripts;$env:PATH"
            break
        }
    }
}
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "python not found. Install Python 3.10+ or fix PATH." -ForegroundColor Red
    exit 1
}

$logDir = Join-Path $root "logs"
if (-not (Test-Path $logDir)) {
    New-Item -ItemType Directory -Path $logDir -Force | Out-Null
}
$logFile = Join-Path $logDir "dashboard-daemon.log"

function Write-Log([string]$msg) {
    $line = "$(Get-Date -Format o)  $msg"
    Add-Content -Path $logFile -Value $line -Encoding utf8
}

Write-Log "daemon start (pid $PID)"
Write-Host "Trading Dashboard daemon - restarts on exit. Log: $logFile" -ForegroundColor Cyan
Write-Host "Stop: close this window or End-Task powershell/python for this job." -ForegroundColor DarkGray

while ($true) {
    Set-Location $root
    Write-Log "starting python server.py"
    try {
        & python server.py
        $code = $LASTEXITCODE
    } catch {
        Write-Log "python threw: $_"
        $code = 1
    }
    Write-Log "python exited with $code - sleeping 5s then restart"
    Start-Sleep -Seconds 5
}
