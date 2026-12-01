# Weekly browser check (routine template)

For companies the person cares about whose careers sites the daily scan cannot fetch:
pages that need JavaScript, sit behind an anti-bot check, or run a job system nobody has
written a fetcher for yet (Taleo, SuccessFactors, BrassRing, many custom sites). Claude
opens each one in a real browser once or twice a week, searches it, and sends what it finds
through the same filters and the same dashboard merge as the daily scan.

It needs a scheduled Claude that has a browser tool (for example Claude desktop with its
built-in browser, or Claude in Chrome). Without one, cover these companies with their own
job alert emails instead.

## Personalize: one recipe per site

Write a short recipe for each company from `docs/ADD-A-BOARD.md`'s NOT YET list, by
opening the site once with the person:

```
### <Company>
Search URL: https://...?keyword=<query>&location=United%20States   (check the params survive a redirect)
Queries: data analyst, business analyst
Job links: a[href*="/job/"]   (the selector for one posting's link)
Canonical URL: how to build a clean link to one posting
Dates: shown or not (if not, mark them UNVERIFIED)
Pagination: how to reach page 2 (an explicit page URL is safest)
Referral: yes / no
```

Career sites change often. A recipe is a starting point that each run checks, not a fact.

Paste everything below the line into the scheduled task, with the recipes under step 3.

---

Automated run, the user is not watching. Make reasonable choices and say what they were.
Write only where a step says to.

Work in `{path to the private repo}`. Read `CLAUDE.md` first. Every keep-or-drop decision
follows the `job-filters` skill; the dashboard merge follows `job-dashboard-push`.

## Step 1: browser

Open the browser tool. If it cannot open at all, report one line that the weekly check was
skipped and stop. Do not fall back to fetching these sites another way: the daily scan
already covers what a plain fetch can see. A single site that blocks the browser or asks
to prove you are human is reported as blocked, and the run moves on to the next site. Never
sign in anywhere and never work around a block.

## Step 2: dedup

Read `seen-urls.txt`. A posting already listed there is skipped. Never edit the file by
hand: `push.py` appends to it in step 5.

## Step 3: each site

{Paste the recipes here.}

For each site: open the search, run each query, and pull a compact list of
`{title, company, location, url, postedDate}` from the page (prefer reading the links from
the page over copying the whole page text). Rules that save runs:

- **Check the results match the query.** If a redirect dropped the search parameters you
  get a huge unfiltered list that looks like success. Fix the URL, and report it under
  URL drift so the recipe gets corrected.
- **Paginate by opening each page's own URL.** Clicking Next in a loop often reloads the
  page and silently returns page 1 again.
- **Open a posting before keeping a borderline title** to read its years of experience and
  work-authorization lines.
- At most {5} new postings per company per run, newest and best title match first.

## Step 4: screen

Write the candidates to `jobscan/runs/<today>/browser_jobs.json` in the normalized record
shape (`title, company, location, url, postedDate, source: "Chrome", referral, text` with
the posting text when you opened it), then:

```
cd jobscan
python filters.py --in runs/<today>/browser_jobs.json --after <today minus 30 days> \
    --seen ../seen-urls.txt --out runs/<today>/browser_kept.json
```

A posting with no real date gets today's date and the report marks it UNVERIFIED.

## Step 5: merge

```
python push.py --jobs runs/<today>/browser_kept.json --data ../job-dashboard-data.json \
    --seen ../seen-urls.txt --not-a-fit ../not-a-fit.json --dry-run
python push.py --jobs runs/<today>/browser_kept.json --data ../job-dashboard-data.json \
    --seen ../seen-urls.txt --not-a-fit ../not-a-fit.json
```

If the run died partway, write nothing.

## Step 6: report

Sites read (with counts), sites that failed or blocked the browser, URL drift (with the
working replacement), postings kept (one line each), rejects by reason, and the final line
`Dashboard data: N new jobs added` or `0, unchanged`.
