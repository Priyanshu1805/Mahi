# MAHI 3.0 real Windows verification harness.
# Run from the project folder:
#   powershell -ExecutionPolicy Bypass -File .\scripts\verify_windows.ps1
#
# This script checks the parts that cannot be proven on Linux: the real
# microphone, Vosk/Whisper models, Piper English+Hindi voices, the complete
# voice turn, browser automation, Windows automation, memory, and images.
# It never invents a pass. Every step prints PASS, WARN, or FAIL.

param(
    [switch]$SkipSetup,
    [switch]$SkipVoiceTest,
    [switch]$SkipBrowser
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Missing .venv. Run scripts\setup_windows.ps1 first."
}

$results = New-Object System.Collections.Generic.List[object]
function Record([string]$name, [string]$status, [string]$detail) {
    $results.Add([pscustomobject]@{ Name = $name; Status = $status; Detail = $detail })
    $color = if ($status -eq "PASS") { "Green" } elseif ($status -eq "WARN") { "Yellow" } else { "Red" }
    Write-Host ("[{0}] {1}: {2}" -f $status, $name, $detail) -ForegroundColor $color
}

function Invoke-Mahi([string[]]$arguments) {
    & $python -m app @arguments
    return $LASTEXITCODE
}

if (-not $SkipSetup) {
    Write-Host "`n=== Automated setup ===" -ForegroundColor Cyan
    $code = Invoke-Mahi @("setup", "--yes")
    if ($code -eq 0) { Record "setup" "PASS" "dependencies and voice models configured" }
    else { Record "setup" "FAIL" "mahi setup returned $code; read the output above" }
}

Write-Host "`n=== Git update workflow ===" -ForegroundColor Cyan
if (Get-Command git -ErrorAction SilentlyContinue) {
    $gitVersion = (git --version)
    Record "git" "PASS" $gitVersion
} else {
    Record "git" "FAIL" "install Git for Windows for mahi check-update / mahi update"
}

Write-Host "`n=== Microphone permission ===" -ForegroundColor Cyan
Start-Process "ms-settings:privacy-microphone"
Write-Host "Turn on microphone access for desktop apps, then press Enter." -ForegroundColor Yellow
Read-Host | Out-Null

Write-Host "`n=== Voice status ===" -ForegroundColor Cyan
$voiceText = & $python -m app voice status --json
if ($LASTEXITCODE -eq 0) {
    try {
        $voice = $voiceText | ConvertFrom-Json
        $detail = "stt=$($voice.stt.available) listener=$($voice.listener.available) tts=$($voice.tts.available)"
        Record "voice status" "PASS" $detail
    } catch {
        Record "voice status" "WARN" "voice status returned non-JSON output"
    }
} else { Record "voice status" "FAIL" "mahi voice status returned $LASTEXITCODE" }

$modelChecks = @(
    @{ Name = "Vosk English"; Path = "models\vosk-en\conf" },
    @{ Name = "Vosk Hindi"; Path = "models\vosk-hi\conf" },
    @{ Name = "Whisper model"; Path = "models\ggml-base.bin" },
    @{ Name = "whisper.cpp binary"; Path = "tools\whisper.cpp" },
    @{ Name = "Piper English"; Path = "models\piper\en_US-lessac-medium.onnx" },
    @{ Name = "Piper Hindi"; Path = "models\piper\hi_IN-pratham-medium.onnx" }
)
foreach ($check in $modelChecks) {
    if (Test-Path (Join-Path $projectRoot $check.Path)) {
        Record $check.Name "PASS" $check.Path
    } else {
        Record $check.Name "FAIL" "missing $($check.Path); run mahi voice setup --yes"
    }
}

if (-not $SkipVoiceTest) {
    Write-Host "`n=== End-to-end voice turn ===" -ForegroundColor Cyan
    Write-Host "Say: Hey MAHI, what can you do?" -ForegroundColor Yellow
    Start-Sleep -Seconds 2
    $code = Invoke-Mahi @("voice", "test", "--seconds", "6", "--keep-audio")
    if ($code -eq 0) { Record "voice loop" "PASS" "microphone -> STT -> wake word -> Ollama -> Piper" }
    else { Record "voice loop" "FAIL" "voice test returned $code; check microphone, Ollama, and Piper" }
}

Write-Host "`n=== Doctor ===" -ForegroundColor Cyan
$code = Invoke-Mahi @("doctor")
if ($code -eq 0) { Record "doctor" "PASS" "no failing checks" }
else { Record "doctor" "FAIL" "doctor returned $code" }

Write-Host "`n=== Browser automation ===" -ForegroundColor Cyan
$code = Invoke-Mahi @("browser", "status", "--json")
if ($code -eq 0) {
    Record "browser status" "PASS" "Playwright status printed"
    if (-not $SkipBrowser) {
        $shot = Join-Path $projectRoot "output\browser-verify.png"
        $code = Invoke-Mahi @("browser", "screenshot", "https://example.com", "--out", $shot)
        if ($code -eq 0 -and (Test-Path $shot)) { Record "browser screenshot" "PASS" $shot }
        else { Record "browser screenshot" "FAIL" "install Chromium with: python -m playwright install chromium" }
    }
} else { Record "browser status" "FAIL" "mahi browser status returned $code" }

Write-Host "`n=== Windows automation ===" -ForegroundColor Cyan
$code = Invoke-Mahi @("system", "status", "--json")
if ($code -eq 0) { Record "windows automation status" "PASS" "allow-lists loaded" }
else { Record "windows automation status" "FAIL" "mahi system status returned $code" }
$code = Invoke-Mahi @("system", "run", "cmd", "/c", "echo", "MAHI_WINDOWS_AUTOMATION_OK", "--yes")
if ($code -eq 0) { Record "windows automation command" "PASS" "allow-listed cmd command completed" }
else { Record "windows automation command" "FAIL" "mahi system run returned $code" }

Write-Host "`n=== Long-term memory ===" -ForegroundColor Cyan
$code = Invoke-Mahi @("memory", "remember", "Windows verification memory check", "--json")
if ($code -eq 0) { Record "long-term memory write" "PASS" "remember completed" }
else { Record "long-term memory write" "FAIL" "memory write returned $code" }
$code = Invoke-Mahi @("memory", "recall", "Windows verification", "--json")
if ($code -eq 0) { Record "long-term memory recall" "PASS" "recall completed" }
else { Record "long-term memory recall" "FAIL" "memory recall returned $code" }

Write-Host "`n=== Image backend ===" -ForegroundColor Cyan
$code = Invoke-Mahi @("images", "status", "--json")
if ($code -eq 0) {
    Record "image status" "PASS" "backend status printed"
    $code = Invoke-Mahi @("images", "verify")
    if ($code -eq 0) { Record "Flux/SDXL verification" "PASS" "image generated" }
    else { Record "Flux/SDXL verification" "WARN" "enable ComfyUI or diffusers before claiming image generation works" }
} else { Record "image status" "FAIL" "mahi images status returned $code" }

Write-Host "`n=== Summary ===" -ForegroundColor Cyan
$results | Format-Table -AutoSize
$failed = @($results | Where-Object { $_.Status -eq "FAIL" }).Count
if ($failed -gt 0) {
    Write-Host "$failed check(s) failed. Fix them before calling MAHI complete." -ForegroundColor Red
    exit 1
}
Write-Host "All required Windows checks passed." -ForegroundColor Green
