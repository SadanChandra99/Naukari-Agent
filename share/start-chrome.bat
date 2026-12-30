@echo off
rem Windows: double-click. Starts the separate Chrome window the agent drives. Leave it open.
rem Your normal Chrome is untouched; logins for the agent are kept in %USERPROFILE%\.naukri-agent-chrome
set "CHROME=C:\Program Files\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" set "CHROME=C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
start "" "%CHROME%" --remote-debugging-port=9222 --enable-automation --user-data-dir="%USERPROFILE%\.naukri-agent-chrome"
