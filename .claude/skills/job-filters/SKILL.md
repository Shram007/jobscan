---
name: job-filters
description: Screening rules for this job scan (work authorization, title, new-grad degree gate, location, years of experience, URL dedup). Use in any scan step, helper or subagent that decides whether to keep a posting.
---

# job-filters

`jobscan/filters.py` is the single source of truth for whether a posting is worth
showing. Every scan step and every helper defers to it instead of carrying its own copy
of the rules. The person's own choices behind the rules (target tracks, work
authorization, degree, years cap, locations) are recorded in `profile/interview.md`.

## Use the script, do not re-implement the rules

From the repo root:

```bash
cd jobscan
python filters.py --selftest                       # run first; every check must pass
python filters.py --in runs/<date>/jobs.json --after <YYYY-MM-DD> \
    --seen ../seen-urls.txt --out runs/<date>/kept.json --report runs/<date>/report.txt
```

`--strict-seniority` applies the years check to every title, not only titles with a
seniority word. Use it for a board whose postings skew senior.

Import it when you need one predicate:

```python
import sys; sys.path.insert(0, "jobscan")
from filters import screen, work_auth_reject, title_reject, location_reject, \
    ncg_gate, extract_yoe, normalize_url, match_grade, apply_referral_cap
verdict = screen(job, after_date="2026-12-01", seen=seen_set)
# -> {"keep": bool, "reason": str, "stage": str, "flags": [str], "referral": bool}
```

Record shape: `{title, company, location, url, postedDate, source, referral?, text?, sponsorship?}`.
Always fill `text` with the full description when you have it. Work authorization, the
new-grad degree gate and the years check can only fire on text they can read; a fetch
that returns titles only makes them silent no-ops.

## Order, which is not negotiable

dedup, excluded companies, work authorization, title, new-grad gate, location, date,
seniority. Work authorization runs before titles: a role the person cannot legally take is
unusable however good the title.

## Rules worth knowing before you second-guess an output

- **Work authorization** follows `profile/interview.md`. If the person needs sponsorship,
  "no sponsorship", citizenship, permanent-residency and clearance requirements are hard
  rejects; an employer that says it sponsors green cards is a positive signal, not a
  reject. If they do not need sponsorship, those rejects were switched off on purpose
  during setup.
- **Negated sponsorship** is matched by regex, because "This position does not include
  visa sponsorship" can sit in a compensation section and slip a keyword list.
- **Location** keeps a posting if ANY listed location fits. "Remote - United States /
  Remote - Canada" is a keep. Never reject on a naive substring.
- **Degree gate** applies only to new-grad titles, and only rejects postings explicitly
  closed to the person's degree level. An unreadable requirement is a keep plus an
  "unverified" flag.
- **Years of experience** is read only between the minimum and preferred qualification
  headings, and the lowest figure wins ("2-5 years" means 2). Scanning the whole posting
  sweeps up preferred quals and wrongly drops entry-level roles.
- **Titles** match by substring and by regex, so an interposed word does not drop a fit.
  The negative list always runs first.
- **Referral companies** (`scan-config.json > referral_companies`) are exempt from the
  date window and capped at 5 per company: `screen()` handles the exemption,
  `apply_referral_cap()` the cap.
- **Dedup** works because `normalize_url()` strips scheme, www, query, fragment, a
  trailing /apply and the trailing slash. Never compare raw URL strings by hand.

## Ambiguity

When work-authorization language is genuinely ambiguous, keep the posting and list it under
"ambiguous work-authorization cases kept for review". `screen()` sets this as a flag.

## Changing a rule

Edit the `filters_*.py` module, add a selftest for the change, run `python selftests.py`,
then `python golden/verify.py` (and `--update` once the change is intended). A rule stated
anywhere else (a routine prompt, a note) that contradicts `filters.py` is wrong: fix the
prompt, not the code. `scan-config.json > protected_invariants` lists the rules the
self-tuner may never loosen on its own.
