---
name: ats-fetch
description: Fetch and parse job boards (Greenhouse, Ashby, Lever, SmartRecruiters, Workday, Amazon, Intuit, Simplify) into normalized records, with the pagination, two-pass and empty-text handling each one needs. Use in the daily scan, when checking a new board, or when writing a fetcher for a new job system.
---

# ats-fetch

How to get postings off each job system and into the normalized record shape, including
the failure modes that make a broken fetch look like a success.

## Split of responsibilities

Fetch into `jobscan/runs/<YYYY-MM-DD>/` (with `curl -s "<url>" -o <file>`, or the
two-pass helpers below), then parse the saved file. Never print a board payload into the
conversation: some boards are megabytes. Read back only the scripts' summary lines.

```bash
cd jobscan
python parse_board.py --selftest
python parse_board.py --ats greenhouse --company "Acme" \
    --in runs/<date>/acme.json --out runs/<date>/acme_jobs.json \
    --freshness ../board-freshness.log
```

`--ats` accepts: greenhouse, ashby, lever, smartrecruiters, simplify, amazon, intuit, workday.
Add `--referral` for referral-company boards. Output feeds the `job-filters` skill.
Adding a job system that is not listed: `docs/ADD-A-BOARD.md`.

## The empty-text trap, read this before touching a parser

`filters.py` reads `job["text"]` for work authorization, the new-grad degree gate and the
years check. When `text` is empty those stages do not fail, they silently pass everything.
`parse_board.py` prints a `text coverage` line per board and a WARNING when a board is
more than 90 percent empty. Treat that WARNING as a FETCH FAILURE, not a partial success.

## Big boards: two-pass, never one capped fetch

A capped or truncated fetch that lands mid-array still looks successful while silently
dropping everything past the cut. When a system has a small list endpoint and a per-job
detail endpoint, use a TWO-PASS: list, skip seen and rejected titles, then fetch each
detail. Helpers: `gh_twopass.py` (Greenhouse), `sr_twopass.py` (SmartRecruiters),
`intuit_twopass.py` (Intuit), `workday_twopass.py` (any Workday site). A system with no
list-only or paginated endpoint (Ashby inlines every description) cannot be split: park an
oversized board in `scan-config.json` and leave it to the weekly browser check.

## Per-system notes

**Greenhouse** `https://boards-api.greenhouse.io/v1/boards/<slug>/jobs?content=true`
- `?content=true` is MANDATORY: without it there is no description field at all.
- Content arrives double-escaped; `_strip_html` unescapes to a fixed point before
  stripping tags. Do not reorder those steps.
- Dates come from `first_published`, NEVER `updated_at` (a bulk-refresh stamp whole boards
  share, which silently discards new postings).
- Boards with `fetch_mode: twopass` use `gh_twopass.py --list`, a fetch of each job, then
  `--wrap` (see `docs/task-prompts/daily-scan.md`).

**Ashby** `https://api.ashbyhq.com/posting-api/job-board/<slug>`
- Slugs are case-sensitive. Descriptions are inlined, so payloads are large.

**Lever** `https://api.lever.co/v0/postings/<slug>?mode=json`
- PAGINATE with `&skip=N&limit=100` until a short page. Lever sorts alphabetically by
  title, so a truncated fetch drops whole title ranges while looking fine.
- Slugs are case-sensitive. `createdAt` is a millisecond epoch.

**SmartRecruiters** `https://api.smartrecruiters.com/v1/companies/<Co>/postings?q=<query>&country=us&limit=100`
- The list has no job ad body: always two-pass with `sr_twopass.py` (`--list`, fetch each
  `/postings/<id>`, `--wrap`). `experienceLevel.id` is a free extra signal; reject director
  and executive.

**Workday** (`<company>.wd<N>.myworkdayjobs.com/<site>`), boards in `scan-config.json > boards.workday`
- `python workday_twopass.py --fetch --config ../scan-config.json --seen ../seen-urls.txt --out-dir runs/<date>/`
  fetches every active Workday board, then `parse_board.py --ats workday --company "<Name>"`
  per output file. It prints `fetched_ok` and `fetch_failures` lists for `run_summary.json`.
- Pass 1 lists through the site's public JSON API (20 per page), pass 2 reads each new
  posting in full. `--max-age-days` (default 7) skips older rows before pass 2.
- Written from Workday's public page structure and canned responses; its first real run is
  the live test. A `FETCH FAILURE` line is a failure, not zero postings.

**Amazon** `https://www.amazon.jobs/en/search.json?base_query=<q>&country=USA&sort=recent&result_limit=10&offset=<n>`
- Send a browser User-Agent. `country=USA` works, `country_region` leaks other countries.
- Reject government-cleared roles (Top Secret, TS/SCI, GovCloud) through the work-auth screen.

**Intuit** `jobs.intuit.com` (a server-rendered careers site with no ATS API)
- `python intuit_twopass.py --fetch --seen ../seen-urls.txt --out runs/<date>/intuit_board.json`,
  then `parse_board.py --ats intuit`. Queries live in `boards.intuit.queries`.

**Simplify** `https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json`
- `date_posted` is epoch seconds. `parse_simplify` keeps active, visible listings in its
  category list; check that list covers the person's tracks before relying on it.
- Carries an explicit `sponsorship` field.

## Truncation

Parsers try JSON first, then rebuild per-job regions around an anchor key, and recover
partial description text rather than emitting empty text. A WARNING that the parsed count
is below the board's stated total is a fetch failure: re-fetch with pagination or two-pass.

## Board freshness

`--freshness ../board-freshness.log` appends `YYYY-MM-DD | ats:board | total | newest_posting`.
`self_improve.py` parks a board whose newest posting stays stale for several runs. A board
that suddenly returns an empty array often moved to another job system: check the
company's careers page and re-run `board_from_url.py` on a fresh posting link.
