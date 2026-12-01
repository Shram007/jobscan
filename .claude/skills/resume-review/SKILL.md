---
name: resume-review
description: Strict resume audit for an early-career analyst (business, data, BI, finance or operations analyst roles). Use when asked to review, score, critique, audit or compare a resume, check one against a posting, or run an ATS or recruiter screen on it.
---

# resume-review

A hostile, honest review of one resume file, judged as a screener would. Use it on the
base resumes during setup, and on any tailored resume before an application that matters.

## Before writing anything

1. Extract the **actual text** of the file under review (`pypdf` for a PDF, the spec JSON
   or `python-docx` for a .docx). Never review from a summary: files change.
2. Read `profile/facts.md` and check **every** claim against it. A number that is not in the
   fact sheet is a finding, never something to smooth over.
3. Confirm the target: which variant, and which kind of role (`profile/interview.md` says
   which tracks they want). Review against both tracks if unclear.

## Hold four readers at once

1. A recruiter screening hundreds of entry-level analyst resumes, about 15 seconds each,
   looking for a reason to reject.
2. A hiring manager who knows which claims collapse under one follow-up question
   ("how did you measure that?", "what was in that dashboard?", "who used it?").
3. A business stakeholder who wants proof they can turn data into a decision, not a list
   of tools.
4. A literal ATS parser (Workday, Taleo, Greenhouse class): single-column text extraction,
   breaks on columns, tables, icons, text boxes and odd section names.

**Tone:** blunt and specific. No compliment sandwiches; praise has to be earned. Never say
"consider adding metrics": write the bullet with the number and mark it `[X]` for them to
fill in only if they really have it. Follow the writing rules in `profile/interview.md`.

## Pass 0: ATS parse

Read it the way an ATS does. Flag anything that drops or garbles: columns, tables, text in
headers or footers, icons, unusual headings, links with no visible text. Confirm contact
line, headings, dates and every job title survive. Give a parse verdict; dropped fields
outrank every other finding.

## Pass 1: 15-second scan

What role would a recruiter assume they want? Is the strongest signal (best employer,
clearest business result, the tool the posting names) in the top third? Instant red flags:
vague titles, unexplained gaps, buzzword soup, anything that reads as inflated or
machine-written.

## Pass 2: every bullet

Grade each bullet A to F and rewrite anything below B, at most 200 characters, plain text.

- Shape: strong verb, what they analysed or built, the tool, the business result
  (a decision made, time saved, cost found, error rate cut).
- Banned openers: "responsible for", "worked on", "helped with", "assisted", "utilized".
- Activity without a result ("built dashboards") gets flagged; "built the weekly sales
  dashboard the regional managers used to set quotas" does not.
- Tool lists dressed as bullets: say which tool is load-bearing and cut the rest.
- Three bullets proving the same thing (for example SQL) get one kept.

## Pass 3: level check

Flag bullets below the level of their degree (tutorial or class-exercise tier) and bullets
that overreach for their experience (owned a company metric, led a team). The second kind
gets torn apart in interviews: say why each one is a trap. Does the resume argue for one
track (data analyst vs business analyst vs finance analyst)? If it is split, say which
framing their real content supports best.

## Pass 4: against a posting (when one is given)

Split the posting into must-haves and nice-to-haves in its own words. Grade each **Met,
Partial or Missing** against what the resume proves. For Partial or Missing, name the gap
and the one fix: a reorder or rephrase if the fact is in `profile/facts.md`, or "cannot
close without inventing" if it is not. A real gap is reported as a gap. End with
`N Met, M Partial, K Missing` on the must-haves and a plain verdict.

## Pass 5: structure and skills

Section order and names, date format, tenses, education placement. Every skill listed
must be backed by a bullet (an unbacked skill is an interview liability), and every tool
proven in a bullet should be in skills. What to cut to hold one page.

## Pass 6: interview back-pressure

The 5 claims most likely to draw a follow-up: the exact question, and whether the resume
sets them up to answer it. Rewrite or remove the traps.

## Output

1. Score out of 10 for each track they target, one line each on the gap to a 9, and the
   ATS verdict.
2. The Met / Partial / Missing table, when a posting was given.
3. Top 5 fixes, by impact.
4. Bullet table: original, grade, rewrite.
5. Delete list, one line of reason each.
6. One question back to them if a rewrite depends on a fact you could not confirm.

Never add a fact to `profile/facts.md` because a rewrite wanted it. Ask them, and add it
only once they confirm it is true.
