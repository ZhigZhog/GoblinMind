@echo off
rem Scheduled-task wrapper for nightly-release.py — the raw task exit
rem code (1) says nothing about WHICH step died; capture the whole run.
set LOG=D:\WoW Mods\nightly.log
echo ============================================================ >> "%LOG%"
echo %DATE% %TIME% — nightly-release start >> "%LOG%"
"C:\Program Files\Python313\python.exe" "D:\WoW Mods\scripts\nightly-release.py" >> "%LOG%" 2>&1
echo %DATE% %TIME% — exit %ERRORLEVEL% >> "%LOG%"
exit /b %ERRORLEVEL%
