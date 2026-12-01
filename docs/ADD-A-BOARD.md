# Add the job boards that matter to you

Written for Claude, with one short part for the job seeker. The scan only sees companies
listed in `scan-config.json > boards`, so the list should come from the person, not from
the original owner's engineering companies.

## 1. The job seeker's part (about 20 minutes)

Ask them to do this and paste the result to you:

1. Write down 15 to 30 companies they would be glad to work at: dream companies, local
   employers, companies where they know someone, and a few in industries they like (banks,
   insurers, hospitals, consulting, retail, tech).
2. For each one, open its careers page, search "analyst", click **one** posting, and copy
   that posting's link. The posting link matters more than the careers home page, because
   the job system the company uses shows in it (for example `myworkdayjobs.com`,
   `greenhouse.io`, `taleo.net`).
3. Paste one line per company, name first:
   ```
   Centene, https://centene.wd5.myworkdayjobs.com/en-US/Centene_External/job/Remote-USA/Business-Analyst-I_1655832
   Datadog, https://job-boards.greenhouse.io/datadog/jobs/1234567
   Big Regional Bank, https://bigbank.taleo.net/careersection/2/jobdetail.ftl?job=123
   ```

If they do not know where to start, offer to suggest companies from their resume and
location, but let them pick.

## 2. Sort the list

Save their lines to `my-companies.txt` in the repo root and run:

```
cd jobscan
python board_from_url.py --in ../my-companies.txt
```

Each line comes back as one of:

- **SCANNED** (`greenhouse`, `ashby`, `lever`, `smartrecruiters`, `workday`): the repo
  already fetches these. Run the same command with `--apply` to add them to
  `scan-config.json` as active boards (it writes a `.bak` first and skips ones already there).
- **NOT YET** with a named system (`taleo`, `icims`, `oracle`, `successfactors`, ...): go to
  step 4.
- **NOT YET unknown**: usually a company's own careers page that hides the job system. Ask
  for one posting link from it instead.
- **NOT YET aggregator** (LinkedIn, Indeed, ...): not an employer board. Leave it to their
  job alerts.

Show the person the sorted list, say how many are covered now, and which need a fetcher.

## 3. Check each new board once

Run every new board with a wide window before trusting it in the daily scan:

```
python workday_twopass.py --fetch --url <board url> --name "<Company>" \
    --query "data analyst" --limit 5 --max-age-days 60 --out runs/check/<company>.json
python parse_board.py --ats workday --company "<Company>" --in runs/check/<company>.json --out runs/check/<company>_jobs.json
python filters.py --in runs/check/<company>_jobs.json --after 2026-01-01
```

(For Greenhouse, Ashby and Lever, fetch the board API with `curl` as the daily scan does,
then the same two commands.) A board that lists postings but keeps none usually means the
title lists or the work-authorization screen need a look, not that the board is wrong.

The Workday fetcher was written from Workday's public page structure and tested with canned
responses, because the machine that wrote it could not reach Workday. The first real run
is its live test: if a board prints `FETCH FAILURE`, open the board in a browser, open
developer tools > Network, search for a job, and compare the requests with the two in
`workday_twopass.py`'s header.

## 4. Build a fetcher for a system that is NOT YET scanned

Most job systems have a JSON feed behind their careers page. Find it, then write a small
fetcher in the same pattern as `intuit_twopass.py` (HTML list plus JSON-LD job pages) or
`workday_twopass.py` (JSON list plus JSON detail):

1. **Find the feed.** In a browser, open the careers search, filter to "analyst", and in
   developer tools > Network > Fetch/XHR find the request that returns the job list. Ask the
   person to do this and paste the request if you have no browser. Then find what a single
   job page loads: either a JSON detail request or a `<script type="application/ld+json">`
   block with a `JobPosting` (many systems embed one for search engines).
2. **Two passes when the list has no description.** The screens need the full text: a list
   without it makes work-authorization, the new-grad gate and the years check silent no-ops.
   Skip seen URLs and `title_reject` titles before pass 2.
3. **Write `jobscan/<system>_twopass.py`**: stdlib only (`urllib`), a browser User-Agent,
   a short pause between requests, `--fetch/--out/--seen/--query/--limit/--selftest`, and an
   output file shaped like `{"totalFound": N, "company": "...", "results": [{"url", "title",
   "location", "datePosted", "description"}]}`.
4. **Wire it in**: a `parse_<system>` in `parse_board.py` (copy `parse_workday`) with its
   entry in `PARSERS` and `SOURCE_NAMES`, the source name in `push.py > VALID_SOURCES`, the
   script in `selftests.py > SCRIPTS`, its check count in
   `scan-config.json > tunables.selftest_expected`, its boards in `scan-config.json > boards`,
   and a step in the daily scan prompt (`docs/task-prompts/daily-scan.md`).
5. **Selftest with canned responses** copied from a real request (trimmed), like the other
   fetchers. Run it once for real with the person watching.

Starting points per system. These are from public knowledge, not verified from this repo;
confirm each with one real request before writing code:

| System | Where to look first |
|---|---|
| Oracle Recruiting Cloud (`oraclecloud.com/hcmUI/CandidateExperience`) | REST under `/hcmRestApi/resources/latest/recruitingCEJobRequisitions` (list) and `recruitingCEJobRequisitionDetails` (one job), with the site number from the page URL |
| iCIMS (`careers-<co>.icims.com`) | the search page with `in_iframe=1` returns plain HTML; job pages carry JSON-LD `JobPosting` |
| Eightfold (`<co>.eightfold.ai`) | a JSON jobs API under `/api/apply/v2/jobs` |
| Workable (`apply.workable.com/<co>`) | a JSON API under `/api/v3/accounts/<co>/jobs` |
| Phenom and most custom `careers.<company>.com` sites | job pages with JSON-LD `JobPosting`; a `sitemap.xml` often lists every job page |
| Taleo, SuccessFactors, BrassRing | heavy JavaScript and session tokens; usually cheaper to cover by the weekly browser check (step 5) |

## 5. When a site cannot be fetched

Some sites need JavaScript, a sign-in, or block automated requests. Do not work around a
block. Cover those companies with:

- the weekly browser check (`docs/task-prompts/browser-weekly.md`), which opens each careers
  page in a real browser once a week, searches it, and feeds what it finds through the same
  filters; or
- the company's own job alert emails, which the person sets up.

Known gap: `check_live.py` has no Workday adapter yet, so a Workday posting that closes is
not marked closed automatically. Remove it from the dashboard by hand, or add an adapter
that calls the job's pass-2 URL and treats a 404 as closed after checking what a closed
posting really returns.
