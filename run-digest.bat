@echo off
REM Builds today's digest (digest\YYYY-MM-DD.md) and shows a tray notification.
REM Needs the dashboard server running so the status sheet can be read; if it is
REM not, the digest falls back to the local event store and says so.
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
where py >nul 2>&1 && (py -3 jobscan\digest.py --notify) || (python jobscan\digest.py --notify)
endlocal
