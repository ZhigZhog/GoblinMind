@echo off
rem Scheduled-task wrapper — nightly-release.py tees its output to
rem both this console and D:\WoW Mods\nightly.log itself, so the
rem window shows the live run instead of sitting blank.
"C:\Program Files\Python313\python.exe" "D:\WoW Mods\scripts\nightly-release.py"
exit /b %ERRORLEVEL%
