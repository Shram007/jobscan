@echo off
REM `jobs` from a terminal: the job dashboard's Apply Next, marks, referral asks and
REM tailoring, through the same local server the page uses. See jobscan\jobs.py.
REM Put this folder on PATH (or call it by full path) to run `jobs next` anywhere.
setlocal
set PYTHONIOENCODING=utf-8
where py >nul 2>&1 && (py -3 "%~dp0jobscan\jobs.py" %* & goto end)
python "%~dp0jobscan\jobs.py" %*
:end
endlocal
