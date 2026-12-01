@echo off
REM Two-way sync with GitHub for the cloud daily scan and cloud tailoring.
REM   Pull: scan data, tailored resumes and verdicts the cloud pushed to main.
REM   Push: not-a-fit.json, which the local dashboard writes when you mark Closed / Not a Fit.
REM The logic lives in jobscan\sync.py (also used by `jobs sync` and the dashboard).
REM Safe to run any time; start-dashboard.bat calls it first. Never fails the caller.
setlocal
cd /d "%~dp0"
where git >nul 2>&1 || (echo sync: git not found, skipping. & goto end)
where py >nul 2>&1 && (py -3 jobscan\sync.py & goto end)
where python >nul 2>&1 && (python jobscan\sync.py & goto end)
echo sync: python not found, skipping.

:end
endlocal
exit /b 0
