# Installe Radar sous Windows (Planificateur de tâches). Lancer : powershell -ExecutionPolicy Bypass -File install.ps1
$ErrorActionPreference = "Stop"
$Dir = $PSScriptRoot
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw "Python 3.10+ requis (python.org)" }
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) { throw "Claude Code introuvable : installez-le et connectez-vous" }
python -m venv "$Dir\.venv"
& "$Dir\.venv\Scripts\python.exe" -m pip install -q --upgrade pip
& "$Dir\.venv\Scripts\python.exe" -m pip install -q -r "$Dir\requirements.txt"
if (-not (Test-Path "$Dir\.env")) { Copy-Item "$Dir\.env.example" "$Dir\.env" }
Set-Content "$Dir\radar.cmd" "@echo off`r`nset PYTHONPATH=%~dp0`r`n`"%~dp0.venv\Scripts\python.exe`" -m radarlib.cli %*"
$action = New-ScheduledTaskAction -Execute "$Dir\.venv\Scripts\pythonw.exe" -Argument "-m radarlib.cli run" -WorkingDirectory $Dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit 0 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
Register-ScheduledTask -TaskName "Radar" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName "Radar"
Write-Host "Radar tourne. Commandes : $Dir\radar.cmd statut"
