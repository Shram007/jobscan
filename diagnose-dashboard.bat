@echo off
REM Collects everything needed to diagnose the dashboard server on Windows and
REM writes it to dashboard-diagnose.txt next to this file. Safe to run any time.
setlocal
cd /d "%~dp0"
set OUT=%~dp0dashboard-diagnose.txt

echo Job dashboard diagnostics > "%OUT%"
echo Generated %DATE% %TIME% >> "%OUT%"
echo. >> "%OUT%"

echo == python interpreters on PATH == >> "%OUT%"
where python >> "%OUT%" 2>&1
where pythonw >> "%OUT%" 2>&1
where py >> "%OUT%" 2>&1
echo. >> "%OUT%"

echo == versions == >> "%OUT%"
python -V >> "%OUT%" 2>&1
py -3 -V >> "%OUT%" 2>&1
echo. >> "%OUT%"

echo == required files == >> "%OUT%"
if exist "%~dp0job-dashboard-template.html" (echo OK template) else (echo MISSING template) >> "%OUT%"
if exist "%~dp0job-dashboard-data.json" (echo OK data) else (echo MISSING data) >> "%OUT%"
if exist "%~dp0jobscan\serve.py" (echo OK serve.py) else (echo MISSING serve.py) >> "%OUT%"
echo. >> "%OUT%"

echo == who is listening on 8787 == >> "%OUT%"
netstat -ano | findstr ":8787" >> "%OUT%" 2>&1
echo -- owning process -- >> "%OUT%"
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8787" ^| findstr "LISTENING"') do tasklist /fi "PID eq %%p" >> "%OUT%" 2>&1
echo. >> "%OUT%"

echo == serve.py selftest == >> "%OUT%"
python "%~dp0jobscan\serve.py" --selftest >> "%OUT%" 2>&1
echo exit=%ERRORLEVEL% >> "%OUT%"
echo. >> "%OUT%"

echo == live request test on port 8788 == >> "%OUT%"
start "" /b python "%~dp0jobscan\serve.py" --port 8788
timeout /t 7 >nul
curl.exe -s -m 15 -o "%TEMP%\dash-probe.html" -w "curl http=%%{http_code} bytes=%%{size_download}" http://127.0.0.1:8788/ >> "%OUT%" 2>&1
echo. >> "%OUT%"
curl.exe -s -m 10 http://127.0.0.1:8788/healthz >> "%OUT%" 2>&1
echo. >> "%OUT%"
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8788" ^| findstr "LISTENING"') do taskkill /PID %%p /F >nul 2>&1
echo. >> "%OUT%"

echo == pythonw test on port 8789 (no console, the real startup path) == >> "%OUT%"
start "" pythonw "%~dp0jobscan\serve.py" --port 8789
timeout /t 7 >nul
curl.exe -s -m 15 -o "%TEMP%\dash-probe2.html" -w "curl http=%%{http_code} bytes=%%{size_download}" http://127.0.0.1:8789/ >> "%OUT%" 2>&1
echo. >> "%OUT%"
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8789" ^| findstr "LISTENING"') do taskkill /PID %%p /F >nul 2>&1
echo. >> "%OUT%"

echo == last 40 lines of dashboard-server.log == >> "%OUT%"
powershell -NoProfile -Command "if (Test-Path '%~dp0dashboard-server.log') { Get-Content '%~dp0dashboard-server.log' -Tail 40 } else { 'no log file' }" >> "%OUT%" 2>&1

echo. >> "%OUT%"
echo == done == >> "%OUT%"
echo Diagnostics written to dashboard-diagnose.txt
timeout /t 3 >nul
endlocal
