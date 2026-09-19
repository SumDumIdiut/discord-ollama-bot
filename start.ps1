$ErrorActionPreference = "Stop"
$dir = $PSScriptRoot
$python = "python"

# ── Kill old instances ──────────────────────────────────────────────────────
Write-Host ""
Write-Host "  Amber Bot Launcher" -ForegroundColor Magenta
Write-Host "  ══════════════════════════════════════" -ForegroundColor DarkGray
Write-Host ""

$lock = Join-Path $dir "bot.lock"
if (Test-Path $lock) {
    $oldPid = Get-Content $lock -ErrorAction SilentlyContinue
    if ($oldPid) {
        Stop-Process -Id $oldPid -Force -ErrorAction SilentlyContinue
        Write-Host "  [~] Stopped previous bot instance (PID $oldPid)" -ForegroundColor DarkYellow
    }
    Remove-Item $lock -ErrorAction SilentlyContinue
}

$portProc = netstat -ano 2>$null | Select-String ":5000 " | ForEach-Object {
    ($_ -split "\s+")[-1]
} | Select-Object -First 1
if ($portProc) {
    Stop-Process -Id $portProc -Force -ErrorAction SilentlyContinue
    Write-Host "  [~] Freed port 5000" -ForegroundColor DarkYellow
}

Get-Process ngrok -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Milliseconds 400

# ── Launch in Windows Terminal tabs ─────────────────────────────────────────
$wt = Get-Command wt.exe -ErrorAction SilentlyContinue

if ($wt) {
    Write-Host "  [1] Opening in Windows Terminal tabs..." -ForegroundColor Cyan

    $serverCmd = "python `"$dir\prompt_server.py`""
    $botCmd    = "python `"$dir\bot.py`""

    $wtProc = Start-Process wt.exe -ArgumentList (
        "new-tab --title `"Control Panel`" -- powershell -NoExit -Command `"$serverCmd`"",
        ";",
        "new-tab --title `"Bot`" -- powershell -NoExit -Command `"$botCmd`""
    ) -PassThru

    Start-Sleep -Milliseconds 1500

    # ── Status display ──────────────────────────────────────────────────────
    Write-Host ""
    Write-Host "  ══════════════════════════════════════" -ForegroundColor DarkGray
    Write-Host ""

    $serverUp = $false
    for ($i = 1; $i -le 10; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $null = Invoke-WebRequest "http://localhost:5000" -TimeoutSec 1 -UseBasicParsing -ErrorAction Stop
            $serverUp = $true
            break
        } catch {}
        Write-Host "  Waiting for server... ($i/10)" -ForegroundColor DarkGray -NoNewline
        Write-Host "`r" -NoNewline
    }
    Write-Host "                                        " -NoNewline
    Write-Host "`r" -NoNewline

    if ($serverUp) {
        Write-Host "  Control panel  ->  http://localhost:5000    [running]" -ForegroundColor Green
    } else {
        Write-Host "  Control panel  ->  http://localhost:5000    [may still be starting]" -ForegroundColor Yellow
    }
    Write-Host ""
    Write-Host "  ══════════════════════════════════════" -ForegroundColor DarkGray
    Read-Host "  Press Enter to close all windows"

    Write-Host ""
    Write-Host "  Stopping Amber..." -ForegroundColor DarkYellow
    Stop-Process -Id $wtProc.Id -Force -ErrorAction SilentlyContinue

} else {
    # ── Fallback: separate windows if Windows Terminal isn't installed ───────
    Write-Host "  [!] Windows Terminal not found, opening separate windows..." -ForegroundColor DarkYellow

    $serverProc = Start-Process powershell -ArgumentList `
        "-NoExit", "-Command",
        "& { `$host.UI.RawUI.WindowTitle = 'Amber - Control Panel'; python '$dir\prompt_server.py' }" `
        -WindowStyle Normal -PassThru

    Start-Sleep -Milliseconds 800

    $botProc = Start-Process powershell -ArgumentList `
        "-NoExit", "-Command",
        "& { `$host.UI.RawUI.WindowTitle = 'Amber - Bot'; python '$dir\bot.py' }" `
        -WindowStyle Normal -PassThru

    Start-Sleep -Milliseconds 1200

    Write-Host ""
    Write-Host "  ══════════════════════════════════════" -ForegroundColor DarkGray
    Write-Host "  Control panel  ->  http://localhost:5000" -ForegroundColor Green
    Write-Host ""
    Read-Host "  Press Enter to close all windows"

    Write-Host ""
    Write-Host "  Stopping Amber..." -ForegroundColor DarkYellow
    Stop-Process -Id $botProc.Id    -Force -ErrorAction SilentlyContinue
    Stop-Process -Id $serverProc.Id -Force -ErrorAction SilentlyContinue
}

# Kill bot python process via lock file
$lock = Join-Path $dir "bot.lock"
if (Test-Path $lock) {
    $oldPid = Get-Content $lock -ErrorAction SilentlyContinue
    if ($oldPid) { Stop-Process -Id $oldPid -Force -ErrorAction SilentlyContinue }
    Remove-Item $lock -ErrorAction SilentlyContinue
}
Write-Host "  Done." -ForegroundColor Green
