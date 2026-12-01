---
name: job-scan
description: Run the job scan end to end (fetch every active board, screen, merge into the dashboard, self-tune), or run one board, or check one new board. Use when asked to "run my job scan", scan for new jobs, check a board, or when a scheduled scan starts.
---

# job-scan

The full procedure is `docs/task-prompts/daily-scan.md`. Follow it step by step; this skill
only says which part to use.

- **"Run my job scan"** or a scheduled run: the whole of `daily-scan.md`, steps 0 to 8.
- **"Scan <Company>" or "is <board> working?"**: steps 0, 3 and 4 for that one board with a
  wide window (`--after` 60 days back, no `--seen`), then report what it kept. Do not merge
  unless they ask.
- **"Add these companies"** or a list of careers links: `docs/ADD-A-BOARD.md`.
- **"Check the career sites I can't scan"**: `docs/task-prompts/browser-weekly.md`.

Rules that hold in every case:

1. Every keep-or-drop decision follows the `job-filters` skill (`jobscan/filters.py` is the
   single source of truth). Never screen by eye.
2. Fetch with `curl` or the repo's fetchers into `jobscan/runs/<today>/`. Board payloads
   never come into the conversation; read back only the compact script output.
3. The dashboard merge follows `job-dashboard-push`: always `--not-a-fit ../not-a-fit.json`,
   dry run first.
4. `seen-urls.txt` is append-only. A run that died partway writes nothing.
5. `scan-config.json` decides which boards are active. Edit it through
   `board_from_url.py --apply`, `discover_boards.py --promote` or `self_improve.py`, not by
   hand, unless the person asks for a specific change.
