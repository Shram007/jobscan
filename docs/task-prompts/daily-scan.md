# Daily job scan (routine template)

The scheduled run that fills the dashboard. Paste everything below the line into a
scheduled task (a Claude Code routine, a Claude desktop scheduled task, or
`claude -p` from Windows Task Scheduler or cron; see `docs/ROUTINES.md`). It runs from the
repo root of the person's **private** copy.

Personalize before scheduling: replace the `{...}` fields, and delete the steps for sources
they do not use. Keep the step order and the abort rules: each one exists because a run
once failed without it.

---

Automated run, the user is not watching. Make reasonable choices and say what they were.
Write only where a step says to. When in doubt, a report of what you found is the right
output. Work through steps 0 to 8 in order; if a step's abort rule trips, stop and report.

Work in `{path to the private repo}`. Read `CLAUDE.md` first. The rules for every
keep-or-drop decision live in the `job-filters` skill, fetching in `ats-fetch`, and the
dashboard merge in `job-dashboard-push`. Use them; do not restate their rules here.

Every raw fetch and intermediate file goes under `jobscan/runs/<today>/`, never loose in
the repo. `today` is `python -c "import sys; sys.path.insert(0,'jobscan'); import candidate; print(candidate.local_today())"`
(their own time zone), never the machine's clock.

## Step 0: selftests

```
cd jobscan
python selftests.py
```

ABORT if anything FAILS. A broken filter is worse than a skipped scan. A count mismatch
alone is a warning; step 7 reconciles it.

Then probe both Exa tools, which fail independently: `web_fetch_exa` on
`https://example.com` and `web_search_exa` with a short query. A dead `web_search_exa` only
skips step 5. A dead `web_fetch_exa` only removes the step 3 fallback. Neither stops the
scan, because the boards are fetched with `curl`. Report both in the tool-health line.

## Step 1: window and dedup

afterDate = `tunables.afterDate_lookback_hours` (default 24) back from now. `../seen-urls.txt`
is the dedup set and a permanent blocklist: append-only, never rewritten, and the scripts
normalize URLs (never compare by hand).

## Step 2: plan from the config

Read `../scan-config.json`. Fetch only boards with `status` `active`; skip `parked`. Note each
board's `fetch_mode`. The config wins over anything written in this prompt: step 7 parks
dead boards and switches big ones to two-pass on its own.

Board payloads never come into your context: fetch with `curl` into files and run the
scripts on the files. Read back only the compact output.

## Step 3: fetch and parse each active board

For each active board, fetch into `runs/<today>/`, then parse:

```
python parse_board.py --ats <ats> --company "<Name>" --in runs/<today>/<slug>_raw.json \
    --out runs/<today>/<slug>_jobs.json --freshness ../board-freshness.log
```

- **Greenhouse** (`content` mode): `curl -s "https://boards-api.greenhouse.io/v1/boards/<slug>/jobs?content=true" -o ...`.
  `?content=true` is mandatory: without it every record has empty text and the
  work-authorization, new-grad and years-of-experience screens silently pass everything.
  `twopass` mode: follow `gh_twopass.py`'s header (`--list`, fetch each job, `--wrap`).
- **Ashby**: `curl -s "https://api.ashbyhq.com/posting-api/job-board/<slug>" -o ...` (slug is case-sensitive).
- **Lever**: `https://api.lever.co/v0/postings/<slug>?mode=json&skip=N&limit=100`, looping
  until a short page. Never fetch only the first page.
- **SmartRecruiters**: `sr_twopass.py` (its header has the commands); the list endpoint has
  no description, so it is always two-pass.
- **Workday**: one command fetches every active Workday board (list plus each new job's detail):
  ```
  python workday_twopass.py --fetch --config ../scan-config.json --out-dir runs/<today> \
      --seen ../seen-urls.txt --max-age-days 7
  ```
  then `parse_board.py --ats workday --company "<Name>"` on each file it wrote. Its
  `fetch_failures` line goes into step 7's summary as `workday:<slug>`.
- **Amazon** (if active): `https://www.amazon.jobs/en/search.json?base_query=<q>&country=USA&sort=recent&result_limit=10&offset=<n>`
  for each query in `boards.amazon.queries`, with a browser User-Agent.
- **Intuit** (if active): `python intuit_twopass.py --fetch --seen ../seen-urls.txt --out runs/<today>/intuit_board.json`.

Mark a referral company's records with `parse_board.py --referral` (the list is
`scan-config.json > referral_companies`).

If `parse_board.py` prints the text-starvation WARNING for a board, that board is a FETCH
FAILURE, not a partial success. If the fetch itself errors, retry once. If `curl` is
refused (a 403, or a block page instead of JSON), try `web_fetch_exa` on the same URL once
and save the returned text as the raw file. If that fails too, or comes back cut off,
record the board as a failure and carry on with the other boards.

## Step 4: screen

Combine the parsed files and screen them once:

```
python filters.py --in runs/<today>/all_jobs.json --after <afterDate> --seen ../seen-urls.txt \
    --out runs/<today>/kept.json --report runs/<today>/filter-report.txt
```

Keep the `REJECT COUNTS BY STAGE` block exactly as printed for the report.

SANITY CHECK: if work-authorization, new-grad and seniority rejects are all zero across
every board, suspect empty description text before believing the numbers.

## Step 5 (optional): discover new boards

Run `web_search_exa` (10 to 15 results) for each query in `tunables.discovery_queries` and
save every result URL, one per line. Exa's published dates are estimates: never use them
as a date filter. If `web_search_exa` was dead in step 0, skip this step and say so. Then:

```
python discover_boards.py --extract --in runs/<today>/disc_urls.txt --config ../scan-config.json --out runs/<today>/disc_candidates.json
```

For each candidate, fetch and parse its board and run `filters.py --after <90 days ago>`
with **no** `--seen`. Only a board with at least one kept posting is confirmed. Then
`python discover_boards.py --promote --in runs/<today>/confirmed.json --config ../scan-config.json --today <today> --apply`.
Promotion never loosens a filter: a board only joins if it already posts a role that
passes the unchanged screen.

## Step 6: report, then write the dashboard data

Report, in this order:

1. Boards scanned, postings found, kept (and how many are referral companies).
2. The summed `REJECT COUNTS BY STAGE`. A number you do not have is "not reported", never a guess.
3. Work-authorization rejects by trigger, and any ambiguous cases kept.
4. Per-board text coverage, and every fetch failure.
5. The strongest matches for {their target tracks, for example data analyst and business analyst}.
6. Tool health: one line for both Exa tools and any board that needed the Exa fallback.

Then merge, following `job-dashboard-push`: always with `--not-a-fit ../not-a-fit.json`,
dry run first, then the write:

```
python push.py --jobs runs/<today>/kept.json --data ../job-dashboard-data.json \
    --seen ../seen-urls.txt --not-a-fit ../not-a-fit.json --dry-run
python push.py --jobs runs/<today>/kept.json --data ../job-dashboard-data.json \
    --seen ../seen-urls.txt --not-a-fit ../not-a-fit.json
```

One line: `Dashboard data: N new jobs added (M referral)` or `0, unchanged`.

ABORT RULE: if the run died partway, write nothing and skip step 7. A partial write puts
the unscanned URLs into `seen-urls.txt` and hides them forever. Tomorrow's run covers the
window.

## Step 7: self-improve (only after a successful step 6)

Write `../run_summary.json` with the real figures:
`{"date", "kept", "referral", "reject_counts": {...}, "fetch_failures": ["ats:slug"], "fetched_ok": ["ats:slug"], "inconclusive": [], "new_denylist_companies": [], "requested_loosenings": []}`.

```
python self_improve.py --config ../scan-config.json --freshness ../board-freshness.log \
    --summary ../run_summary.json --learnings scan-learnings.md --today <today> --runs-dir runs
python self_improve.py --config ../scan-config.json --freshness ../board-freshness.log \
    --summary ../run_summary.json --learnings scan-learnings.md --today <today> --runs-dir runs --apply
```

It only ever tightens on its own (parks a dead board, switches a big one to two-pass, adds
a denylist company). Anything that would loosen a protected invariant is refused and
written to `scan-learnings.md` for the person to decide. Report one line of what changed.

## Step 8: digest (optional, never blocks the run)

```
python digest.py --no-sheet
python apply_queue.py --prepare 3 --no-sheet
```

Report how many apply packs were built and which top roles still need a tailored resume.

{If this runs in the cloud: commit and push `job-dashboard-data.json`, `seen-urls.txt`,
`scan-config.json`, `board-freshness.log`, `run_summary.json` and `jobscan/scan-learnings.md`
to the private repo's main branch, nothing else, so the PC can pull them.}
