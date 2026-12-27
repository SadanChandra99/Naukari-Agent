@echo off
REM Naukri Agent on Windows: double-click this file. First run installs everything (needs Python 3.11-3.13; Node.js 18+ once, to build the UI).
REM No Python/Node?  Use Docker instead:  docker compose up -d   (docs\DOCKER.md)
cd /d "%~dp0"
where py >nul 2>nul && (py -3 scripts\launch.py %* & goto :done)
where python >nul 2>nul && (python scripts\launch.py %* & goto :done)
echo Python was not found. Install Python 3.12 from https://www.python.org/downloads/ (tick "Add python.exe to PATH"),
echo or use Docker:  docker compose up -d
:done
pause
