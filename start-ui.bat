@echo off
REM the web UI on this computer, for a backend that is already running (default http://127.0.0.1:8742).
REM Needs nothing installed for the UI itself (it fetches its own Python). The container mode needs Docker Desktop (or Podman) running.
setlocal
cd /d "%~dp0"
title Naukri Agent (ui)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap.ps1" -Mode ui %*
set RC=%ERRORLEVEL%
echo.
if not "%RC%"=="0" echo Stopped with an error (code %RC%). Read the message above.
pause
exit /b %RC%
