# ForexTrader bot — connects to MT5 and runs strategies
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
if (-not (Test-Path ".\src\forextrader\runner.py")) {
    Write-Host "Run this script from the ForexTrader project folder." -ForegroundColor Red
    exit 1
}
$env:PYTHONPATH = Join-Path $PWD "src"
Write-Host "ForexTrader starting (Ctrl+C to stop)..." -ForegroundColor Green
# Entry point is forextrader.__main__ (subcommands: run | backtest | walkforward)
python -m forextrader run
