@echo off
REM Stops the dashboard server (kills the python process serving port 8787).
setlocal enabledelayedexpansion
set FOUND=0
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:"LISTENING" ^| findstr ":8787"') do (
  taskkill /PID %%p /F >nul 2>&1 && set FOUND=1
)
if "!FOUND!"=="1" (echo Dashboard stopped.) else (echo Dashboard was not running.)
endlocal
