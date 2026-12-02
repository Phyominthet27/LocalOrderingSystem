# Start the Local Order Verification app on http://localhost:8000 (this PC only).
# First run creates a virtual environment and installs dependencies (needs internet once).
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$Port = 8000
$Url = "http://localhost:$Port"

# Already running? Just open the browser.
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "Already running - opening $Url"
    Start-Process $Url
    exit 0
}

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "First-time setup: creating Python environment..." -ForegroundColor Cyan
    $candidates = @(
        "$env:LOCALAPPDATA\Programs\Python\Python313\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python310\python.exe"
    )
    $python = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $python) {
        Write-Host "Python 3.10+ not found. Install it with:  winget install -e --id Python.Python.3.12" -ForegroundColor Red
        Read-Host "Press Enter to close"
        exit 1
    }
    & $python -m venv .venv
    .\.venv\Scripts\python.exe -m pip install --upgrade pip --quiet
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt --quiet
}

if (-not (Test-Path ".env")) { Copy-Item .env.example .env }

# Open the browser once the server is up.
Start-Job -ArgumentList $Url -ScriptBlock {
    param($u)
    for ($i = 0; $i -lt 60; $i++) {
        try { Invoke-WebRequest "$u/api/status" -UseBasicParsing -TimeoutSec 1 | Out-Null; Start-Process $u; return } catch { Start-Sleep -Milliseconds 500 }
    }
} | Out-Null

Write-Host ""
Write-Host "Local Order Verification is running at $Url" -ForegroundColor Green
Write-Host "Keep this window open while using the app. Close it (or press Ctrl+C) to stop." -ForegroundColor Green
Write-Host ""
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port $Port
