# Architecture

## Data flow

1. **Fetch and parse.** A board's JSON is fetched (curl or any HTTP client) and parsed offline by `parse_board.py` into a common job record. Oversized boards use a two-pass fetch (`gh_twopass.py`, `sr_twopass.py`).
2. **Filter.** `filters.py` (with `filters_auth`, `filters_title`, `filters_location`, `filters_url`, `filters_common`) applies the rules and prints a reject count per stage. Work authorization always runs before any title rule.
3. **Merge.** `push.py` merges kept jobs into `job-dashboard-data.json`, verifies the result, and appends to the append-only `seen-urls.txt`. Roles the user removed (`not-a-fit.json`) are never re-added, and a role that carries an application status is never purged.
4. **Rank and apply.** `apply_queue.py` orders pending roles; `apply_pack.py` prepares the application; the page asks for confirmation before marking a role applied.
5. **Record.** Every status change becomes an event in `applications.db` (`store.py`). `digest.py` and `applications.py` read it.

## Modules

| module | responsibility |
|---|---|
| `filters*.py` | deterministic screening rules, each with a self-test |
| `parse_board.py` | offline parsers for each ATS payload |
| `push.py` | merge, verify, dedup list, Not-a-Fit purge with application-status protection |
| `check_live.py` | open-or-closed verdict per ATS, evidence-based, polite per-host rate limits |
| `apply_queue.py` | ranking and time-boxed session selection (pure) |
| `apply_pack.py` | job description capture per ATS, resume selection, answer sheet |
| `store.py` | SQLite event log, snapshots, idempotent backfill |
| `applications.py` | tracker: joins status sources, dates follow-ups |
| `digest.py` | daily markdown digest |
| `serve.py` | localhost server: page build, state persistence, API routes |
| `candidate.py` | loads the profile and referrals; personal facts never live in code |
| `self_improve.py`, `discover_boards.py` | scan self-tuning and board discovery |
| `llm_*.py` | optional local-model layer, off by default |

## Invariants

- The scan never auto-loosens a protected rule (work-authorization reject, seniority direction, dedup append-only, mandatory push).
- The queue ranks; it never removes a role from the dashboard.
- `seen-urls.txt` is append-only.
- Current status is always derived from the event log.
- No test depends on personal files: with no `profile.json` the example profile is used.

## Security model

The server binds to `127.0.0.1` and has no authentication, so it defends against the browser instead:

- Routes that expose personal data or write files (`/api/queue`, `/api/funnel`, `/api/apply-pack`) require a loopback `Host` header (blocks DNS rebinding) and, when present, a loopback `Origin` (blocks cross-site requests).
- `/api/apply-pack` only accepts URLs that are already jobs on the dashboard, so it cannot be used to fetch arbitrary addresses.
- Pack folder names are slugged to ASCII with no separators; a randomized test checks this.
- The status-sync credential is read server-side and injected into proxied requests; the page never holds it.

## Extending

- Add an ATS: a parser in `parse_board.py`, an adapter in `check_live.py`, a job-description branch in `apply_pack.py`, each with a self-test.
- Tune ranking: edit `queue-config.json`.
- Add a rule: write the function in the relevant `filters_*.py`, add a self-test case, run `python jobscan/golden/verify.py`, and update the baseline with `--update` only when the change is intended.
