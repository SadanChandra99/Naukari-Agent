@echo off
rem Windows: double-click. Starts the separate Chromium window the agent drives (open-source Chromium, never Google Chrome). Leave it open.
rem Logins for the agent are kept in %USERPROFILE%\.naukri-agent-chromium
set "CHROMIUM="
if exist "%LOCALAPPDATA%\Chromium\Application\chrome.exe" set "CHROMIUM=%LOCALAPPDATA%\Chromium\Application\chrome.exe"
if not defined CHROMIUM if exist "C:\Program Files\Chromium\Application\chrome.exe" set "CHROMIUM=C:\Program Files\Chromium\Application\chrome.exe"
if not defined CHROMIUM for /d %%D in ("%LOCALAPPDATA%\ms-playwright\chromium-*") do if exist "%%D\chrome-win\chrome.exe" set "CHROMIUM=%%D\chrome-win\chrome.exe"
if not defined CHROMIUM (
  echo Chromium was not found on this computer.
  echo Install it once from https://download-chromium.appspot.com/ ^(or: winget install Hibbiki.Chromium^), then run this file again.
  pause
  exit /b 1
)
start "" "%CHROMIUM%" --remote-debugging-port=9222 --enable-automation --user-data-dir="%USERPROFILE%\.naukri-agent-chromium" --no-first-run --no-default-browser-check
echo Chromium is starting. Leave it open, then start the agent.
