# KuparsBot autostart: interactive Telegram bot (instant buttons) while PC is on.
# Heavy monitoring runs in GitHub Actions cron; this process only answers commands/buttons.
# Started by "KuparsBot.cmd" in the user Startup folder.
$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot
$py = "C:\Users\name1\AppData\Local\Programs\Python\Python315\python.exe"

if (-not $env:BOT_TOKEN) { $env:BOT_TOKEN = [Environment]::GetEnvironmentVariable("BOT_TOKEN", "User") }
if (-not $env:CHAT_ID)   { $env:CHAT_ID   = [Environment]::GetEnvironmentVariable("CHAT_ID", "User") }

$log = Join-Path $PSScriptRoot "bot.log"
while ($true) {
    if ((Test-Path $log) -and ((Get-Item $log).Length -gt 5MB)) {
        Move-Item -Force $log ($log + ".old")
    }
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    cmd.exe /c "echo [$ts] autostart: launch >> `"$log`""
    cmd.exe /c "`"$py`" kufar_parser.py --bot --no-monitor >> `"$log`" 2>&1"
    $ts2 = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    cmd.exe /c "echo [$ts2] autostart: exited code $LASTEXITCODE restart-in-15s >> `"$log`""
    Start-Sleep -Seconds 15
}
