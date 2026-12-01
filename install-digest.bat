@echo off
REM Run once. Registers a Windows scheduled task that builds the digest every day
REM at 19:30 (after the 7pm scan). Change the time with:  install-digest.bat 08:00
REM Remove it with:  schtasks /Delete /TN "Job Digest" /F
setlocal
set AT=%~1
if "%AT%"=="" set AT=19:30
schtasks /Create /TN "Job Digest" /TR "\"%~dp0run-digest.bat\"" /SC DAILY /ST %AT% /F
if %ERRORLEVEL%==0 (
  echo Scheduled "Job Digest" daily at %AT%.
) else (
  echo FAILED to create the scheduled task.
  exit /b 1
)
endlocal
