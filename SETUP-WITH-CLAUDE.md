# Set up jobscan for yourself, with Claude

This file is written for **Claude**, not for you. Paste the short prompt below into Claude
(Claude Code, or the Claude desktop app with a folder connected), and Claude will read this
file, interview you, and build your copy of the pipeline.

```
Clone <this repo's GitHub URL> into a folder on my computer, then read
SETUP-WITH-CLAUDE.md in it and follow it from the top. Interview me before you change
anything. I'm looking for analyst roles.
```

Everything below is Claude's instructions.

---

## 0. What you are setting up, and the ground rules

`jobscan` is a stdlib-only Python job-search pipeline that its author built for his own
search (new-grad software engineering, needs visa sponsorship). You are adapting it for a
different person who is looking for **analyst roles**. It has five parts:

| Part | Where | What it does |
|---|---|---|
| Scan | `jobscan/parse_board.py`, `filters*.py`, `push.py` | Pull postings from public ATS APIs (Greenhouse, Ashby, Lever, SmartRecruiters), screen them, merge the keepers into `job-dashboard-data.json` |
| Rank | `apply_queue.py`, `resume_match.py`, `fit.py` | Score each role against the resume and rank what to apply to next |
| Dashboard | `serve.py` + `job-dashboard-template.html` | Local page at `http://127.0.0.1:8787/` with an "Apply next" panel and status tracking |
| Track | `store.py`, `applications.py`, `digest.py` | Append-only history of every status change, follow-ups, a daily digest |
| Tailor | `resume-tailor/scripts/` + the skills you will write | One-page tailored resume PDF per role, built only from verified facts |

Ground rules for the whole setup:

1. **Interview before editing.** Ask in small batches (3 to 5 questions at a time). Use a
   multiple-choice question tool if you have one. Offer a sensible default for every
   question so the user can just accept it.
2. **Never invent a fact about the user.** Every resume line, skill and metric must come
   from them or from a document they gave you. If they are unsure of a number, leave it out.
3. **Personal data never goes into a public repo.** Before the first commit, set up their
   own **private** repo (step 1). Do not fork the public one.
4. **Keep the tests honest.** Many selftests encode the original owner's rules. When you
   change a rule, update the test to the new rule; never delete a test just to get green.
5. Work in order. After each numbered step, tell the user in one or two lines what changed
   and what is next.

## 1. Environment and a private copy

Check, and help install whatever is missing:

- Python 3.10 or newer (`python --version`). The core needs nothing from pip.
- Node 18 or newer, then `npm install` inside `resume-tailor/` (the resume builder uses
  the `docx` package).
- A way to make PDFs from .docx: Microsoft Word on Windows (`resume-tailor/scripts/docx2pdf.py`
  uses it), or LibreOffice (`soffice`) on Mac/Linux.
- git and a GitHub account.

Then:

1. Create a new **private** GitHub repo under the user's account (for example `job-search`).
   Point the clone's `origin` at it and push. Ask them to do any step that needs their
   password; never type it yourself.
2. Run the baseline so you know the starting point is healthy:
   `cd jobscan && python selftests.py` (expect ALL PASSED) and `python -m pytest -q`
   (optional, needs `pip install pytest`).
3. On Windows, set `PYTHONIOENCODING=utf-8` for these commands; job titles contain emoji.

## 2. Interview

Ask these, grouped roughly like this. Record every answer in `profile/interview.md` so the
decisions are written down.

**A. About them**
- Full name, email, phone, city, LinkedIn, portfolio (if any), time zone.
- Education: school, degree, major, graduation date, GPA (only if they want it shown).
- Work authorization: US citizen / green card / needs sponsorship now / needs it later
  (OPT, STEM OPT). This decides whether the sponsorship screen stays on.

**B. Target roles**
- Which analyst tracks? Offer: data analyst, business analyst, BI / analytics engineer,
  product analyst, financial analyst / FP&A, operations analyst, marketing analyst,
  risk or credit analyst, strategy / consulting analyst, quantitative analyst. Let them pick several.
- Seniority: internship, new grad, 0 to 2 years? What is the most years of experience a
  posting can ask for before it is out of reach (the original uses 3)?
- Titles to always reject (for example "Senior", "Manager", "Sales", "Data Engineer").
- Locations: which cities or states, remote OK, willing to relocate?

**C. Companies**
- Dream companies, companies where they have a **referral** (and who the referrer is),
  companies to exclude.
- Industries they like or avoid (tech, finance, healthcare, consulting, government).

**D. Experience and skills**
- Ask for their current resume (PDF or .docx). Read it fully.
- Then walk through it **one role or project at a time** and fact-check each line with them:
  what they actually did, the tools, the real numbers. This becomes the fact sheet (step 4).
- Their tool stack. Offer a checklist: SQL, Excel (pivots, lookups, modeling), Tableau,
  Power BI, Looker, Python (pandas), R, statistics / A/B testing, dbt, Snowflake, BigQuery,
  Google Analytics, financial modeling, forecasting, Jira, stakeholder reporting.
  Mark each as "used in a job / project", "coursework only" or "no".

**E. How they want to work**
- Minutes per day they can spend applying. Cover letters: always, on request, or never.
- Writing rules (for example: no em dashes, US English, one page only).

## 3. Retune the pipeline for analyst roles

Make these edits, run `python selftests.py` after each file, and fix the affected tests to
match the new rules.

1. **`profile.json`**: copy `profile.example.json` and fill it from the interview.
   Set `timezone` (IANA name, for example `America/Chicago`), `work_authorization`,
   `headline`, `summary`, `excluded_companies`, and `resumes` (see step 4 for the variants).
   Also copy `referrals.example.json` to `referrals.json` and add their referral companies.
2. **Titles, `jobscan/filters_title.py`**: replace `TITLE_POSITIVE` (currently software and
   AI engineer titles) with their analyst titles, for example "data analyst",
   "business analyst", "business intelligence", "analytics", "financial analyst", "fp&a",
   "product analyst", "operations analyst", "insights analyst", "reporting analyst",
   "analyst i", "associate analyst", plus the early-career markers already there.
   Extend `TITLE_NEGATIVE` with their rejects. Set `MAX_YOE` to their answer.
   Watch for false positives: "Analyst" also appears in security analyst, sales analyst,
   and "Senior Analyst" titles. Add a selftest for each one you decide on.
3. **New-grad degree gate (`NCG_*` in `filters_title.py`)**: on "new college grad" titles,
   the original rejects postings that only take current undergraduates or require a PhD,
   because its owner already holds a Master's. Match these patterns to the user's degree
   and status: a current student or a Bachelor's grad should not lose undergraduate-only
   roles.
4. **Work authorization, `jobscan/filters_auth.py`**: if they do **not** need sponsorship,
   the "no sponsorship" and citizenship-required rejects would hide good jobs. Disable
   `SPONSORSHIP_REJECT` and the citizenship patterns (keep the clearance ones only if they
   cannot get a clearance). `work_auth_reject` is listed in `scan-config.json >
   protected_invariants` so the self-tuner never loosens it on its own: you are making this
   change deliberately, so record why in `profile/interview.md`. If they **do** need
   sponsorship, leave it as is; `sponsors.py` already ranks companies by H-1B history.
5. **Locations, `jobscan/filters_location.py`**: the US-only rule is fine for most people.
   If they want specific metros only, add that as a new rule with its own selftest.
6. **Skills, `jobscan/resume_match.py > SKILLS`**: this dictionary is what the match score
   counts, and it is all engineering terms today. Add analyst skills with regexes in the
   same style: excel, tableau, power bi, looker, sql (already there), r, pandas, statistics,
   a/b testing, dbt, snowflake, bigquery, google analytics, financial modeling, forecasting,
   dashboards, stakeholder management. Remove terms that only add noise for analyst postings.
   Check `fit.py` for its own skill or title lists and align them.
7. **Resume variants, `jobscan/apply_pack.py > pick_resume`**: today it picks `bigtech` for
   companies in `scan-config.json > referral_companies` and `startup` otherwise. Map that to
   their variants (step 4). Two good options: by company (as today) or by role track
   (data vs finance). Keep it simple; two variants is plenty.
8. **Boards, `scan-config.json > boards`**: replace the sample boards with companies that
   hire their kind of analyst and post on Greenhouse, Ashby, Lever or SmartRecruiters. Find
   each company's board slug from its careers page URL (`boards.greenhouse.io/<slug>`,
   `jobs.ashbyhq.com/<slug>`, `jobs.lever.co/<slug>`). Start with 20 to 40.
   Set `referral_companies` to their referral list.
   **Be upfront about the limit:** banks, consulting firms and most large non-tech employers
   use Workday, Taleo, iCIMS or Oracle, which this pipeline does not scan. Tech, fintech and
   startups mostly use the four supported systems. For the rest, suggest saved LinkedIn or
   company job alerts, and offer to add a Workday parser later as a separate project.
9. **Clear the demo data** (after step 4 gives them real base resumes): empty
   `job-dashboard-data.json` (keep the JSON shape, an empty list), empty `seen-urls.txt`
   and `not-a-fit.json`, delete `match-scores.json`, everything in `jd-cache/`, and the demo
   PDFs in `tailored/`. Add `match-scores.json` and `jd-cache/` to `.gitignore`; they are
   regenerated. Before clearing, start the dashboard once on the demo data
   (`cd jobscan && python serve.py --open`) so they see what they are getting.
10. **Golden baseline**: the filter rules changed on purpose, so regenerate it
    (`python jobscan/golden/verify.py` shows the mismatch, and the same command with
    `--update` accepts it once the change is intended) and update the expected keep count in
    `jobscan/tests/test_filters.py`.
11. Replace the filename placeholder: `resume-tailor/scripts/jd_tools.py` builds filenames
    as `YourName_<Company>_<ROLE>`. Change it to use `candidate.file_prefix()` (as
    `jobscan/tailor.py` already does) or their name, and change `role_abbrev` to analyst
    abbreviations (DA, BA, FA, BI, PA).

When everything passes, commit and push to their private repo.

## 4. Their resume material

1. **Fact sheet, `profile/facts.md`**: one section per job, project and school item, each
   line a verified fact with its real numbers. End with a **DO NOT USE** list: claims that
   came up in the interview but they could not back up. Every resume and cover letter is
   built only from this file. Show it to them and ask them to correct it.
2. **Base resumes, `resume-tailor/base/<variant>.json`**: one per variant. The repo ships
   a synthetic demo pair (`startup.json`, `bigtech.json`); use them as the format example
   and replace their content. `score_matches.py` and `apply_pack.py` read exactly these
   two names, so either keep the names (and decide what each means for them, for example
   startup = data analyst, bigtech = finance analyst) or rename them in both scripts. Shape,
   which `scripts/build_resume.js` reads:

   ```
   _variant, _use_when, _derived_from      (notes for you, not printed)
   name, contact (one line), links [{label, url}], summary
   sections [{heading, entries [{title, dates, subtitle, bullets [..]}]}]
   ```

   Bullets may use `**bold**` markers; the builder turns them into real bold text.
   Build each base with `node scripts/build_resume.js --in base/<variant>.json --out x.docx`,
   convert to PDF, and check it is exactly one page. If it runs to two pages, cut bullets;
   never shrink the font or margins.
3. Save the approved PDFs as `profile/resume_<variant>.pdf` and point `profile.json >
   resumes` at them. These are the only resumes safe to send without tailoring.

## 5. Write their skills

Create these as Claude skills (in Claude Code: `.claude/skills/<name>/SKILL.md` inside their
private repo; in the Claude app: use the skill creator or the "save as skill" flow). Skills
must **reference** `profile/facts.md` rather than copy facts into themselves, so a skill
never goes stale.

1. **`tailor-resume`** (most important). Input: a posting URL or pasted job description.
   Steps:
   - Fetch the description (if the URL is JavaScript-only, ask the user to paste it).
   - Pick the base variant using the same rule as `pick_resume`.
   - Read `profile/facts.md` and its DO NOT USE list.
   - Tailor by **reordering, cutting and rephrasing existing facts only**. Mirror the
     posting's vocabulary where a fact genuinely matches (for example "dashboards" vs
     "reporting"). If the posting asks for a tool they have not used, it does not appear.
   - Get the filename with `python resume-tailor/scripts/jd_tools.py name ...`, write the
     spec JSON, build with `build_resume.js`, convert to PDF into `tailored/`.
   - Checks before reporting done: exactly one page, no literal `*`, none of the
     punctuation they banned, the company name appears, every bullet within their length rule.
   - Report: file path, variant used, and any requirement in the posting they do not meet.
2. **`cover-letter`** (only if they want letters). Same fact rules, one page, three or four
   short paragraphs: why this company (one specific, checkable reason), two matching
   stories from the fact sheet, close. PDF into `tailored/` plus plain text in chat.
3. **`job-filters`**: a short skill that states their screening rules in words and says
   `jobscan/filters.py` is the single source of truth, so any scan or helper defers to it.
4. **`job-scan`**: how to run one scan end to end (step 6), so they can just say
   "run my job scan".

Test `tailor-resume` on two real postings with them watching, and adjust the skill from
their feedback.

## 6. The daily scan

The repo has every stage but no single scan command. Write `jobscan/scan.py` that, for each
`active` board in `scan-config.json`:

1. fetches the public board API
   (Greenhouse `https://boards-api.greenhouse.io/v1/boards/<slug>/jobs?content=true`,
   Ashby `https://api.ashbyhq.com/posting-api/job-board/<slug>?includeCompensation=true`,
   Lever `https://api.lever.co/v0/postings/<slug>?mode=json`), saves the raw payload under
   `jobscan/runs/<date>/`, and runs `parse_board.py` on it (`gh_twopass.py` exists for very
   large Greenhouse boards);
2. runs `filters.py` over the combined records with `seen-urls.txt` for dedup;
3. runs `push.py` to merge keepers into `job-dashboard-data.json` (it appends to `seen-urls.txt`);
4. optionally `fit.py --backfill` and `score_matches.py` to refresh scores;
5. runs `python self_improve.py --runs-dir runs --apply` so dead boards get parked and old
   run folders get cleaned up.

Use only the standard library (`urllib`), be polite (a short pause between boards), and add
a selftest with canned responses like the other modules. Then schedule it once a day with
Windows Task Scheduler, cron, or a Claude scheduled task, and run it once with them.

Invariants to keep: `seen-urls.txt` is append-only, never rewritten. Greenhouse dates come
from `first_published`, never `updated_at`. Lever must paginate.

## 7. Daily use, then hand over

Show them:

- `start the dashboard`: `cd jobscan && python serve.py --open`
- `what should I apply to`: `python apply_queue.py --minutes 30`
- applying: the dashboard's "Apply next" button opens the posting, builds a pack in
  `packs/`, then asks "Did you submit?" before marking it applied
- `python digest.py` for the daily summary, `python applications.py` for everything applied
- "tailor a resume for <url>" in Claude uses their `tailor-resume` skill

Finish by writing a short `README-ME.md` in their repo: what was set up, the decisions from
the interview, the commands above, and what is not covered (Workday-style employers). Then
commit and push to their private repo.
