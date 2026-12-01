@echo off
REM Starts the local job dashboard and opens it, but only once it actually
REM answers. Never opens a browser at a server that is not up.
setlocal
cd /d "%~dp0"

REM Pull the cloud scan's results and push local Not a Fit marks first.
call "%~dp0sync-data.bat"
set SCRIPT=%~dp0jobscan\serve.py
set PORT=8787

REM Already running from an earlier launch? Just open it.
curl.exe -s -m 2 -o nul http://127.0.0.1:%PORT%/healthz && goto already

REM Port held by something that is not our server?
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":%PORT%" ^| findstr "LISTENING"') do goto occupied

where pythonw >nul 2>&1 && goto usepythonw
where py >nul 2>&1 && goto usepy
start "" /min python "%SCRIPT%" --port %PORT%
goto wait

:usepythonw
start "" pythonw "%SCRIPT%" --port %PORT%
goto wait

:usepy
start "" /min py -3 "%SCRIPT%" --port %PORT%
goto wait

:wait
echo Starting the dashboard on port %PORT% ...
for /l %%i in (1,1,15) do (
  timeout /t 1 >nul
  curl.exe -s -m 2 -o nul http://127.0.0.1:%PORT%/healthz && goto up
)
goto failed

:already
echo Dashboard is already running.
start "" http://127.0.0.1:%PORT%/
goto end

:up
echo Dashboard is up.
start "" http://127.0.0.1:%PORT%/
goto end

:occupied
echo Port %PORT% is held by another process and it is not answering as the dashboard:
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":%PORT%" ^| findstr "LISTENING"') do tasklist /fi "PID eq %%p"
echo Run stop-dashboard.bat, or change PORT at the top of this file.
pause
exit /b 1

:failed
echo.
echo The dashboard did not answer in 15 seconds. Opening the log.
echo If the log looks fine, run diagnose-dashboard.bat and send dashboard-diagnose.txt
if exist "%~dp0dashboard-server.log" start "" notepad "%~dp0dashboard-server.log"
pause
exit /b 1

:end
endlocal
