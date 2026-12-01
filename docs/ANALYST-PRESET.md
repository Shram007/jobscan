# Analyst preset

Ready-to-paste settings that turn the scan from software engineering to business,
data and finance analyst roles. Written for Claude during setup (`SETUP-WITH-CLAUDE.md`,
step 4). Read the person's resume and agree their tracks **before** using this file:
the lists below are a starting point that you trim to their tracks, not a fixed answer.

Every list was run against the sample titles in section 9 on 2026-12-01. After you paste
and trim, add those samples (and any you add) as selftests in `jobscan/filters.py`.

## 1. Pick their tracks from the resume

Read the whole resume first. Then rank the tracks below by the evidence in it, and show
the person your top two or three with one line of evidence each, for example
"Data analyst: SQL and Tableau at your internship, a churn dashboard project".

| Track | Resume evidence that points to it | Title words |
|---|---|---|
| Data analyst | SQL, Python or R, dashboards, cleaning data, statistics coursework | data analyst, analytics, insights, reporting |
| Business analyst | requirements, process maps, user stories, UAT, Jira, working between business and tech | business analyst, business systems analyst |
| BI / analytics engineer | Tableau, Power BI, Looker, data modeling, dbt, warehouse work | business intelligence, BI developer, analytics engineer |
| Product analyst | A/B tests, funnels, product metrics, event data | product analyst, growth analyst |
| Financial analyst / FP&A | Excel models, budgets, forecasts, variance analysis, accounting or finance degree | financial analyst, FP&A, finance analyst |
| Operations analyst | process improvement, supply chain, scheduling, KPIs | operations analyst, supply chain analyst |
| Risk / credit analyst | credit, underwriting, fraud, compliance, banking | risk analyst, credit analyst |
| Marketing analyst | campaigns, Google Analytics, attribution, CRM | marketing analyst |

Two tracks is usually right. A third only when the resume already supports it, because
every track you add dilutes the dashboard.

## 2. Titles, `jobscan/filters_title.py`

Replace these four lists. Delete the lines for tracks the person did not pick (for example
drop `"fp&a"`, `"financial analyst"` and `"finance analyst"` if finance is out).

```python
TITLE_POSITIVE = [
    "data analyst", "business analyst", "business intelligence", "bi analyst",
    "bi developer", "analytics engineer", "analytics associate", "reporting analyst",
    "insights analyst", "product analyst", "operations analyst", "financial analyst",
    "finance analyst", "fp&a", "strategy analyst", "marketing analyst",
    "growth analyst", "pricing analyst", "revenue analyst", "risk analyst",
    "credit analyst", "decision science", "associate analyst", "junior analyst",
    "analyst i", "analyst 1", "analyst, ", "new grad", "new graduate", "early career",
    "entry level", "entry-level", "university grad", "recent graduate", "college grad",
]
TITLE_NEGATIVE = [
    "senior ", "sr. ", "sr ", "(sr)", "staff ", "principal", "lead analyst",
    "head of", "director", "vice president", " vp ", "manager", "intern ", "internship",
    "recruiter", "security analyst", "soc analyst", "cyber", "threat", "malware",
    "penetration", "network analyst", "help desk", "desktop support", "service desk",
    "lab analyst", "laboratory", "chemist", "quality control", "qc analyst",
    "call center", "customer service", "data entry", "clerk", "teller",
    "account executive", "sales representative",
]
TITLE_NEGATIVE_RE = [
    r"(?<![a-z])lead(?:s|er)?(?![a-z])",
    r"(?<![a-z])principal(?![a-z])",
    r"(?<![a-z])senior(?![a-z])",
    r"(?<![a-z])sr\.?(?![a-z])",
    r"(?<![a-z])staff(?![a-z])",
    r"(?<![a-z])(?:iii|iv|v|3|4|5)\s*$",          # Analyst III and up
]
TITLE_POSITIVE_RE = [
    r"\b(?:data|business|bi|product|operations|ops|financial|finance|marketing|growth|"
    r"pricing|revenue|risk|credit|strategy|reporting|insights|analytics|commercial|"
    r"supply\s+chain|procurement|healthcare|clinical\s+data|people|hr|workforce|sales)"
    r"\s+(?:\w+\s+){0,2}analyst",
    r"business\s+intelligence",
    r"analytics\s+(?:engineer|associate)",
    r"\b(?:associate|junior|entry[\s-]level)\s+(?:\w+\s+){0,2}analyst",
    r"\banalyst\s*(?:i|1)\b",
    r"^\s*analyst\s*$",
]
```

Then:

- Remove `"intern"` and `"internship"` from `TITLE_NEGATIVE` if they want internships, and
  remove `"intern"` from `EARLY_CAREER_MARKERS` only if they do **not**.
- `SENIORITY_SIGNAL = ["lead", "senior", "sr", "staff", "principal", "ii", "2", "specialist", "consultant"]`.
  "Analyst II" is often open to one or two years of experience, so it is not dropped by
  title; the years check below decides it. Change the lookahead in `_SENIORITY_RE` from
  `(?![a-z])` to `(?![a-z0-9])` so "2" does not fire inside "2026".
- `MAX_YOE = 2` for a new grad, 3 if they have a year or more of full-time work. Ask.
- `STRICT_YOE_TITLE_RE`: replace the engineering pattern with
  `re.compile(r"\banalyst\s+(?:ii|2)\b|\bconsultant\b")`.
- `is_software_role`: rename nothing, but replace its `core` list with their track words
  (for example `["data analyst", "business analyst", "business intelligence", "analytics"]`).
  It only flags a kept role whose title is outside their core; it never drops one.
- `match_grade`: `strong` = the title words of their first track, `good` = the second
  track plus `"analyst"`, everything else Partial.

## 3. New-grad degree gate (`NCG_*`)

The original gate rejects undergraduate-only and PhD-only new-grad roles because its
owner already held a graduate degree. Set it to the person's degree:

- **Bachelor's, graduated or graduating:** undergraduate-only roles are fine for them.
  ```python
  NCG_REJECT_PATTERNS = [
      r"ph\.?d\.?\s+(?:is\s+)?required",
      r"master'?s\s+(?:degree\s+)?(?:is\s+)?required",
      r"must\s+(?:be\s+)?(?:currently\s+)?(?:enrolled|pursuing)\s+(?:in\s+)?an?\s+(?:mba|master)",
  ]
  ```
- **Master's:** keep the original lists.
- **Current student looking for internships:** leave `NCG_REJECT_PATTERNS` empty.

The optional LLM screen (`jobscan/llm_screen.py`, off unless `llm-config.json` turns it on)
asks its degree question about a completed Master's in Computer Science. If you turn it on,
rewrite that `build_user` sentence to describe the person's own degree and date.

## 4. Work authorization, `jobscan/filters_auth.py`

Unchanged if they need sponsorship. If they do not, follow setup step 4 and switch off the
sponsorship and citizenship rejects deliberately. Banks and defense-adjacent employers often
require citizenship (for example RTX's Workday postings), so that switch matters more for
analysts than it did for the original owner.

## 5. Skills, `jobscan/resume_match.py`

Add these to `SKILLS` (same `name: (weight, regex)` style; `sql` and `python` are already
there). Remove the AI, frontend and infrastructure entries that will only add noise, or
drop their weight to 0.2.

```python
    "excel": (1.0, r"excel|spreadsheets?|vlookup|xlookup|pivot tables?"),
    "tableau": (1.0, r"tableau"),
    "power bi": (1.0, r"power ?bi|dax"),
    "looker": (0.8, r"looker|lookml|looker studio"),
    "r": (0.8, r"r programming|rstudio|tidyverse|ggplot2?"),
    "pandas": (0.8, r"pandas|numpy|jupyter"),
    "statistics": (0.8, r"statistic(?:s|al)|regression|hypothesis test(?:s|ing)"),
    "a/b testing": (0.8, r"a/?b test(?:s|ing)?|experimentation|experiment design"),
    "dbt": (0.6, r"dbt"),
    "snowflake": (0.6, r"snowflake"),
    "bigquery": (0.6, r"bigquery"),
    "databricks": (0.6, r"databricks"),
    "google analytics": (0.6, r"google analytics|ga4|adobe analytics"),
    "financial modeling": (0.8, r"financial model(?:ing|s)?|dcf|valuation"),
    "forecasting": (0.8, r"forecast(?:s|ing)?|budget(?:s|ing)?|variance analysis"),
    "dashboards": (0.8, r"dashboards?|data visuali[sz]ation|kpi reporting"),
    "requirements": (0.6, r"requirements? gathering|business requirements|user stories|process mapping|uat"),
    "stakeholders": (0.6, r"stakeholders?|cross[- ]functional"),
    "sas/spss/stata": (0.6, r"sas|spss|stata"),
    "vba": (0.4, r"vba|macros?"),
    "alteryx": (0.6, r"alteryx"),
    "jira": (0.4, r"jira|confluence"),
```

Replace `TITLE_TIERS` with their tracks, first track at 1.0:

```python
TITLE_TIERS = [
    (1.0, r"data analyst|business analyst|business intelligence|\bbi\b|analytics|"
          r"new grad|university grad|college grad|early career|entry[- ]level|associate analyst"),
    (0.75, r"product analyst|operations analyst|financial analyst|fp&a|reporting|insights"),
    (0.5, r"analyst"),
]
TITLE_PENALTY = re.compile(r"\biii\b|\biv\b|scientist|phd|manager")
```

Fix the module docstring's "against an MS May 2025 grad" to describe the person.

In `jobscan/fit.py > VOCAB` add: `"Excel": ["excel", "spreadsheets?"]`, `"Tableau": ["tableau"]`,
`"Power BI": ["power bi", "powerbi"]`, `"Looker": ["looker"]`, `"Statistics": ["statistics", "statistical"]`,
`"A/B testing": ["a/b testing", "ab testing", "experimentation"]`,
`"Financial modeling": ["financial modeling", "financial models?"]`, `"Forecasting": ["forecasting"]`,
`"Google Analytics": ["google analytics", "ga4"]`, `"SAS": ["sas"]`, `"Alteryx": ["alteryx"]`,
`"VBA": ["vba"]`, and `"R": ["r"]` plus `"r": r"\bR\b"` in `CASE_SENSITIVE`. Fit reads the
person's side from `profile.json > skills_files`, so point that at `profile/facts.md`.

## 6. Searches

- `scan-config.json > tunables.workday_queries`: `["data analyst", "business analyst"]`, or
  their track titles. Each query costs one list call per 20 results, so keep it to two or three.
- `boards.amazon.queries` (if they want Amazon): `["business analyst", "data analyst"]`.
- `tunables.discovery_queries`, replacing the engineering ones:

```json
"site:job-boards.greenhouse.io data analyst OR business analyst -senior -lead",
"site:jobs.ashbyhq.com data analyst OR analytics -senior",
"site:jobs.lever.co business analyst OR data analyst -senior",
"site:job-boards.greenhouse.io \"analyst\" new grad OR entry level OR associate",
"site:myworkdayjobs.com \"data analyst\" OR \"business analyst\" entry level"
```

Workday hits from discovery are not auto-promoted; run them through
`python jobscan/board_from_url.py --in <file> --apply` after checking each one.

## 7. Resume variants and filenames

Map the two base resume files to their tracks, for example `startup.json` = data analyst and
`bigtech.json` = business or finance analyst, and change `apply_pack.pick_resume` to pick by
title track instead of by company. `resume-tailor/scripts/jd_tools.py` already tags analyst
files `DA`, `BA`, `BI`, `FA`, `PA`, `OA`, `MA`, `RA` and generic `AN`, and prefixes them with
the name in `profile.json`.

## 8. Example Workday boards

Found on 2026-12-01 with live analyst postings. They show the URL shapes; they are not a
recommendation. Check each is still live and fits the person before adding it.

| Company | Board URL |
|---|---|
| Centene | `https://centene.wd5.myworkdayjobs.com/Centene_External` |
| AIG | `https://aig.wd1.myworkdayjobs.com/aig` |
| PG&E | `https://pcg.wd1.myworkdayjobs.com/PCG_External_Careers` |
| OneDigital | `https://onedigital.wd504.myworkdayjobs.com/OneDigital` |
| Axos Bank | `https://axos.wd5.myworkdayjobs.com/Axos` |
| Workday | `https://workday.wd5.myworkdayjobs.com/Workday` |

## 9. Sample titles and the expected result

Add these as selftests next to the existing title checks.

| Keep | Drop |
|---|---|
| Data Analyst | Senior Data Analyst |
| Data Analyst I | Sr. Business Analyst |
| Data Analyst II (years check decides) | Lead Data Analyst |
| Business Analyst I - Healthcare Analytics | Data Analyst III |
| Associate Business Analyst | Manager, Business Intelligence |
| Business Intelligence Analyst | Security Analyst |
| BI Developer | SOC Analyst |
| Financial Analyst, FP&A | Cyber Threat Analyst |
| Analyst, Revenue Operations | Data Analyst Intern (unless they want internships) |
| Product Analyst (New Grad) | Software Engineer |
| Junior Data Analyst | Data Engineer |
| Operations Analyst | Data Scientist |
| Analytics Engineer | Lab Analyst |
| Supply Chain Analyst | Help Desk Analyst |
| Sales Operations Analyst | Quality Control Analyst |
| Entry Level Analyst | Director of Analytics |
| Analyst | Principal Business Analyst |

Data Engineer and Data Scientist drop because they are not analyst titles. Add
`"data engineer"` or `"data scientist"` to `TITLE_POSITIVE` only if the resume supports it.

After the edits: `python jobscan/selftests.py`, then `python jobscan/golden/verify.py`
(it will show a mismatch because the rules changed on purpose), then
`python jobscan/golden/verify.py --update` and the expected keep count in
`jobscan/tests/test_filters.py`.
