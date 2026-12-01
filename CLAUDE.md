# Job search pipeline

A personal job-search pipeline: a daily scan of company job boards, a local dashboard,
an "apply next" queue, and one-page resumes tailored per posting from verified facts.

**First session in a new copy:** if `profile/facts.md` does not exist yet, this copy has
not been set up. Read `SETUP-WITH-CLAUDE.md` and follow it from the top before doing
anything else.

## Layout

- `jobscan/` stdlib-only Python: board fetchers and parsers, filters, the dashboard merge
  (`push.py`), the server (`serve.py`), ranking, tracking. Every screening rule lives in
  code here, never in a prompt.
- `job-dashboard-data.json` the jobs. Only scans write it (through `push.py`).
  `job-dashboard-template.html` is the page, with no data in it.
- `scan-config.json` boards and tunables, updated by `board_from_url.py`,
  `discover_boards.py` and `self_improve.py`.
- `seen-urls.txt` dedup list and permanent blocklist. `not-a-fit.json` roles the person
  removed on the dashboard.
- `profile/` the person's fact sheet (`facts.md`), interview notes (`interview.md`) and
  approved resumes. `profile.json` contact details for apply packs (gitignored).
- `resume-tailor/` base resumes (`base/*.json`) and build scripts. `tailored/` generated
  resumes and letters (gitignored).
- `.claude/skills/` the skills: `tailor-resume`, `cover-letter`, `resume-review`,
  `job-scan`, `job-filters`, `ats-fetch`, `job-dashboard-push`.
- `docs/task-prompts/` the scheduled task prompts (`docs/ROUTINES.md` says what runs when).
  These files are the only readable copy: change the file and the scheduled task together.
- `docs/ADD-A-BOARD.md` adding companies and job systems. `docs/ANALYST-PRESET.md` the
  analyst-role filter settings.

## Rules

- **Never invent a fact about the person.** Resumes, letters and answers come only from
  `profile/facts.md`, and nothing on its DO NOT USE list is used in any wording. A fact is
  added to it only when the person confirms it.
- **Personal data stays in this private repo.** Never copy the fact sheet, resumes,
  `profile.json`, `referrals.json` or application history anywhere public.
- `seen-urls.txt` is append-only. Never prune or rewrite it.
- Never loosen a protected invariant in `scan-config.json` on your own (work-authorization
  rejects, the new-grad gate, the seniority check, Greenhouse first-published dates, Lever
  pagination, append-only dedup, the mandatory merge). Report it for the person to decide.
- A scan run that died partway writes nothing to the dashboard data.
- `tailor-resume` and `cover-letter` name `resume-tailor/` and `tailored/` by path. Do not
  move or rename them.
- "Today" is `candidate.local_today()` (the person's time zone from `profile.json`), never
  the machine's clock.
- Do not read the big data files whole (`job-dashboard-data.json`, `seen-urls.txt`,
  `job-dashboard-template.html`, `jobscan/tests/fixtures/corpus.json`): use the scripts,
  `grep` or line ranges.
- Run `python selftests.py` (from `jobscan/`) after any edit to `filters*.py`,
  `parse_board.py`, `push.py`, a fetcher, `serve.py` or the template.
- On Windows, set `PYTHONIOENCODING=utf-8` for these commands (job titles contain emoji),
  and never edit UTF-8 files with PowerShell `Set-Content`.

## Scratch

Scan runs write under `jobscan/runs/<date>/`, tailoring under `resume-tailor/work/<company>/`
(both gitignored). `self_improve.py --runs-dir runs --apply` ages old runs out.

## Commands (from `jobscan/`)

    python selftests.py                 # every selftest, one line each
    python serve.py --open              # dashboard at http://127.0.0.1:8787/
    python apply_queue.py --minutes 30  # what to apply to next, in the time they have
    python apply_pack.py <job url>      # one apply pack: description, resume, answers
    python applications.py              # everything applied, with follow-ups due
    python digest.py                    # digest/<date>.md: apply next, new matches, follow-ups
    python score_matches.py --rescore   # resume match score per job
    python fit.py --job-url URL         # description fit for one posting
    python board_from_url.py --in ../my-companies.txt [--apply]   # sort careers links into boards
    python workday_twopass.py --fetch --url <board> --name "<Co>" --out x.json   # one Workday board
    python push.py --data ../job-dashboard-data.json --inspect
    python tailor.py --status           # tailoring runs and estimated cloud spend
    python jobs.py next                 # the dashboard from a terminal (jobs.bat at the root)

## Data conventions

- `match` is one of `🔥 Strong`, `✅ Good`, `🟡 Partial`; `push.py` normalizes it.
- `postedDate` is `YYYY-MM-DD`. Greenhouse dates come from `first_published`.
- Tailored files are found by name: `tailored/<Prefix>_<Company>_<ROLE>.pdf` and
  `<Prefix>_<Company>_CoverLetter.pdf`, the prefix from `profile.json`.
- Expected selftest counts live in `scan-config.json > tunables.selftest_expected`.
