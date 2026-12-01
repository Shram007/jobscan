@echo off
REM Run once. Puts a shortcut to start-dashboard.bat in the Windows startup
REM folder so the dashboard is live every time you log in, then starts it now.
setlocal
set TARGET=%~dp0start-dashboard.bat
set LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Job Dashboard.lnk
powershell -NoProfile -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%LNK%');" ^
  "$s.TargetPath='%TARGET%';" ^
  "$s.WorkingDirectory='%~dp0';" ^
  "$s.WindowStyle=7;" ^
  "$s.Description='Local job dashboard on http://127.0.0.1:8787';" ^
  "$s.Save()"
if %ERRORLEVEL%==0 (
  echo Installed: "%LNK%"
) else (
  echo FAILED to install the startup shortcut.
  exit /b 1
)
call "%TARGET%"
endlocal
