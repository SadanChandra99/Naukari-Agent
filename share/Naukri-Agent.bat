@echo off
rem Double-click to start the Naukri Agent (installs what is missing the first time).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Naukri-Agent.ps1" %*
echo.
pause
