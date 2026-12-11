# MAHI AI — Windows setup helper (PowerShell 5.1+).
# Run from anywhere:  powershell -ExecutionPolicy Bypass -File .\scripts\setup_windows.ps1
# It creates .venv, installs MAHI, runs the automated setup, and runs mahi doctor.
# setup --yes installs free dependencies/models and uses winget for FFmpeg/Ollama
# when they are missing. Microphone permission is the only manual Windows step.

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot

Write-Host "MAHI setup in $projectRoot" -ForegroundColor Cyan

if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    Write-Error "Python launcher 'py' not found. Install Python 3.12 from https://www.python.org/downloads/ and enable 'Add python.exe to PATH'."
}

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating .venv with Python 3.12..." -ForegroundColor Yellow
    py -3.12 -m venv .venv
}

$python = Join-Path $projectRoot ".venv\Scripts\python.exe"

& $python -m pip install --upgrade pip
& $python -m pip install -e .
& $python -m pip install pytest

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Warning "Git not found. Install it for automatic updates:"
    Write-Host "  winget install --id Git.Git -e" -ForegroundColor Yellow
}

if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Warning "FFmpeg not found. Install it once, then reopen PowerShell:"
    Write-Host "  winget install --id Gyan.FFmpeg -e" -ForegroundColor Yellow
}

if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Warning "Ollama not found. Install it from https://ollama.com/download/windows"
    Write-Host "Then run: ollama pull qwen2.5:3b" -ForegroundColor Yellow
}

Write-Host "`nRunning automated setup (dependencies and local models)..." -ForegroundColor Cyan
& $python -m app setup --yes
if ($LASTEXITCODE -ne 0) {
    Write-Warning "setup reported an issue. Read the output above, then rerun: python -m app setup --yes"
}

Write-Host "`nRunning mahi doctor..." -ForegroundColor Cyan
& $python -m app doctor

Write-Host "`nRunning the real hardware verification harness..." -ForegroundColor Cyan
Write-Host "Run: powershell -ExecutionPolicy Bypass -File .\scripts\verify_windows.ps1" -ForegroundColor Yellow

Write-Host "`nNext steps:" -ForegroundColor Cyan
Write-Host "  .\.venv\Scripts\Activate.ps1"
Write-Host "  mahi ask `"Explain what you can do`""
Write-Host "  mahi task `"Create a reel from input\clip.mp4`" --sources notes.txt"
