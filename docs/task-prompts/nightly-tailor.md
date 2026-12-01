# Nightly tailor (routine template)

The one step nothing else automates: roles at the top of Apply Next that have no tailored
resume yet. `apply_queue.py` marks them `needs resume (+15m)`; this run removes those 15
minutes before the person sits down to apply.

Two ways to schedule it. Pick one with the person, and write the choice in
`profile/interview.md`:

1. **This prompt as a scheduled Claude task** (Claude Code routine or Claude desktop
   scheduled task) a couple of hours after the daily scan. Uses the plan's usage.
2. **`python jobscan/tailor.py --nightly 1`** from Windows Task Scheduler or cron. It starts
   one tailoring run per top role through the same path as the dashboard's Tailor button,
   with its daily cap and budget guard. Cloud runs cost money per resume
   (`queue-config.json > tailor` holds the cap, budget and per-run estimate), so try it
   with `--dry-run` first and agree the numbers with the person before scheduling it.

Personalize the `{...}` fields, then paste everything below the line.

---

Automated run, the user is not watching. Build nothing except tailored resumes, and write
nothing outside `tailored/` and `resume-tailor/work/`. When in doubt, report and stop.

Work in `{path to the private repo}`. Read `CLAUDE.md` first.

## Step 0: confirm today's scan ran

{Cloud scan only: `git pull --no-rebase --no-edit origin main` first.}

`run_summary.json` must have `"date"` equal to today (`candidate.local_today()`, their time
zone). If it does not, the scan did not finish and the queue is stale: report and stop.

## Step 1: read the queue

```
cd jobscan
python apply_queue.py --no-sheet
```

Collect every role whose line says `needs resume`, with its score, company, title and URL.
Ignore roles that already have one. Nothing to tailor is a success: report it and stop.

## Step 2: pick

Highest score first. Skip roles whose action is `ask` (a referral should be asked for
first). Take **{1}** per run.

## Step 3: tailor

Use the `tailor-resume` skill for the batch. Do not restate its rules or hand-roll the
build. Never relaxed here: `profile/facts.md` is the only source, one page, the file names
the company, and `resume-tailor/` and `tailored/` stay where they are.

No cover letters in this run unless the person asked for them here: {no}.

## Step 4: report

One table: company, role, score, file name, pages, variant, and every requirement in the
posting the person does not meet. That last column tells them whether to apply at all.
Then one line: built, failed, and how many `needs resume` roles are still waiting.

The dashboard shows each new file on that role by itself on its next load.
