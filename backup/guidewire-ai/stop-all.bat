@echo off
setlocal
powershell.exe -NoProfile -File "%~dp0stop-all.ps1"
exit /b %errorlevel%
