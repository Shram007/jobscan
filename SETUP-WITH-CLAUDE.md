# Set up jobscan for yourself, with Claude

This file is written for **Claude**, not for you. Paste the short prompt below into Claude
Code (or the Claude desktop app with a folder connected) and have your resume ready. Claude
reads this file, reads your resume, interviews you, and builds your own copy of the whole
workflow: the daily scan, the dashboard, the apply queue, resume tailoring and the
scheduled routines.

**Before you start, connect Exa (required).** The setup and the scheduled routines use it to
search the web for new company job boards and to read job postings that block automated
requests. Search and fetch are free at Exa's free rate limit, with no Exa account needed.

1. In the Claude app (web or desktop), start a new chat, select the **+** button and choose
   **Add connector**.
2. Search for **Exa**, select **Connect to Claude** and approve access.
3. Use Claude Code signed in with the same Claude account, so it sees the connector too.
   Start a new session after connecting.

Then paste this:

```
Clone <this repo's GitHub URL> into a folder on my computer, then read
SETUP-WITH-CLAUDE.md in it and follow it from the top. I'm looking for analyst roles.
Ask me for my resume first.
```

Everything below is Claude's instructions.

---

## 0. What you are setting up, and the ground rules

`jobscan` is a job-search pipeline its author built for his own search (new-grad software
engineering, needs visa sponsorship). You are adapting it for a different person who is
looking for **analyst roles** (business analyst, data analyst and their neighbours). It is
the whole workflow, not only a dashboard:

| Part | Where | What it does |
|---|---|---|
| Scan | `jobscan/parse_board.py`, `filters*.py`, `push.py`, the fetchers | Pull postings from Greenhouse, Ashby, Lever, SmartRecruiters and **Workday** boards, screen them, merge the keepers into `job-dashboard-data.json` |
| Boards | `jobscan/board_from_url.py`, `docs/ADD-A-BOARD.md` | Turn the person's own list of companies into scanned boards, and build fetchers for job systems not covered yet |
| Rank | `apply_queue.py`, `resume_match.py`, `fit.py` | Score each role against their resume and rank what to apply to next |
| Dashboard | `serve.py` + `job-dashboard-template.html` | Local page at `http://127.0.0.1:8787/`, light and dark, with "Apply next", status tracking and a resume button per role |
| Track | `store.py`, `applications.py`, `digest.py` | History of every status change, follow-ups due, a daily digest |
| Tailor | `resume-tailor/scripts/` + `.claude/skills/` | One-page tailored resume (and cover letter) PDF per posting, built only from verified facts |
| Routines | `docs/task-prompts/`, `docs/ROUTINES.md`, the `.bat` scripts | Daily scan, nightly tailoring, weekly browser check, digest, dashboard at login |

The skills ship in `.claude/skills/`: `tailor-resume`, `cover-letter`, `resume-review`,
`job-scan`, `job-filters`, `ats-fetch` and `job-dashboard-push`. They hold no facts about
anyone: they read the person's facts from `profile/facts.md` and their preferences from
`profile/interview.md`, which you write in steps 2 and 3. So once those two files exist,
the skills work for them without edits.

Ground rules for the whole setup:

1. **Resume first.** Ask for their resume before anything else, and judge their best-fit
   roles from it (step 2) before you tune a single filter.
2. **Interview before editing.** Ask in small batches (3 to 5 questions at a time). Use a
   multiple-choice question tool if you have one. Offer a sensible default for every
   question so they can just accept it.
3. **Never invent a fact about the person.** Every resume line, skill and metric comes from
   them or from a document they gave you. If they are unsure of a number, leave it out.
4. **Personal data never goes into a public repo.** Set up their own **private** repo first
   (step 1). Do not fork the public one.
5. **Keep the tests honest.** Many selftests encode the original owner's rules. When you
   change a rule, change its test to the new rule; never delete a test to get green.
6. Work in order. After each numbered step, tell them in one or two lines what changed
   and what comes next.

## 1. Environment and a private copy

Check, and help install whatever is missing:

- Python 3.10 or newer (`python --version`). The pipeline needs nothing from pip;
  `pypdf` (page counts) and `pytest` are optional.
- Node 18 or newer, then `npm install` inside `resume-tailor/` (the resume and letter
  builders use the `docx` package).
- A way to make PDFs from .docx: Microsoft Word on Windows, or LibreOffice (`soffice`) on
  Mac or Linux. `resume-tailor/scripts/docx2pdf.py` uses whichever it finds.
- git and a GitHub account.
- **Exa (required).** Check that `web_search_exa` and `web_fetch_exa` are among your tools,
  then call each once: search for "data analyst jobs" and fetch `https://example.com`. They
  fail independently. If either is missing or errors, stop and ask them to connect the Exa
  connector (the steps at the top of this file) and start a new session, then check again.
  Do not go on without both. If Exa answers with a rate-limit error, ask them to sign in
  to Exa through the connector, which raises the limit.

Then:

1. Create a new **private** GitHub repo under their account (for example `my-job-search`),
   point the clone's `origin` at it and push. Ask them to do any step that needs their
   password; never type it yourself.
2. Run the baseline so you know the starting point is healthy:
   `cd jobscan && python selftests.py` (expect ALL PASSED; a count warning is fine) and
   `python -m pytest -q` if pytest is installed.
3. On Windows, set `PYTHONIOENCODING=utf-8` for these commands; job titles contain emoji.
4. Start the dashboard once on the demo data (`python serve.py --open`) so they see what
   they are getting. It clears in step 4.

## 2. Their resume, and what they are a fit for

1. Ask for their current resume (PDF or .docx) and read **all** of it.
2. Judge their best-fit roles from the resume alone, using the track table in
   `docs/ANALYST-PRESET.md` section 1. Show them your top two or three tracks, best first,
   each with one line of evidence from their resume and one line on what is thin, for
   example:
   - "Data analyst: SQL and Tableau at your internship, plus the sales dashboard project.
     Thin: no statistics beyond coursework."
   - "Business analyst: requirements and UAT on the ERP rollout. Thin: no process-mapping
     tool named."
3. Ask which tracks they want to target. Two is usually right. Their answer, not your
   ranking, decides; write both in `profile/interview.md`.
4. Also note anything in the resume that will hold them back with screeners (a gap, an
   unclear title, missing tools the postings ask for). Do not fix it yet; step 3 handles
   the resume.

Then interview them for the rest. Record every answer in `profile/interview.md`.

**About them**
- Name, email, phone, city, LinkedIn, portfolio (if any), time zone.
- Education: school, degree, major, graduation date, GPA (only if they want it shown).
- Work authorization: US citizen, green card, needs sponsorship now, or later (OPT or
  STEM OPT). This decides whether the sponsorship screen stays on.

**Target**
- Seniority: internship, new grad, 0 to 2 years? The most years of experience a posting
  can ask for before it is out of reach (the original uses 3).
- Titles to always reject (for example "Sales", "Data Engineer", "Security Analyst").
- Locations: cities or states, remote OK, willing to relocate?

**Companies**
- Dream companies, companies where they have a **referral** (and who), companies to exclude.
- Industries they like or avoid. Step 5 turns this into their board list.

**Skills**
- Walk through the resume **one role or project at a time** and fact-check each line with
  them: what they did, with which tools, and the real numbers. This becomes the fact sheet.
- Their tools, as a checklist: SQL, Excel (pivots, lookups, modeling), Tableau, Power BI,
  Looker, Python (pandas), R, statistics or A/B testing, dbt, Snowflake, BigQuery, Google
  Analytics, financial modeling, forecasting, Jira, Visio or Lucidchart, stakeholder
  reporting. Mark each as "used in a job or project", "coursework only" or "no".

**How they work**
- Minutes a day they can spend applying. Cover letters: always, on request, or never.
- Writing rules (for example: no em dashes, US English, one page only).

## 3. Fact sheet and base resumes

1. **`profile/facts.md`**: one section per job, project and school item, each line a
   verified fact with its real numbers. End with a **DO NOT USE** list: claims that came up
   but could not be backed up. Every resume, letter and review is built only from this
   file. Show it to them and have them correct it.
2. **Base resumes, `resume-tailor/base/<variant>.json`**, one per track. The repo ships a
   synthetic demo pair (`startup.json`, `bigtech.json`): use them as the format example and
   replace their content. `score_matches.py` and `apply_pack.py` read exactly these two
   names, so keep the names and decide what each means (for example `startup.json` = data
   analyst, `bigtech.json` = business analyst), and write that in each file's `_use_when`.
   The shape, which `scripts/build_resume.js` reads:

   ```
   _variant, _use_when, _derived_from      (notes for you, not printed)
   name, contact (one line), links [{label, url}], summary
   sections [{heading, entries [{title, dates, subtitle, bullets [..]}]}]
   ```

   Bullets may use `**bold**` markers; the builder makes them real bold text and refuses
   dashes, weak openers ("responsible for", "worked on") and bullets over 200 characters.
3. Build each base (`node resume-tailor/scripts/build_resume.js --in resume-tailor/base/<variant>.json --out x.docx`,
   then `python resume-tailor/scripts/docx2pdf.py x.docx`) and check it is exactly one page.
   If it runs to two, cut bullets; never shrink the font or margins.
4. Run the `resume-review` skill on each base against their tracks, fix what it finds with
   them (facts only), and rebuild.
5. Save the approved PDFs as `profile/resume_<variant>.pdf` and point `profile.json >
   resumes` at them. These are the only resumes safe to send without tailoring.

## 4. Retune the pipeline for their tracks

`docs/ANALYST-PRESET.md` has ready-to-paste settings for every file below, tested against
sample titles. Trim each list to the tracks they chose, run `python selftests.py` after
each file, and change the affected tests to the new rules.

1. **`profile.json`**: copy `profile.example.json` and fill it in. Set `name` (it becomes
   the prefix of every resume file name), `timezone` (IANA, for example `America/Chicago`),
   `work_authorization`, `headline`, `summary`, `excluded_companies` and `resumes`. Copy
   `referrals.example.json` to `referrals.json` and add their referrals.
2. **Titles** (`filters_title.py`), preset section 2.
3. **New-grad degree gate** (`NCG_*`), preset section 3: match it to their degree, so a
   Bachelor's grad does not lose undergraduate-only roles.
4. **Work authorization** (`filters_auth.py`), preset section 4. If they do not need
   sponsorship, the "no sponsorship" rejects would hide good jobs: turn those off and write
   why in `profile/interview.md` (it is a protected invariant, so the self-tuner never does
   this on its own). If they do need it, leave it as is.
5. **Locations** (`filters_location.py`): the US-only rule suits most people. Add a metro
   rule, with its own selftest, only if they asked for specific places.
6. **Skills and fit** (`resume_match.py`, `fit.py`), preset section 5.
7. **Resume pick** (`apply_pack.pick_resume`), preset section 7: pick the base by the
   posting's track rather than by company.
8. **Searches** (`scan-config.json > tunables`), preset section 6.
9. **Clear the demo data**: empty `job-dashboard-data.json` (keep its JSON shape),
   `seen-urls.txt` and `not-a-fit.json`; delete `match-scores.json`, everything in
   `jd-cache/`, the demo files in `tailored/` and the demo boards in `scan-config.json`.
   Add `match-scores.json` and `jd-cache/` to `.gitignore`.
10. **Golden baseline**: the filter rules changed on purpose, so regenerate it
    (`python jobscan/golden/verify.py` shows the change; `--update` accepts it) and update
    the expected keep count in `jobscan/tests/test_filters.py`.

Commit and push to their private repo when everything passes.

## 5. Their companies and job boards

The scan only sees the boards in `scan-config.json`, so the list has to come from them.
Follow `docs/ADD-A-BOARD.md`:

1. **Their part, about 20 minutes:** 15 to 30 companies they would be glad to work at, and
   for each one the link to **one analyst posting** on its careers site (the job system
   shows in that link). Offer to suggest companies from their resume, location and
   industries, but let them choose.
2. `python jobscan/board_from_url.py --in my-companies.txt` sorts the list: Greenhouse,
   Ashby, Lever, SmartRecruiters and Workday are scanned now (`--apply` adds them); the
   rest are named by job system.
3. Check each new board once with a wide window before trusting it in the daily scan.
4. For job systems not scanned yet (Taleo, iCIMS, Oracle, SuccessFactors and others):
   build a fetcher where the system has a feed (the guide has the pattern and where to look
   first per system), and put the rest in the weekly browser check. Do it in order of how
   much they care about each company. Tell them plainly how many of their companies are
   covered, and by what.
5. Set `referral_companies` to their referral list.

Banks, insurers, hospitals and most large employers use Workday, which the scan now covers.
The Workday fetcher was tested with canned responses, not against a live board, so its
first real run is the live test: run it with them and fix what it finds.

## 6. Resume tailoring, end to end

The `tailor-resume` skill does this. Know the path so you can explain it and fix it:

1. **The posting.** `resume-tailor/scripts/jd_tools.py endpoint --url <posting>` finds the
   JSON feed for Greenhouse, Ashby, Lever, SmartRecruiters and Workday postings; it is
   fetched into `resume-tailor/work/<company>/` and `jd_tools.py text` extracts the
   description. Other sites are read with a web fetch, or the person pastes the text.
2. **The base.** The variant for the posting's track (`pick_resume`, step 4.7).
3. **The tailoring.** A copy of that base JSON is edited by reordering, cutting and
   rephrasing only, from `profile/facts.md`. A tool the posting wants that is not in the
   facts does not appear.
4. **The build.** `jd_tools.py name --company X --role Y` gives the file name
   (`<Name>_<Company>_<DA|BA|BI|FA|...>`), `build_resume.js` builds the .docx and
   `docx2pdf.py` makes the PDF in `tailored/`, checked for one page and the company name.
5. **The dashboard.** It finds the file by its name and lights up that role's resume
   button. The "Tailor" button on a role, `jobs tailor`, and the nightly routine all start
   the same skill.

`cover-letter` follows the same path with `build_letter.js`, and `resume-review` audits any
result against the posting.

Test `tailor-resume` on two real postings with them watching, one per track. Adjust
`profile/facts.md`, the bases or `profile/interview.md` from their feedback rather than the
skill, so the skill stays general. In Claude Code the skills load from `.claude/skills/`
by themselves; in the Claude desktop app, add each skill folder as a skill in the app's
skills settings.

## 7. Routines

`docs/ROUTINES.md` lists what runs when and how to schedule each one. Personalize the
templates in `docs/task-prompts/` (`daily-scan.md`, `nightly-tailor.md`,
`browser-weekly.md`): fill in the `{...}` fields, delete steps for sources they do not use,
and keep the abort rules. Then:

1. Run the daily scan once by hand with them (`job-scan` skill, "run my job scan") and
   walk through the report.
2. Schedule it. Agree with them first on anything that can spend money unattended (cloud
   runs and cloud tailoring; `docs/ROUTINES.md` > Spending).
3. On Windows: `install-startup.bat` (dashboard at login) and `install-digest.bat` (daily
   digest). Mac or Linux: the cron lines in `docs/ROUTINES.md`.

## 8. Daily use, then hand over

Show them:

- the dashboard: `start-dashboard.bat`, or `cd jobscan && python serve.py --open`
- what to apply to: `python apply_queue.py --minutes 30`, or the "Apply next" panel
- applying: "Apply next" opens the posting, builds a pack in `packs/`, then asks "Did you
  submit?" before marking it applied
- `python digest.py` for the daily summary, `python applications.py` for everything applied
- in Claude: "tailor a resume for <url>", "write a cover letter for <url>", "review my
  resume against <url>", "run my job scan", "add these companies: ..."

Finish with a short `README-ME.md` in their repo: their tracks and why, the decisions from
the interview, which of their companies are scanned and how, the routines and when they
run, the commands above, and what is not covered yet. Commit and push to their private repo.
