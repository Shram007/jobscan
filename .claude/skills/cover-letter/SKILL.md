---
name: cover-letter
description: Write a one-page cover letter PDF for one job posting, built only from the verified facts in profile/facts.md, plus a plain-text copy for the application box. Use when asked to write or tailor a cover letter for a role or company, or when the dashboard's cover letter option sends a request.
---

# cover-letter

Turns one posting into `tailored/<Prefix>_<Company>_CoverLetter.pdf` (the prefix is the
name in `profile.json`; the dashboard looks for exactly that name). The companion of
`tailor-resume`: when both are asked for, build the resume first so the letter and the
resume tell the same story.

## The one rule that matters most

**Never add a fact.** Every claim must already be in `profile/facts.md`, and nothing on its
**DO NOT USE** list appears in any wording. Follow the writing rules in
`profile/interview.md`. Never state work-authorization status, a total years-of-experience
number, or users or adoption for a personal project that nobody measured.

## Steps

### 1. Get the job description

Same as `tailor-resume` step 1: `jd_tools.py endpoint`, fetch into
`resume-tailor/work/<company-slug>/`, `jd_tools.py text`. Reuse the `jd.txt` if the resume
was just built. If the text is empty, ask for it to be pasted. Never write a letter from
the title alone.

### 2. Pick the angle

Use the same base variant `tailor-resume` would. The letter leads with whatever that
variant leads with (for example the analysis and reporting work for a data analyst
posting, the stakeholder and process work for a business analyst posting).

### 3. Write it

One page, first person, to the "<Company> hiring team", about 250 to 350 words:

1. **Opening, 2 to 3 sentences:** why this role at this company, tied to something real
   and checkable in the posting. Never "I am excited to apply".
2. **Body, 2 short paragraphs:** the two experiences from the fact sheet that best match
   the posting's top requirements, each as what they did and what came of it. Say what a
   project is in plain words before any technical detail.
3. **Close, 1 to 2 sentences:** confident and specific, with a light ask to talk.

Plain and specific beats impressive. Cut any sentence that would fit any job.

### 4. Build the PDF

Copy `name`, `contact` and `links` from the base resume spec so the header matches the
resume. Get the stem from the dashboard's rule: `<Prefix>_<Company letters and digits
only>_CoverLetter`, where the prefix is what
`python resume-tailor/scripts/jd_tools.py name --company X --role Y` prints before the
first underscore.

```bash
# resume-tailor/work/<company-slug>/letter.json:
# {"name", "contact", "links", "date", "greeting", "paragraphs": [...], "closing", "signature"}
node resume-tailor/scripts/build_letter.js --in resume-tailor/work/<company-slug>/letter.json \
    --out tailored/<stem>.docx
python resume-tailor/scripts/docx2pdf.py tailored/<stem>.docx
```

The builder refuses dashes, double hyphens, asterisks and bodies over 400 words.

### 5. Check

- Exactly **1 page**. If not, cut words; never shrink the font.
- Re-read every sentence against `profile/facts.md`.
- The company name is right everywhere (a letter that names another company is the
  classic copy-paste failure).

### 6. Report, short

The file name, the full letter as plain text so it can be pasted into an application box,
and one line on the angle or one caution if a top requirement had no honest match.
