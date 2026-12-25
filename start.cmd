@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -NonInteractive -File "%~dp0desktop\start.ps1"
if errorlevel 1 pause
