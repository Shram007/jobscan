#!/usr/bin/env python3
"""
jd_tools.py - helpers for the resume-tailor skill. Standard library only.

Three jobs:

  1. endpoint   Given a job posting URL, print the API URL to fetch instead.
                The bash sandbox has no network, so fetch that URL with
                web_fetch_exa in the session, save the payload, then use `text`.

  2. text       Given a saved API payload and the job URL, print clean JD text.

  3. name       Given company + role title, print the output filename stem,
                e.g. JaneDoe_Acme_DA (the prefix comes from profile.json > name)

Usage:
  python3 jd_tools.py endpoint --url <job-url>
  python3 jd_tools.py text --in payload.txt --url <job-url>
  python3 jd_tools.py name --company "Retell AI" --role "Software Engineer (New Grad)"
  python3 jd_tools.py --selftest
"""

import argparse
import html
import json
import re
import sys
import unicodedata

# --------------------------------------------------------------------------
# 1. URL -> fetchable API endpoint
# --------------------------------------------------------------------------

def endpoint_for(url: str):
    """Return (api_url, ats) for a posting URL, or (None, 'unknown')."""
    u = url.strip()

    m = re.search(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})", u, re.I)
    if m:
        return (f"https://api.ashbyhq.com/posting-api/job-board/{m.group(1)}", "ashby")

    m = re.search(r"(?:job-boards|boards)\.greenhouse\.io/([^/?#]+)/jobs/(\d+)", u, re.I)
    if m:
        return (
            f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}",
            "greenhouse",
        )

    m = re.search(r"jobs\.lever\.co/([^/?#]+)/([0-9a-f-]{36})", u, re.I)
    if m:
        return (f"https://api.lever.co/v0/postings/{m.group(1)}/{m.group(2)}", "lever")

    m = re.search(r"jobs\.smartrecruiters\.com/([^/?#]+)/(\d+)", u, re.I)
    if m:
        return (
            f"https://api.smartrecruiters.com/v1/companies/{m.group(1)}/postings/{m.group(2)}",
            "smartrecruiters",
        )

    # Workday: <tenant>.wd<N>.myworkdayjobs.com/[<locale>/]<site>/job/<loc>/<title>_<id>
    #      or  wd<N>.myworkdaysite.com/[<locale>/]recruiting/<tenant>/<site>/job/...
    # The job's JSON lives at https://<host>/wday/cxs/<tenant>/<site>/job/... (plain GET).
    m = re.search(r"https?://(([a-z0-9-]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?"
                  r"([^/?#]+)(/job/[^?#]+)", u)
    if m and m.group(3) != "wday":
        return (f"https://{m.group(1)}/wday/cxs/{m.group(2)}/{m.group(3)}{m.group(4)}", "workday")
    m = re.search(r"https?://(wd\d+\.myworkdaysite\.com)/(?:[a-z]{2}-[A-Z]{2}/)?recruiting/"
                  r"([^/?#]+)/([^/?#]+)(/job/[^?#]+)", u)
    if m:
        return (f"https://{m.group(1)}/wday/cxs/{m.group(2)}/{m.group(3)}{m.group(4)}", "workday")

    return (None, "unknown")


# --------------------------------------------------------------------------
# 2. payload -> clean JD text
# --------------------------------------------------------------------------

_BLOCK_END = re.compile(
    r"</(p|div|li|ul|ol|h[1-6]|tr|table|section|article|br)\s*>|<br\s*/?>", re.I
)


def html_to_text(raw: str) -> str:
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw)
    s = re.sub(r"(?i)<li[^>]*>", "\n- ", s)
    s = _BLOCK_END.sub("\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    s = s.replace(" ", " ").replace("​", "")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r" +([.,;:!?)])", r"\1", s)
    s = re.sub(r"([(]) +", r"\1", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s)
    lines = [ln.strip() for ln in s.splitlines()]
    out = []
    for ln in lines:
        if not ln and out and (not out[-1] or out[-1].startswith("- ")):
            continue
        if ln.startswith("- ") and out and not out[-1]:
            out.pop()
        out.append(ln)
    return "\n".join(out).strip()


def _job_id(url: str):
    m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", url, re.I)
    if m:
        return m.group(1)
    m = re.search(r"/jobs?/(\d+)", url)
    return m.group(1) if m else None


def extract_text(payload: str, url: str = "") -> dict:
    """Pull {title, location, text} out of an ATS payload.

    Tolerant of the Exa wrapper (a markdown header before the JSON body) and of
    board payloads that contain many jobs, in which case the job id in the URL
    selects the right one.
    """
    start = payload.find("{")
    body = payload[start:] if start > -1 else payload

    data = None
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        # Truncated or wrapped. Fall back to treating the whole thing as HTML.
        return {"title": "", "location": "", "text": html_to_text(payload), "parsed": "fallback"}

    # A multi-job board payload: pick the one the URL points at.
    if isinstance(data, dict) and "jobs" in data and isinstance(data["jobs"], list):
        jid = _job_id(url)
        chosen = None
        if jid:
            for j in data["jobs"]:
                if str(j.get("id", "")).lower() == jid.lower() or jid in str(j.get("jobUrl", "")):
                    chosen = j
                    break
        if chosen is None:
            return {"title": "", "location": "", "text": "", "parsed": "job-not-found-in-board"}
        data = chosen

    if isinstance(data, list):
        jid = _job_id(url)
        data = next((j for j in data if jid and jid in json.dumps(j)), data[0] if data else {})

    # Workday detail payload: everything sits under jobPostingInfo.
    if isinstance(data, dict) and isinstance(data.get("jobPostingInfo"), dict):
        data = data["jobPostingInfo"]

    title = data.get("title") or data.get("text") or ""
    loc = data.get("location")
    if isinstance(loc, dict):
        loc = loc.get("name") or loc.get("city") or ""
    if not loc:
        cat = data.get("categories") or {}
        loc = cat.get("location", "") if isinstance(cat, dict) else ""
    loc = loc or ""

    desc = ""
    for key in ("descriptionHtml", "descriptionPlain", "content", "description",
                "jobAd", "jobDescription"):
        v = data.get(key)
        if isinstance(v, str) and v.strip():
            desc = v
            break
        if isinstance(v, dict):
            desc = json.dumps(v)
            break

    # Lever splits the body across description + lists; always append the lists,
    # because that is where the qualifications (and the YOE line) live.
    if isinstance(data.get("lists"), list) and data["lists"]:
        parts = [desc or data.get("description", "")]
        for blk in data["lists"]:
            parts.append(f"<p>{blk.get('text','')}</p>{blk.get('content','')}")
        desc = "".join(parts)

    return {
        "title": title,
        "location": loc,
        "text": html_to_text(desc),
        "parsed": "json",
    }


# --------------------------------------------------------------------------
# 3. output filename
# --------------------------------------------------------------------------

ROLE_ABBREV = [
    # Analyst tracks first, so "Data Analyst" never falls through to a generic tag.
    (r"business\s*intelligence|\bbi\b", "BI"),
    (r"analytics\s*engineer", "AE"),
    (r"data\s*analy(st|tics)", "DA"),
    (r"business\s*(systems\s*)?analyst", "BA"),
    (r"financial\s*analyst|\bfp\s*&\s*a\b|\bfp&a\b", "FA"),
    (r"product\s*analyst", "PA"),
    (r"operations\s*analyst|ops\s*analyst", "OA"),
    (r"(marketing|growth)\s*analyst", "MA"),
    (r"(risk|credit)\s*analyst", "RA"),
    (r"forward\s*deployed", "FDE"),
    (r"found(ing|er)", "FND"),
    (r"machine\s*learning|\bml\b", "MLE"),
    (r"research\s*scientist", "RS"),
    (r"data\s*scientist", "DS"),
    (r"applied\s*ai", "AAI"),
    (r"\bai\b|\bllm\b|generative", "AI"),
    (r"full[\s-]*stack", "FS"),
    (r"front[\s-]*end", "FE"),
    (r"back[\s-]*end", "BE"),
    (r"platform", "PLT"),
    (r"infrastructure|\binfra\b", "INF"),
    (r"member\s*of\s*technical\s*staff", "MTS"),
    (r"solutions?\s*engineer", "SE"),
    (r"product\s*engineer", "PE"),
    (r"software\s*(development\s*)?engineer|\bswe\b|\bsde\b", "SWE"),
]

# Only used when nothing in ROLE_ABBREV matched at all.
GENERIC_FALLBACK = [(r"analyst", "AN"), (r"engineer", "ENG"), (r"scientist", "SCI"),
                    (r"developer", "DEV")]

NEW_GRAD = re.compile(r"new\s*grad|college\s*grad|recent\s*graduate|university\s*grad", re.I)


def ascii_squash(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = s.encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Za-z0-9]", "", s)


def role_abbrev(role: str) -> str:
    r = role.lower()
    parts = []
    for pat, ab in ROLE_ABBREV:
        if re.search(pat, r):
            parts.append(ab)
        if len(parts) == 2:
            break
    if not parts:
        for pat, ab in GENERIC_FALLBACK:
            if re.search(pat, r):
                parts = [ab]
                break
    if not parts:
        parts = ["SWE"]
    stem = "-".join(parts)
    if NEW_GRAD.search(role):
        stem += "-NG"
    return stem


def file_prefix() -> str:
    """The candidate's file prefix from profile.json (via jobscan/candidate.py),
    so files made here match what the dashboard links. "YourName" until set up."""
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.join(here, "..", "..", "jobscan"))
    try:
        import candidate
        prefix = candidate.file_prefix()
        return "YourName" if prefix == "Candidate" else prefix
    except Exception:  # noqa: BLE001  a missing or broken profile must not stop a tailor
        return "YourName"


def filename_stem(company: str, role: str, prefix: str = None) -> str:
    return f"{prefix or file_prefix()}_{ascii_squash(company)}_{role_abbrev(role)}"


# --------------------------------------------------------------------------

def selftest():
    checks = []

    def eq(got, want, label):
        checks.append((got == want, label, got, want))

    eq(endpoint_for("https://jobs.ashbyhq.com/retell-ai/ea775189-0496-43d8-a386-df8148265463")[0],
       "https://api.ashbyhq.com/posting-api/job-board/retell-ai", "ashby endpoint")
    eq(endpoint_for("https://job-boards.greenhouse.io/blend/jobs/6141420004")[0],
       "https://boards-api.greenhouse.io/v1/boards/blend/jobs/6141420004", "greenhouse endpoint")
    eq(endpoint_for("https://jobs.lever.co/jobgether/87c9e999-ba8c-47c0-9047-1db91f3cdabd")[0],
       "https://api.lever.co/v0/postings/jobgether/87c9e999-ba8c-47c0-9047-1db91f3cdabd",
       "lever endpoint")
    eq(endpoint_for("https://www.workatastartup.com/jobs/89771")[1], "unknown", "unknown ats")
    eq(endpoint_for("https://acme.wd5.myworkdayjobs.com/en-US/Acme_Ext/job/Remote-USA/Data-Analyst_R12?src=x")[0],
       "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/Acme_Ext/job/Remote-USA/Data-Analyst_R12",
       "workday endpoint")
    eq(endpoint_for("https://wd3.myworkdaysite.com/recruiting/bigbank/Careers/job/NY/BA_JR9")[0],
       "https://wd3.myworkdaysite.com/wday/cxs/bigbank/Careers/job/NY/BA_JR9", "workday site endpoint")
    eq(endpoint_for("https://acme.wd5.myworkdayjobs.com/Acme_Ext")[1], "unknown", "workday board is not a job")

    eq(filename_stem("Retell AI", "Software Engineer (New Grad)", "YourName"),
       "YourName_RetellAI_SWE-NG", "new grad filename")
    eq(filename_stem("Match Group", "Founding Full Stack Engineer, AI Incubation", "YourName"),
       "YourName_MatchGroup_FND-AI", "founding filename")
    eq(filename_stem("Figure", "Helix AI Engineer, Training Performance", "YourName"),
       "YourName_Figure_AI", "ai filename")
    eq(filename_stem("Sixtyfour", "Software Engineer - Full-Stack", "YourName"),
       "YourName_Sixtyfour_FS-SWE", "fullstack filename")
    eq(filename_stem("pear-vc", "Member of Technical Staff, AI Agents", "YourName"),
       "YourName_pearvc_AI-MTS", "mts filename")
    eq(role_abbrev("Data Analyst I"), "DA", "data analyst")
    eq(role_abbrev("Business Intelligence Analyst"), "BI", "bi analyst")
    eq(role_abbrev("Business Analyst, Healthcare Analytics"), "BA", "business analyst")
    eq(role_abbrev("Financial Analyst, FP&A"), "FA", "fp&a")
    eq(role_abbrev("Associate Analyst"), "AN", "generic analyst")
    eq(role_abbrev("Data Analyst (New Grad)"), "DA-NG", "analyst new grad")

    eq(html_to_text("<p>Hello</p><ul><li>One</li><li>Two</li></ul>"),
       "Hello\n- One\n- Two", "html to text")
    eq(html_to_text("<p>A&amp;B</p>"), "A&B", "entity unescape")

    board = json.dumps({"jobs": [
        {"id": "ea775189-0496-43d8-a386-df8148265463", "title": "Software Engineer (New Grad)",
         "location": "SF Bay Area", "descriptionHtml": "<p>Build <b>things</b>.</p>"},
        {"id": "0000", "title": "Other", "descriptionHtml": "<p>No.</p>"},
    ]})
    got = extract_text(board, "https://jobs.ashbyhq.com/retell-ai/ea775189-0496-43d8-a386-df8148265463")
    eq(got["title"], "Software Engineer (New Grad)", "board job select title")
    eq(got["text"], "Build things.", "board job select text")

    wrapped = "# retell-ai\nURL: https://api.ashbyhq.com/x\n\n" + board
    eq(extract_text(wrapped, "https://jobs.ashbyhq.com/retell-ai/ea775189-0496-43d8-a386-df8148265463")["title"],
       "Software Engineer (New Grad)", "exa wrapper tolerated")

    lever = json.dumps({"text": "Founding Engineer", "categories": {"location": "SF"},
                        "description": "<p>Intro.</p>",
                        "lists": [{"text": "Requirements", "content": "<li>3 years</li>"}]})
    got = extract_text(lever, "https://jobs.lever.co/x/11111111-1111-1111-1111-111111111111")
    eq("Requirements" in got["text"] and "3 years" in got["text"], True, "lever lists merged")

    wd = json.dumps({"jobPostingInfo": {"title": "Data Analyst", "location": "Remote USA",
                                        "jobDescription": "<p>SQL, Tableau, 0-2 years.</p>"}})
    got = extract_text(wd, "https://acme.wd5.myworkdayjobs.com/Acme_Ext/job/Remote-USA/Data-Analyst_R12")
    eq((got["title"], got["location"], got["text"]), ("Data Analyst", "Remote USA", "SQL, Tableau, 0-2 years."),
       "workday detail")

    failed = [c for c in checks if not c[0]]
    for ok, label, got_v, want_v in checks:
        if not ok:
            print(f"FAIL {label}: got {got_v!r} want {want_v!r}")
    print(f"SELFTEST {'PASSED' if not failed else 'FAILED'} ({len(checks) - len(failed)}/{len(checks)})")
    return 0 if not failed else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", choices=["endpoint", "text", "name"])
    ap.add_argument("--url", default="")
    ap.add_argument("--in", dest="infile")
    ap.add_argument("--company", default="")
    ap.add_argument("--role", default="")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    if a.selftest:
        sys.exit(selftest())

    if a.cmd == "endpoint":
        api, ats = endpoint_for(a.url)
        print(json.dumps({"api": api, "ats": ats}, indent=2))
    elif a.cmd == "text":
        raw = open(a.infile, encoding="utf-8", errors="replace").read()
        out = extract_text(raw, a.url)
        print(json.dumps(out, indent=2)[:200] if False else
              f"# {out['title']}\n# {out['location']}\n# parsed={out['parsed']}\n\n{out['text']}")
    elif a.cmd == "name":
        print(filename_stem(a.company, a.role))
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
