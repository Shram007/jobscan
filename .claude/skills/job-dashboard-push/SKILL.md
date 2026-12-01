---
name: job-dashboard-push
description: Last step of the job scan. Merge newly kept jobs into job-dashboard-data.json with push.py and stop there. The dashboard is served locally from that file, so there is no build and no publish step.
---

# job-dashboard-push

This step writes newly found jobs into `job-dashboard-data.json`. That is the whole step.
A scan that finds jobs but never reaches the data file produced nothing, so run this on
every scan, even a zero-result one (then only the merge itself is skipped).

## The dashboard is a local page

`jobscan/serve.py` serves the dashboard at `http://127.0.0.1:8787/`, built from the
template plus the data file at request time. Never publish it as an artifact or a hosted
page: the page's status marks are saved through the local server, and a second copy would
hold different marks that can never be merged. If the person asks where it is:
`cd jobscan && python serve.py --open`.

## The three files

```
job-dashboard-template.html   all CSS/JS/markup, no job data, hand-editable
job-dashboard-data.json       the array of job objects, strict JSON
dashboard-state.json          status marks, notes, removed jobs (owned by the page)
```

- **New jobs (this skill):** `push.py`. An open tab picks them up on refresh.
- **A new button or column:** edit the template; the server rebuilds on the next request.
  Run `python serve.py --selftest` after any template edit.
- **State:** never hand-edit `dashboard-state.json` during a scan. Jobs the person removes
  reach the scan through `not-a-fit.json`, which the server writes.

## Run the scripts, never hand-edit the data

```bash
cd jobscan
python push.py --selftest
python push.py --data ../job-dashboard-data.json --inspect          # look, no touch

python push.py --jobs runs/<date>/kept.json --data ../job-dashboard-data.json \
    --seen ../seen-urls.txt --not-a-fit ../not-a-fit.json --dry-run  # always first

python push.py --jobs runs/<date>/kept.json --data ../job-dashboard-data.json \
    --seen ../seen-urls.txt --not-a-fit ../not-a-fit.json            # writes, makes a .bak
```

Always pass `--not-a-fit ../not-a-fit.json` to both: it skips URLs the person removed AND
purges any already in the data file. An empty `[]` is normal. Exit codes: 0 ok, 1
verification failed and nothing was written, 2 bad input.

## Entry shape

```
{ title, company, location, url, match, source, postedDate, referral? }
```

- `match` is graded from the title when absent (`filters_title.match_grade`), tuned to the
  person's tracks during setup.
- `source` must be one of `push.py > VALID_SOURCES` (Greenhouse, Ashby, Lever,
  SmartRecruiters, Workday, Amazon API, Simplify, Exa, WebSearch, Chrome, ...). Add a
  new source there when you add a fetcher. "Chrome" belongs to the weekly browser check.
- `referral: true` puts a job in the dashboard's referral section. Set it for companies in
  `scan-config.json > referral_companies`.

## What the script guarantees

Three dedup layers (seen-urls.txt, URLs already in the data file, malformed records), the
not-a-fit blocklist, a final work-authorization gate, placeholder titles rejected, stale
duplicates dropped, and every URL compared through `normalize_url()`.

## seen-urls.txt

Append-only, one URL per line, and a permanent blocklist. Never rewrite or prune it.
`push.py` appends only after verification passes.

## If a run died partway

Push nothing. Writing partial results into `seen-urls.txt` would hide the unscanned rest
from every future run. Report what completed and let the next run cover the window.

## Reporting

One line: `Dashboard data: N new jobs added (M referral)`, or `0, unchanged`.
