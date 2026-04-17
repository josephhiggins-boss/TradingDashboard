# Trading Dashboard — http://127.0.0.1:8050 (see .env for login)
$ErrorActionPreference = "Stop"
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
Set-Location $PSScriptRoot
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "python not found. Install Python 3.10+ from python.org or fix PATH." -ForegroundColor Red
    exit 1
}
Write-Host "Trading Dashboard starting..." -ForegroundColor Cyan
Write-Host "  Open: http://127.0.0.1:8050" -ForegroundColor Green
Write-Host "  Sign in: http://127.0.0.1:8050/login (or Basic auth for API / curl)" -ForegroundColor DarkGray
Write-Host "  Stop: Ctrl+C" -ForegroundColor DarkGray
Write-Host "  Public HTTPS (Cloudflare): .\run_cloudflare_tunnel.ps1 -Quick  (or -Config for jo3vo.io)" -ForegroundColor DarkGray
python server.py
