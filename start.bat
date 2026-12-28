@echo off
REM Naukri Agent on Windows: DOUBLE-CLICK this file. Nothing needs to be installed first (no Python, no Node, no admin rights).
REM The first run downloads what it needs (~250 MB, a few minutes). Later runs start in seconds.
setlocal
cd /d "%~dp0"
title Naukri Agent
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\bootstrap.ps1" %*
set RC=%ERRORLEVEL%
echo.
if not "%RC%"=="0" echo Naukri Agent stopped with an error (code %RC%). Read the message above.
echo You can close this window.
pause
exit /b %RC%
