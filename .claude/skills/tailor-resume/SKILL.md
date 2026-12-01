---
name: tailor-resume
description: Make a one-page resume PDF tailored to one job posting, built only from the verified facts in profile/facts.md. Use when asked to tailor, customize or create a resume for a role or company, when the dashboard's Tailor or Custom Resume button sends a request, or to build several at once.
---

# tailor-resume

Turns one job posting into `tailored/<Prefix>_<Company>_<ROLE>.pdf` (the prefix is the
name in `profile.json`, the role tag comes from the title: `DA`, `BA`, `BI`, `FA`, ...).
One page, real bold text, nothing invented. Run everything from the repo root.

## The one rule that matters most

**Never tailor by adding a fact.** Tailoring is reordering, cutting and rephrasing what is
already in `profile/facts.md`. If the posting wants Power BI and the person has never used
Power BI, the resume does not mention Power BI. An invented metric or tool is the worst
possible failure: the person has to defend every line in an interview.

Read `profile/facts.md` before writing any bullet, including its **DO NOT USE** list:
claims that came up but could not be backed up. They never reappear, in any wording.
Writing rules (banned punctuation, spelling, tone) are in `profile/interview.md`.

## Inputs

A posting URL, or pasted job description text (when the URL needs JavaScript or the fetch
returns nothing). Plus company and role title; prefer the fetched title when the fetch works.

## Steps

### 1. Get the job description

```bash
python resume-tailor/scripts/jd_tools.py --selftest
python resume-tailor/scripts/jd_tools.py endpoint --url "<posting url>"
```

`endpoint` prints the JSON address to fetch for Greenhouse, Ashby, Lever, SmartRecruiters
and Workday postings. Fetch it into the job's own folder, then extract the text:

```bash
mkdir -p resume-tailor/work/<company-slug>
curl -s "<api url>" -o resume-tailor/work/<company-slug>/payload.json
python resume-tailor/scripts/jd_tools.py text --in resume-tailor/work/<company-slug>/payload.json \
    --url "<posting url>" > resume-tailor/work/<company-slug>/jd.txt
```

If `endpoint` says `unknown`, or the request is refused, read the page with `web_fetch_exa`
(or another web fetch tool) and save its text as
`jd.txt`. If the text is still empty, **stop and ask for the description to be pasted**.
Never guess the requirements from the title.

### 2. Pick the base variant

`resume-tailor/base/startup.json` and `resume-tailor/base/bigtech.json` are the person's two
verified base resumes. What each one means for them (for example data analyst vs business
or finance analyst) is written in each file's `_use_when` field and in
`jobscan/apply_pack.py > pick_resume`. Use the same rule the pick uses.

### 3. Tailor

```bash
cp resume-tailor/base/<variant>.json resume-tailor/work/<company-slug>/spec.json
```

Edit only that job's `spec.json`. Allowed moves, in order of preference:

1. **Reorder.** The entry and bullets that match the posting go first.
2. **Cut bullets, not entries.** Drop the least relevant bullets to make room.
3. **Rephrase** into the posting's own words where the underlying fact is unchanged
   ("reporting" becomes "dashboards" only if the work really was dashboards).
4. **Reweight the skills lines.** Move the tools the posting names to the front of their
   line. Never add a tool that is not already in the facts.

Rewrite the summary to lead with what the posting leads with, staying inside the facts.
Bullets: at most 200 characters, outcome then method then number, bold numbers and tool
names with `**markers**`. The builder refuses dashes, double hyphens and weak openers
("responsible for", "worked on", "helped with", "assisted").

### 4. Build

```bash
python resume-tailor/scripts/jd_tools.py name --company "<Company>" --role "<Role title>"
```

That prints the file stem. If `tailored/<stem>.pdf` already exists for a **different**
posting, add `-2` to the stem. Then:

```bash
node resume-tailor/scripts/build_resume.js --in resume-tailor/work/<company-slug>/spec.json \
    --out tailored/<stem>.docx
python resume-tailor/scripts/docx2pdf.py tailored/<stem>.docx
```

`docx2pdf.py` uses LibreOffice when it is installed and Microsoft Word otherwise, and prints
the page count. If the builder refuses, fix the spec; never pass `--force`.

### 5. Check before reporting

- Exactly **1 page** (from `docx2pdf.py`). If it is 2, cut bullets. Never shrink the font
  or margins: the layout is fixed so every resume they send looks the same.
- No literal `*` and none of their banned punctuation in the PDF text.
- The company name appears (catches a resume built from another job's spec).
- Re-read every changed bullet against `profile/facts.md` and confirm each fact is there.

The dashboard finds the file by its name: `tailored/<stem>.pdf` lights up that role's
resume button on the next refresh.

### 6. Report

The file, the variant and why in one line, what was reordered or cut, and **every
requirement in the posting the person does not meet**. That last part decides whether
they apply at all.

## Several at once

1. Work out every stem first and resolve collisions before building anything.
2. One job per context: give each subagent exactly one posting, its stem and its
   `work/<company-slug>` folder, and the instruction to follow steps 1 to 6 and touch
   nothing else. Two job descriptions in one context blend.
3. At most 3 at a time: the PDF converter is the bottleneck.
4. Re-run the step 5 checks yourself on every finished file. A 2-page file, or one without
   the company name, is a failed job: rebuild it alone.
