# jobscan

A job-search pipeline that scans public ATS boards, filters postings with deterministic, regression-tested rules, ranks what to apply to next, and builds a ready-to-submit folder per application. It runs locally, uses only the Python standard library, and keeps an append-only history of every status change.

![Dashboard with the ranked "Apply next" panel](docs/screenshot.png)

The screenshot uses synthetic data (`job-dashboard-data.json` is generated demo content).

## What it does

- **Scan and filter.** Parses Greenhouse, Lever, Ashby, SmartRecruiters, Workday and Amazon boards (`parse_board.py`, with two-pass fetchers for boards whose list has no description), then applies work-authorization, title, location, seniority and dedup rules (`filters.py`). Every rule is a small pure function with a self-test built from a bug it once shipped.
- **Rank, don't filter.** `apply_queue.py` orders pending roles by match grade, freshness, form length, resume readiness and title fit, with an effort estimate per role. `--minutes 30` returns what fits in a 30-minute session. Weights live in `queue-config.json`.
- **Apply pack.** `apply_pack.py` creates one folder per application: the job description pulled from the ATS API, the best existing resume, and a tailoring request when no tailored resume exists. A blank `profile.json` field surfaces as a pack warning rather than a duplicated file.
- **Verify a posting is still open.** `check_live.py` decides open or closed from each ATS's own API instead of trusting HTTP status codes, which were measured to be wrong on most sites.
- **History, not just state.** Status changes are recorded as immutable events in SQLite (`store.py`). Current status is derived from the log, so it cannot drift, and follow-up reminders have real dates.
- **Closed vs not a fit.** Removed roles are split by reason: a posting that was taken down says nothing about fit, so only roles you rejected on merit count as "not a fit". Both stay blocked from re-appearing, and each removal is an event in the log.
- **Your own boards.** `board_from_url.py` turns a pasted list of careers links into scanned boards and names the job system behind the rest; [docs/ADD-A-BOARD.md](docs/ADD-A-BOARD.md) covers writing a fetcher for a new one.
- **Tailored resumes and letters.** Claude skills in `.claude/skills/` build a one-page resume or cover letter per posting from a verified fact sheet only (`resume-tailor/scripts/build_resume.js`, `build_letter.js`), and the dashboard links each file to its role by name.
- **Daily digest.** `digest.py` writes a one-page markdown summary: apply next, new strong matches, follow-ups due, funnel.
- **Local dashboard.** `serve.py` serves a single-page dashboard on `127.0.0.1` with an "Apply next" panel and a confirm-before-marking-applied flow.

## Quickstart (demo data)

```bash
python jobscan/selftests.py          # every module's self-test
python jobscan/apply_queue.py        # ranked list from the demo data
python jobscan/digest.py --no-sheet  # writes digest/<today>.md
python jobscan/serve.py --open       # dashboard at http://127.0.0.1:8787/
```

No dependencies to install. Development tools (`pytest`, `ruff`) are optional: `pip install -e ".[dev]"`.

To use it for real, copy `profile.example.json` to `profile.json` and `referrals.example.json` to `referrals.json` (both are gitignored once copied), then point the scan at your own boards in `scan-config.json`.

**Easiest path:** let Claude set it up for you. First connect the Exa connector in Claude (required; the steps are at the top of [SETUP-WITH-CLAUDE.md](SETUP-WITH-CLAUDE.md)), then paste the prompt at the top of [SETUP-WITH-CLAUDE.md](SETUP-WITH-CLAUDE.md) into Claude; it reads your resume, judges which roles you fit, interviews you, retunes the filters and scoring (an analyst preset is in [docs/ANALYST-PRESET.md](docs/ANALYST-PRESET.md)), adds the companies you care about, and sets up the skills and scheduled routines ([docs/ROUTINES.md](docs/ROUTINES.md)).

## Architecture

```mermaid
flowchart LR
  A["ATS boards<br/>Greenhouse, Lever, Ashby,<br/>SmartRecruiters, Workday"] -->|"parse_board.py"| B["filters.py<br/>work-auth, title, location,<br/>seniority, dedup"]
  B -->|"push.py"| C[("job-dashboard-data.json")]
  C --> D["apply_queue.py<br/>ranked, time-boxed"]
  D --> E["apply_pack.py<br/>JD, resume, answers"]
  F["serve.py<br/>localhost dashboard"] --- C
  F -->|"status changes"| G[("applications.db<br/>append-only events")]
  E --> G
  G --> H["digest.py<br/>applications.py"]
  I["check_live.py<br/>per-ATS liveness"] --> F
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for module responsibilities, invariants and the security model.

## Engineering notes

- **Pure core, injected I/O.** Ranking, scoring, merging and rendering are pure functions. Network transport is injected, so every fetch path is tested offline with canned responses.
- **Golden regression baseline.** `jobscan/golden/` pins the byte-exact output of the filter engine over a fixed corpus. `golden/verify.py` compares across operating systems (it normalizes line endings).
- **Invariant tests, mutation-checked.** Seeded randomized tests assert properties of the ranking (never surfaces a non-pending or blocked role, respects the per-company cap and the time budget, deterministic). Deliberately breaking the logic makes them fail.
- **Strict-only self-tuning.** `self_improve.py` may tighten screening automatically (park a dead board, switch to two-pass fetching). It refuses to loosen a protected invariant and records the request for a human.
- **Local-only security model.** The server binds to loopback, rejects foreign `Host` and `Origin` headers on routes that expose personal data or write files, only builds packs for URLs already on the dashboard, and keeps credentials server-side.
- **Append-only event log.** Backfill is idempotent (unique on url, type and timestamp). A bulk edit is flagged so its date is treated as a lower bound, not an apply date.

## Testing

- 947 self-test checks across 34 modules (`python jobscan/selftests.py`)
- 216 pytest tests including randomized invariant tests (`python -m pytest -q`)
- Golden filter baseline (`python jobscan/golden/verify.py`)
- CI runs lint, self-tests, pytest and the golden check on Linux and Windows (`.github/workflows/ci.yml`)

## Limitations

- The filter rules encode one candidate's situation (needs visa sponsorship, holds a Master's degree). Adapting them means editing `filters_*.py`; moving the remaining rules into `profile.json` is the next step.
- Tailoring is model work: the skills and builders make it repeatable and fact-checked, but Claude does the writing, and the fact sheet is only as good as the interview behind it.
- The Workday fetcher is tested against canned responses; its first live run is the real test. `check_live.py` has no Workday adapter yet.
- The dashboard template is a single large HTML file, and `serve.py` applies string patches to it. Splitting it into modules is the main refactor left.
- Scanning depends on the public posting APIs of each ATS. Check each provider's terms and keep request rates polite.

## License

MIT. See [LICENSE](LICENSE).
