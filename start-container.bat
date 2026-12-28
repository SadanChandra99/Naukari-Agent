@echo off
REM the BACKEND in a Docker/Podman container and the web UI on this computer, signed in automatically.
REM Needs nothing installed for the UI itself (it fetches its own Python). The container mode needs Docker Desktop (or Podman) running.
setlocal
cd /d "%~dp0"
title Naukri Agent (container)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap.ps1" -Mode container %*
set RC=%ERRORLEVEL%
echo.
if not "%RC%"=="0" echo Stopped with an error (code %RC%). Read the message above.
pause
exit /b %RC%
