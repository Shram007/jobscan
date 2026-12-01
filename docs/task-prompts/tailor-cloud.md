# Tailor one resume (dashboard / `jobs tailor`)

Template used by `jobscan/tailor.py`. It fills the `{...}` fields and sends the result as
the task of a new cloud session (`claude --cloud --model sonnet`) or a local
`claude -p` run. This file is the readable copy; there is no other.
`{setup}` and `{publish}` come from `SETUP` / `PUBLISH` in `tailor.py`. Local runs are
non-interactive, so they can only use the tools in `local_allowed_tools` (which includes
WebFetch, WebSearch and the Exa fetch/search tools for postings that 403 a direct request).
Local is the default and runs in a hidden window; its `{setup}` tells it to make PDFs with
`resume-tailor/scripts/docx2pdf.py` (Word), since this PC has no LibreOffice.

Cloud runs deliver through `jobscan/tailor_inbox.py push` to the private `tailored-inbox` branch (never `main`); the PC empties it into `tailored/`.
---

Tailor a resume for one job. This is an automated request from the job dashboard; the user is not watching, so make reasonable choices and report them.

Job: {company} | {title}
Posting: {url}

1. {setup}
2. Invoke the `tailor-resume` skill for this posting. {build}
3. Hard rules the skill already enforces, never relaxed here: the `profile/` masters are the only source, never fabricate a metric, keep it to one page, and the file must name the company. Do not move or rename `resume-tailor/` or `tailored/`.
4. {publish}
5. Final reply, short: the file path(s), page count, the base variant used, and any requirement in the posting the candidate genuinely does not meet.
