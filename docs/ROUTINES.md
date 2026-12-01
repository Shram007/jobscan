# Routines: what runs when

The pipeline is a handful of scheduled jobs. Set them up with the person once their
filters, boards and fact sheet are done (`SETUP-WITH-CLAUDE.md`), and run each one once
with them watching before leaving it on a schedule.

| Job | When | What runs it | Prompt or script |
|---|---|---|---|
| Daily scan | once a day, evening | a scheduled Claude task | `docs/task-prompts/daily-scan.md` |
| Nightly tailor (optional) | 1 to 2 hours after the scan | a scheduled Claude task, or `tailor.py --nightly` | `docs/task-prompts/nightly-tailor.md` |
| Weekly browser check (optional) | Monday and Friday | a scheduled Claude task with a browser | `docs/task-prompts/browser-weekly.md` |
| Digest | after the scan, or each morning | Windows Task Scheduler or cron | `run-digest.bat` / `python jobscan/digest.py` |
| Dashboard | at login | the Startup folder | `install-startup.bat` (starts `start-dashboard.bat`) |

## Scheduled Claude tasks

Each prompt file has a part above its `---` line for you (what to personalize) and a part
below it that is the task's prompt. Fill in the `{...}` fields from the person's setup,
delete steps for sources they do not use, and paste the rest into a scheduled task:

- **Claude desktop app, with the repo folder connected**: the task runs on their computer,
  so it reads and writes the repo directly and the dashboard sees new jobs on its next load.
  The computer has to be on and awake at that time.
- **Claude Code on the web (cloud)**: runs whether their computer is on or not. It works on
  a copy of their private GitHub repo, so the prompt's last step commits the scan's data
  files and pushes them to `main`, and `sync-data.bat` (which `start-dashboard.bat` runs
  first) pulls them down on the PC. `sync.py` pushes `not-a-fit.json` back up, so a job
  they removed on the dashboard is not re-added by the next cloud scan.
- **`claude -p "<prompt>"` from Task Scheduler or cron**: the same as the desktop app, with
  no window. It only has the tools you allow it, so list them (see
  `queue-config.json > tailor` and `tailor.py > DEFAULTS["local_allowed_tools"]` for the
  shape).

Every scheduled task needs the **Exa connector** (connected once in Claude, see the top of
`SETUP-WITH-CLAUDE.md`). The daily scan uses it to discover new boards and to read boards
that refuse a direct request; nightly tailoring uses it for postings that refuse one. When
you create a desktop or cloud task, check that Exa is among its connectors. A `claude -p`
run must allow `mcp__claude_ai_Exa__web_fetch_exa` and `mcp__claude_ai_Exa__web_search_exa`
(`tailor.py` already does).

Name the schedule after the job ("Job scan, daily 7 PM") so they can find it.

A scheduled run cannot ask the person anything. That is why every prompt says what to do
when in doubt (report and stop) and when to write nothing (a run that died partway).

## The Windows helper scripts (repo root)

| Script | What it does |
|---|---|
| `start-dashboard.bat` | Syncs with GitHub, starts `jobscan/serve.py` on port 8787 hidden, opens the page once it answers |
| `stop-dashboard.bat` | Stops the server on port 8787 |
| `install-startup.bat` | Run once: starts the dashboard at every login |
| `sync-data.bat` | Pull what a cloud run pushed, push `not-a-fit.json` (`jobscan/sync.py`) |
| `run-digest.bat` | Writes `digest/<today>.md` and shows a tray notification |
| `install-digest.bat` | Run once: schedules `run-digest.bat` daily (`install-digest.bat 08:00` for another time) |
| `jobs.bat` | `jobs next`, `jobs tailor 3` and the rest from a terminal (`jobscan/jobs.py`) |
| `diagnose-dashboard.bat` | Writes `dashboard-diagnose.txt` when the dashboard will not start |

## Mac or Linux

```
# dashboard (or add it to login items)
cd /path/to/repo && python3 jobscan/serve.py --open
# crontab -e: digest every day at 8 AM, after pulling a cloud scan
0 8 * * * cd /path/to/repo && python3 jobscan/sync.py --pull && python3 jobscan/digest.py --no-sheet
```

## Spending

Cloud runs (a scheduled scan on Claude Code on the web, and cloud tailoring through
`tailor.py`: the dashboard's "Tailor in cloud" button, `jobs tailor`, `tailor.py --nightly`)
use cloud session usage, which can cost money depending on the person's plan. `tailor.py`
keeps an estimated spend and stops at `queue-config.json > tailor` (daily cap, budget,
per-run estimate); `tailor.cloud_enabled: false` turns cloud tailoring off. Check what their
plan includes and agree these numbers with them before turning on anything that runs
without them watching. Local tailoring (the default) and desktop scheduled tasks use their
plan's normal usage.
