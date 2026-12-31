@echo off
rem Double-click to stop the Naukri Agent: stops the runs, closes its Chromium, then stops the container. Your data stays.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Naukri-Agent.ps1" stop
echo.
pause
