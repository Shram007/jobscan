#!/usr/bin/env python3
"""
ATS board parsers for the job scan. Offline: operates on SAVED payload files.

The bash sandbox has no outbound network, so nothing here fetches. The scan
fetches with web_fetch_exa, which writes oversized responses to a tool-result
overflow file under the read-only .claude/projects mount, and this script
parses that file. Every parser is truncation-tolerant, because the big boards
(Databricks ~700K chars, ExcludedCo ~280K, Whoop ~2.3M) routinely exceed the
fetch cap.

Emits the normalized record shape consumed by filters.py:
  {title, company, location, url, postedDate, source, referral, text, sponsorship}

CLI:
  python parse_board.py --ats greenhouse --company "Glean" --in raw.txt --out jobs.json
  python parse_board.py --ats ashby   --company "Whoop"  --in raw.txt --out jobs.json --referral
  python parse_board.py --ats lever   --company "Zoox"   --in raw.txt --out jobs.json
  python parse_board.py --ats smartrecruiters --company "SanDisk" --in raw.txt --out jobs.json --referral
  python parse_board.py --ats simplify --in listings.json --out jobs.json
  python parse_board.py --ats amazon   --in raw.json --out jobs.json --referral
  python parse_board.py --ats intuit   --in intuit_board.json --out jobs.json   (from intuit_twopass.py --fetch)
  python parse_board.py --ats workday  --in workday_acme_Ext.json --out jobs.json (from workday_twopass.py --fetch)
  python parse_board.py --selftest

Add --freshness board-freshness.log to append a freshness line.
"""

import argparse
import html as _html
import json
import os
import re
import sys
from datetime import datetime, timezone

SOURCE_NAMES = {
    "greenhouse": "Greenhouse",
    "ashby": "Ashby",
    "lever": "Lever",
    "smartrecruiters": "SmartRecruiters",
    "simplify": "Simplify",
    "amazon": "Amazon API",
    "intuit": "Intuit Careers",
    "workday": "Workday",
}


# --------------------------------------------------------------------------
# Date helpers
# --------------------------------------------------------------------------

def iso_day(value):
    """Coerce anything a board hands us into YYYY-MM-DD, or None."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        # Lever uses ms, Simplify uses seconds. Discriminate by magnitude.
        ts = float(value)
        if ts > 1e11:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        except (ValueError, OSError, OverflowError):
            return None
    s = str(value).strip()
    if not s:
        return None
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return s[:10]
    if re.match(r"^\d{9,}$", s):
        return iso_day(int(s))
    for fmt in ("%B %d, %Y", "%b %d, %Y", "%m/%d/%Y", "%d %B %Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _strip_html(markup):
    """HTML to plain text, tolerant of multiply-escaped input.

    Greenhouse's ?content=true returns DOUBLE-escaped markup: the payload holds
    "&lt;h3&gt;", which decodes to "&lt;h3&gt;", which is an escaped "<h3>".
    The previous implementation stripped tags BEFORE unescaping, so the tags
    were still entity-encoded at strip time and survived verbatim into the
    output. Keyword scans then had to match across literal "<p>" boundaries and
    silently missed. Unescape to a fixed point first, then strip.
    """
    if not markup:
        return ""
    txt = markup
    # Decode entities repeatedly until stable. Bounded so a pathological input
    # cannot spin. Two passes covers Greenhouse; the third is slack.
    for _ in range(3):
        prev = txt
        txt = txt.replace("\\u003c", "<").replace("\\u003e", ">")
        txt = txt.replace("\\u0026", "&")
        txt = _html.unescape(txt)
        if txt == prev:
            break
    txt = re.sub(r"<script.*?</script>", " ", txt, flags=re.S | re.I)
    txt = re.sub(r"<style.*?</style>", " ", txt, flags=re.S | re.I)
    txt = re.sub(r"<[^>]+>", " ", txt)
    return re.sub(r"\s+", " ", txt).strip()


TEXT_STARVED_THRESHOLD = 90.0


def empty_text_stats(jobs):
    """Return (empty_count, percent_empty) for a parsed record list."""
    if not jobs:
        return 0, 0.0
    empty = sum(1 for j in jobs if not (j.get("text") or "").strip())
    return empty, 100.0 * empty / len(jobs)


def is_text_starved(jobs, threshold=TEXT_STARVED_THRESHOLD):
    """True when so few records carry text that the text-based filters are dead.

    filters.screen() reads job['text'] for work_auth_reject, ncg_gate and
    seniority_reject. If text is empty those stages silently pass everything.
    The 2026-08-16 audit found 1865/1865 Greenhouse records with empty text,
    because the Greenhouse list endpoint omits descriptions unless you pass
    ?content=true. Three filter stages had been no-ops across 14 boards.
    """
    if not jobs:
        return False
    _, pct = empty_text_stats(jobs)
    return pct >= threshold


def _load(path):
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _try_json(raw):
    """Parse JSON, tolerating a payload embedded in surrounding markdown."""
    try:
        return json.loads(raw)
    except ValueError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        i = raw.find(opener)
        j = raw.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(raw[i:j + 1])
            except ValueError:
                continue
    return None


def _field(chunk, key):
    m = re.search(r'"%s"\s*:\s*"((?:[^"\\]|\\.)*)"' % re.escape(key), chunk)
    if not m:
        return ""
    try:
        return json.loads('"' + m.group(1) + '"')
    except ValueError:
        return m.group(1)


def _all_fields(chunk, key):
    """Like _field(), but returns every occurrence, not just the first.

    Needed for Lever's `lists` array, where each {text, content} item repeats
    the "content" key -- a single _field() call would only recover the first
    requirements/qualifications block and silently drop the rest.
    """
    out = []
    for m in re.finditer(r'"%s"\s*:\s*"((?:[^"\\]|\\.)*)"' % re.escape(key), chunk):
        try:
            out.append(json.loads('"' + m.group(1) + '"'))
        except ValueError:
            out.append(m.group(1))
    return out


def _text_from_region(region, *keys):
    """Best-effort description recovery from a reconstructed (truncated) region.

    The regex fallbacks used to hardcode text:"" , which silently disabled
    work_auth_reject, ncg_gate and seniority_reject for every record on any
    board large enough to truncate. Recovering a partial description is
    strictly better: those three stages only ever reject on a positive match,
    so partial text can only add rejects, never add false keeps.

    Tries each key in order. Falls back to an unterminated-string grab, because
    a truncated payload frequently cuts mid-description and _field() requires
    the closing quote.
    """
    for key in keys:
        val = _field(region, key)
        if val:
            return _strip_html(val)
    # Truncated tail: take everything after the opening quote of the first key
    # that appears at all, and let _strip_html clean up the debris.
    for key in keys:
        m = re.search(r'"%s"\s*:\s*"' % re.escape(key), region)
        if m:
            tail = region[m.end():]
            # Stop at the first unescaped quote if there is one, else take all.
            q = re.search(r'(?<!\\)"', tail)
            chunk = tail[:q.start()] if q else tail
            if len(chunk) >= 40:
                try:
                    chunk = json.loads('"' + chunk.replace('\\', '\\\\') + '"')
                except ValueError:
                    pass
                return _strip_html(chunk)
    return ""


def _job_regions(raw, anchor_key):
    """Reconstruct per-job text regions around an anchor key.

    Needed because a truncated payload cannot be JSON-parsed, and because the
    anchor key is not always first in the object: Greenhouse puts "title"
    before "absolute_url", Lever puts "text" before "hostedUrl". Splitting only
    forward from the anchor loses those. Objects are separated by '},{', so the
    tail of the previous piece plus the head of the current one is exactly one
    job. Tolerates whitespace after the colon, which json.dumps emits and the
    live APIs do not.

    Yields (anchor_value, region_text).
    """
    pieces = re.split(r'"%s"\s*:\s*' % re.escape(anchor_key), raw)
    for i in range(1, len(pieces)):
        head = pieces[i]
        m = re.match(r'"((?:[^"\\]|\\.)*)"', head)
        if not m:
            continue
        value = m.group(1).replace("\\/", "/")
        after = head.split("},{")[0][:6000]
        before = pieces[i - 1].split("},{")[-1][-6000:]
        yield value, before + " " + after


# --------------------------------------------------------------------------
# Greenhouse
# --------------------------------------------------------------------------

def parse_greenhouse(raw, company):
    """data.jobs[]. Date field is first_published, NEVER updated_at.

    updated_at is a bulk-refresh timestamp shared board-wide (all of Arize read
    2026-06-10, all of Databricks 2026-04-09), so filtering on it silently
    discards genuinely new postings.
    """
    jobs, total = [], None
    data = _try_json(raw)
    if isinstance(data, dict) and isinstance(data.get("jobs"), list):
        total = (data.get("meta") or {}).get("total")
        for j in data["jobs"]:
            jobs.append({
                "title": j.get("title", ""),
                "company": company,
                "location": (j.get("location") or {}).get("name", ""),
                "url": j.get("absolute_url", ""),
                "postedDate": iso_day(j.get("first_published")),
                "source": "Greenhouse",
                "text": _strip_html(j.get("content", "")),
            })
        return jobs, total, "json"

    # Truncation-tolerant fallback.
    m = re.search(r'"meta"\s*:\s*\{\s*"total"\s*:\s*(\d+)', raw)
    if m:
        total = int(m.group(1))
    for url, region in _job_regions(raw, "absolute_url"):
        title = _field(region, "title")
        if not title:
            continue  # truncated tail record, not a real posting
        loc = ""
        lm = re.search(r'"location"\s*:\s*\{\s*"name"\s*:\s*"([^"]*)"', region)
        if lm:
            loc = lm.group(1)
        jobs.append({
            "title": title,
            "company": company,
            "location": loc,
            "url": url,
            "postedDate": iso_day(_field(region, "first_published")),
            "source": "Greenhouse",
            "text": _text_from_region(region, "content"),
        })
    return jobs, total, "regex"


# --------------------------------------------------------------------------
# Ashby
# --------------------------------------------------------------------------

def parse_ashby(raw, company, referral=False):
    """data.jobs[] with descriptionHtml inlined, which is why payloads are huge.

    Regex fallback anchors on "jobUrl". A bare ashbyhq.com/<slug>/ pattern
    matches TWICE per job because jobUrl and applyUrl both contain it.
    """
    jobs, total = [], None
    data = _try_json(raw)
    if isinstance(data, dict) and isinstance(data.get("jobs"), list):
        total = len(data["jobs"])
        for j in data["jobs"]:
            locs = [j.get("location") or ""]
            for sl in (j.get("secondaryLocations") or []):
                if isinstance(sl, dict):
                    locs.append(sl.get("location") or "")
                else:
                    locs.append(str(sl))
            jobs.append({
                "title": j.get("title", ""),
                "company": company,
                "location": " / ".join([x for x in locs if x]),
                "url": j.get("jobUrl", ""),
                "postedDate": iso_day(j.get("publishedAt")),
                "source": "Ashby",
                "referral": referral,
                "text": _strip_html(j.get("descriptionHtml") or j.get("descriptionPlain") or ""),
            })
        return jobs, total, "json"

    # Fallback: key order is stable (id, title, department, team,
    # employmentType, location, secondaryLocations, publishedAt, isListed,
    # isRemote, address, jobUrl, applyUrl).
    for url, region in _job_regions(raw, "jobUrl"):
        title = _field(region, "title")
        if not title:
            continue  # truncated tail record
        jobs.append({
            "title": title,
            "company": company,
            "location": _field(region, "location"),
            "url": url,
            "postedDate": iso_day(_field(region, "publishedAt")),
            "source": "Ashby",
            "referral": referral,
            "text": _text_from_region(region, "descriptionHtml", "descriptionPlain"),
        })
    total = total or len(jobs)
    return jobs, total, "regex"


# --------------------------------------------------------------------------
# Lever
# --------------------------------------------------------------------------

def parse_lever(raw, company, board_slug=""):
    """Top-level array. createdAt is a MILLISECOND epoch.

    Lever sorts postings ALPHABETICALLY BY TITLE, so an unparameterized fetch
    truncating at the 1M-char cap lands mid-alphabet and silently destroys
    every 'Software Engineer *' entry while still looking successful. ALWAYS
    paginate with skip/limit and concatenate the chunks before parsing.
    """
    jobs = []
    data = _try_json(raw)
    slug = (board_slug or "").lower()

    def company_for(j):
        if slug == "aifund":
            return (j.get("categories") or {}).get("team") or "AI Fund"
        if slug == "jobgether":
            body = j.get("descriptionPlain") or ""
            m = re.search(r"(?:on behalf of|our client,?)\s+([A-Z][\w&.\- ]{2,40})", body)
            if m:
                return m.group(1).strip()
            return "Undisclosed (via Jobgether)"
        return company

    if isinstance(data, list):
        for j in data:
            if not isinstance(j, dict):
                continue
            cats = j.get("categories") or {}
            locs = [cats.get("location") or ""] + list(cats.get("allLocations") or [])
            list_text = "\n\n".join(
                _strip_html(item.get("content", ""))
                for item in (j.get("lists") or [])
                if isinstance(item, dict) and item.get("content")
            )
            body = "\n\n".join(filter(None, [j.get("descriptionPlain"),
                                             list_text,
                                             j.get("additionalPlain")]))
            jobs.append({
                "title": j.get("text", ""),
                "company": company_for(j),
                "location": " / ".join([x for x in locs if x]),
                "url": j.get("hostedUrl", ""),
                "postedDate": iso_day(j.get("createdAt")),
                "source": "Lever",
                "text": body,
            })
        return jobs, len(jobs), "json"

    # Fallback. In Lever, "text" and "createdAt" PRECEDE "hostedUrl", so the
    # region reconstruction (which looks behind the anchor too) is required.
    for url, region in _job_regions(raw, "hostedUrl"):
        title = _field(region, "text")
        if not title:
            continue  # truncated tail record
        created = re.search(r'"createdAt"\s*:\s*(\d+)', region)
        jobs.append({
            "title": title,
            "company": company,
            "location": _field(region, "location"),
            "url": url,
            "postedDate": iso_day(int(created.group(1))) if created else None,
            "source": "Lever",
            "text": "\n\n".join(filter(None, [
                _text_from_region(region, "descriptionPlain", "description"),
                "\n\n".join(_strip_html(c) for c in _all_fields(region, "content") if c),
                _text_from_region(region, "additionalPlain"),
            ])),
        })
    return jobs, len(jobs), "regex"


# --------------------------------------------------------------------------
# SmartRecruiters
# --------------------------------------------------------------------------

def _sr_sections_text(sections):
    """Concatenate the jobAd section bodies from a /postings/{id} detail object.

    A SmartRecruiters posting detail carries jobAd.sections.{companyDescription,
    jobDescription, qualifications, additionalInformation}.text, each a small
    HTML fragment. The list endpoint carries none of this, which is why the
    two-pass (sr_twopass.py) fetches details before parsing.
    """
    if not isinstance(sections, dict):
        return ""
    parts = []
    for key in ("companyDescription", "jobDescription",
                "qualifications", "additionalInformation"):
        sec = sections.get(key) or {}
        body = sec.get("text") if isinstance(sec, dict) else ""
        if body:
            parts.append(_strip_html(body))
    return "\n\n".join(parts)


def parse_smartrecruiters(raw, company, referral=False):
    """content[]. Carries a free experienceLevel.id for seniority filtering.

    Two shapes are accepted:
      - LIST shape (from /companies/<id>/postings): no body text; text="".
      - DETAIL shape (from sr_twopass --wrap of /postings/<id> objects): each
        item carries jobAd.sections, so full text flows and work-auth / ncg /
        seniority screening runs like any other board.
    """
    jobs = []
    data = _try_json(raw)
    if not isinstance(data, dict):
        return jobs, None, "empty"
    total = data.get("totalFound")
    for j in data.get("content") or []:
        loc = j.get("location") or {}
        full = loc.get("fullLocation") or ", ".join(
            [x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x])
        level = ((j.get("experienceLevel") or {}).get("id") or "").lower()
        ad = j.get("jobAd") or {}
        text = _sr_sections_text(ad.get("sections")) if isinstance(ad, dict) else ""
        if not text:
            text = j.get("text") or ""
        jobs.append({
            "title": j.get("name", ""),
            "company": company,
            "location": full,
            "url": "https://jobs.smartrecruiters.com/%s/%s" % (company.replace(" ", ""), j.get("id")),
            "postedDate": iso_day(j.get("releasedDate")),
            "source": "SmartRecruiters",
            "referral": referral,
            "experienceLevel": level,
            "country": (loc.get("country") or "").lower(),
            # LIST shape has no body text (work_auth/ncg/seniority are no-ops
            # then, mitigated only by experienceLevel). DETAIL shape via
            # sr_twopass carries jobAd.sections and lifts that gap.
            "text": text,
        })
    return jobs, total, "json"


# --------------------------------------------------------------------------
# SimplifyJobs
# --------------------------------------------------------------------------

def parse_simplify(raw):
    """New-Grad-Positions listings.json. date_posted is a UNIX epoch in SECONDS.

    Carries an explicit sponsorship field, which filters.py hard-rejects on.
    Volume is seasonal (new-grad cycle peaks Aug-Mar); a thin mid-summer result
    is expected, not a failure.
    """
    jobs = []
    data = _try_json(raw)
    if isinstance(data, dict):
        data = data.get("listings") or data.get("jobs") or []
    if not isinstance(data, list):
        return jobs, None, "empty"
    kept_categories = {"software", "ai/ml/data"}
    for j in data:
        if not isinstance(j, dict):
            continue
        if not (j.get("active") and j.get("is_visible", True)):
            continue
        if (j.get("category") or "").strip().lower() not in kept_categories:
            continue
        locs = j.get("locations") or []
        jobs.append({
            "title": j.get("title", ""),
            "company": j.get("company_name", ""),
            "location": " / ".join(locs) if isinstance(locs, list) else str(locs),
            "url": j.get("url", ""),
            "postedDate": iso_day(j.get("date_posted")),
            "source": "Simplify",
            "sponsorship": j.get("sponsorship") or "",
            "degrees": ", ".join(j.get("degrees") or []) if isinstance(j.get("degrees"), list) else (j.get("degrees") or ""),
            "text": ", ".join(j.get("degrees") or []) if isinstance(j.get("degrees"), list) else "",
        })
    return jobs, len(data), "json"


# --------------------------------------------------------------------------
# Amazon
# --------------------------------------------------------------------------

def parse_amazon(raw, referral=True):
    """search.json. country=USA works; country_region does NOT (leaks GB)."""
    jobs = []
    data = _try_json(raw)
    if not isinstance(data, dict):
        return jobs, None, "empty"
    for j in data.get("jobs") or []:
        jobs.append({
            "title": j.get("title", ""),
            "company": "Amazon",
            "location": j.get("location") or j.get("normalized_location") or "",
            "url": "https://www.amazon.jobs" + (j.get("job_path") or ""),
            "postedDate": iso_day(j.get("posted_date")),
            "source": "Amazon API",
            "referral": referral,
            "text": " ".join(filter(None, [j.get("description"),
                                           j.get("basic_qualifications"),
                                           j.get("preferred_qualifications")])),
        })
    return jobs, data.get("hits"), "json"


def parse_intuit(raw, referral=True):
    """Board payload written by intuit_twopass.py --fetch.

    {"totalFound": N, "results": [{url, title, location, datePosted,
    description}]}. The description is the JSON-LD HTML from the job page, so
    work-auth, ncg-gate and seniority all run on full text.
    """
    jobs = []
    data = _try_json(raw)
    if not isinstance(data, dict):
        return jobs, None, "empty"
    for j in data.get("results") or []:
        jobs.append({
            "title": j.get("title", ""),
            "company": "Intuit",
            "location": j.get("location") or "",
            "url": j.get("url", ""),
            "postedDate": iso_day(j.get("datePosted")),
            "source": "Intuit Careers",
            "referral": referral,
            "text": _strip_html(j.get("description") or ""),
        })
    return jobs, data.get("totalFound"), "json"


def parse_workday(raw, company="", referral=False):
    """Board payload written by workday_twopass.py --fetch.

    {"totalFound": N, "company": "...", "board": "tenant/site", "results":
    [{url, title, company, location, datePosted, description}]}. The
    description is the full posting HTML from pass 2, so work-auth, the
    new-grad gate and seniority all run on full text.
    """
    jobs = []
    data = _try_json(raw)
    if not isinstance(data, dict):
        return jobs, None, "empty"
    for j in data.get("results") or []:
        jobs.append({
            "title": j.get("title", ""),
            "company": company or j.get("company") or data.get("company") or "",
            "location": j.get("location") or "",
            "url": j.get("url", ""),
            "postedDate": iso_day(j.get("datePosted")),
            "source": "Workday",
            "referral": referral,
            "text": _strip_html(j.get("description") or ""),
        })
    return jobs, data.get("totalFound"), "json"


# --------------------------------------------------------------------------
# Driver
# --------------------------------------------------------------------------

PARSERS = {
    "greenhouse": lambda raw, a: parse_greenhouse(raw, a.company),
    "ashby": lambda raw, a: parse_ashby(raw, a.company, a.referral),
    "lever": lambda raw, a: parse_lever(raw, a.company, a.slug),
    "smartrecruiters": lambda raw, a: parse_smartrecruiters(raw, a.company, a.referral),
    "simplify": lambda raw, a: parse_simplify(raw),
    "amazon": lambda raw, a: parse_amazon(raw, a.referral),
    "intuit": lambda raw, a: parse_intuit(raw, True),
    "workday": lambda raw, a: parse_workday(raw, a.company, a.referral),
}


def freshness_line(ats, board, jobs, total, mode):
    dates = sorted([j["postedDate"] for j in jobs if j.get("postedDate")])
    newest = dates[-1] if dates else "not-logged"
    count = str(len(jobs))
    if total and len(jobs) < int(total):
        count = "%d (truncated of %s)" % (len(jobs), total)
    elif total:
        count = str(total)
    today = datetime.now().strftime("%Y-%m-%d")
    # TD-09: always emit {ats}:{slug} prefix so the 3-consecutive-runs
    # zombie check can group entries correctly across runs. Earlier runs
    # wrote bare board names; this normalizes to the prefixed form always.
    # The slug is already the board identifier; ats is the ATS type string.
    slug = board if ":" in board else "%s:%s" % (ats, board)
    return "%s | %s | %s | %s" % (today, slug, count, newest)


def main():
    p = argparse.ArgumentParser(description="Offline ATS board parsers")
    p.add_argument("--ats", choices=sorted(PARSERS))
    p.add_argument("--in", dest="infile", help="saved payload file")
    p.add_argument("--company", default="", help="display company name")
    p.add_argument("--slug", default="", help="board slug (lever: AIFund/jobgether change behavior)")
    p.add_argument("--out", help="write normalized jobs JSON here")
    p.add_argument("--referral", action="store_true", help="mark records referral: true")
    p.add_argument("--freshness", help="append a freshness line to this log")
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args()

    if args.selftest:
        return _selftest()
    if not args.ats or not args.infile:
        p.error("--ats and --in are required unless --selftest")

    raw = _load(args.infile)
    jobs, total, mode = PARSERS[args.ats](raw, args)
    if args.referral:
        for j in jobs:
            j["referral"] = True

    board = args.slug or args.company or args.ats
    line = freshness_line(args.ats, board, jobs, total, mode)
    if args.freshness:
        need_nl = False
        if os.path.exists(args.freshness) and os.path.getsize(args.freshness) > 0:
            with open(args.freshness, "rb") as fh:
                fh.seek(-1, os.SEEK_END)
                need_nl = fh.read(1) != b"\n"
        with open(args.freshness, "a", encoding="utf-8") as fh:
            if need_nl:
                fh.write("\n")
            fh.write(line + "\n")

    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(jobs, fh, indent=2, ensure_ascii=False)

    print("parsed %d records via %s | total=%s" % (len(jobs), mode, total))
    print("freshness: " + line)
    if total and len(jobs) < int(total):
        print("WARNING: parsed %d of %s. Payload was truncated. For Lever this "
              "means the alphabetical tail is MISSING; re-fetch with skip/limit."
              % (len(jobs), total))

    empty, pct = empty_text_stats(jobs)
    if jobs:
        print("text coverage: %d/%d records have text (%.0f%% empty)"
              % (len(jobs) - empty, len(jobs), pct))
    if is_text_starved(jobs):
        print("WARNING: %.0f%% of records have EMPTY text. filters.py reads "
              "job['text'] for work-auth, ncg-gate and seniority, so all three "
              "stages are NO-OPS on this board. Greenhouse needs "
              "'?content=true' on the jobs endpoint; other boards this usually "
              "means the payload truncated into a fallback path. Treat this as "
              "a FETCH FAILURE, not a partial success." % pct)
    return 0


def _selftest():
    fails = []
    ran = [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    check("epoch seconds", iso_day(1786320000), "2026-08-10")
    check("epoch ms", iso_day(1786320000000), "2026-08-10")
    check("iso", iso_day("2026-08-07T12:00:00Z"), "2026-08-07")
    check("amazon date", iso_day("July 28, 2026"), "2026-07-28")
    check("empty", iso_day(""), None)

    gh = json.dumps({"jobs": [{"title": "Software Engineer", "absolute_url": "https://x/1",
                               "location": {"name": "Remote - US"},
                               "first_published": "2026-08-08T00:00:00Z",
                               "updated_at": "2026-04-09T00:00:00Z"}],
                     "meta": {"total": 1}})
    jobs, total, mode = parse_greenhouse(gh, "Acme")
    check("gh count", len(jobs), 1)
    check("gh uses first_published", jobs[0]["postedDate"], "2026-08-08")
    check("gh total", total, 1)

    # Truncated Greenhouse: JSON parse fails, regex must still recover.
    jobs2, total2, mode2 = parse_greenhouse(gh[:len(gh) - 25], "Acme")
    check("gh truncated mode", mode2, "regex")
    check("gh truncated count", len(jobs2), 1)
    check("gh truncated title", jobs2[0]["title"], "Software Engineer")

    ash = json.dumps({"jobs": [{"id": "a", "title": "AI Engineer", "location": "SF",
                                "secondaryLocations": [{"location": "Remote - US"}],
                                "publishedAt": "2026-08-09T00:00:00Z",
                                "jobUrl": "https://jobs.ashbyhq.com/acme/1",
                                "applyUrl": "https://jobs.ashbyhq.com/acme/1/application",
                                "descriptionHtml": "<p>We do sponsor visas</p>"}]})
    jobs3, _, _ = parse_ashby(ash, "Acme")
    check("ashby count", len(jobs3), 1)
    check("ashby loc merge", jobs3[0]["location"], "SF / Remote - US")
    check("ashby url not applyUrl", jobs3[0]["url"], "https://jobs.ashbyhq.com/acme/1")
    check("ashby text", jobs3[0]["text"], "We do sponsor visas")

    # --- 2026-08-16 regression: double-escaped Greenhouse content -----------
    # ?content=true returns "&lt;h3&gt;", i.e. an escaped "&lt;h3&gt;", i.e. an
    # escaped "<h3>". Stripping before unescaping left literal tags in text.
    dbl = "&lt;p&gt;This is a senior role.&lt;/p&gt;&lt;p&gt;8+ years.&lt;/p&gt;"
    got = _strip_html(dbl)
    check("double-escaped html fully stripped", "<" in got or ">" in got, False)
    check("double-escaped html text", got, "This is a senior role. 8+ years.")
    check("single-escaped html still works",
          _strip_html("<p>Hello&nbsp;world</p>"), "Hello world")
    check("unicode-escaped html", _strip_html("\\u003cp\\u003eHi\\u003c/p\\u003e"), "Hi")
    check("empty markup", _strip_html(""), "")

    # --- 2026-08-16 regression: text-starvation guard -----------------------
    starved = [{"text": ""}, {"text": "   "}, {"text": ""}]
    healthy = [{"text": "real description"}, {"text": "another"}, {"text": ""}]
    check("starved board detected", is_text_starved(starved), True)
    check("healthy board not flagged", is_text_starved(healthy), False)
    check("empty list not flagged", is_text_starved([]), False)
    check("empty_text_stats counts", empty_text_stats(starved)[0], 3)
    check("empty_text_stats pct", round(empty_text_stats(healthy)[1]), 33)

    # --- 2026-08-16 regression: regex fallbacks hardcoded text:"" ----------
    # Any board large enough to truncate lost its text entirely, silently
    # disabling work-auth, ncg-gate and seniority for every record on it.
    reg = ('"content":"&lt;p&gt;Requires US citizenship and an active clearance.&lt;/p&gt;",'
           '"first_published":"2026-08-14T00:00:00Z"')
    check("region text recovered", _text_from_region(reg, "content"),
          "Requires US citizenship and an active clearance.")
    check("region text missing key", _text_from_region(reg, "nope"), "")
    # Truncated mid-description, no closing quote.
    trunc = '"content":"&lt;p&gt;We do not offer visa sponsorship for this role and cannot'
    got = _text_from_region(trunc, "content")
    check("truncated region recovers partial", "not offer visa sponsorship" in got, True)
    # Too short a fragment is not worth returning.
    check("tiny fragment ignored", _text_from_region('"content":"abc', "content"), "")

    # Greenhouse regex fallback now carries text. Payload is deliberately
    # unparseable as JSON so the regex path is exercised.
    gh_trunc = ('{"jobs":[{"title":"Software Engineer",'
                '"absolute_url":"https://job-boards.greenhouse.io/x/jobs/9",'
                '"location":{"name":"Remote - US"},'
                '"first_published":"2026-08-14T00:00:00Z",'
                '"content":"&lt;p&gt;Must be a US citizen.&lt;/p&gt;"},'
                '{"title":"Truncated Tail"')
    ghj, _, ghmode = parse_greenhouse(gh_trunc, "X")
    check("gh fallback used regex", ghmode, "regex")
    check("gh fallback text non-empty", bool(ghj[0]["text"]), True)
    check("gh fallback text content", ghj[0]["text"], "Must be a US citizen.")
    check("gh fallback not starved", is_text_starved(ghj), False)

    lev = json.dumps([{"text": "Software Engineer", "hostedUrl": "https://jobs.lever.co/zoox/1",
                       "createdAt": 1786320000000, "categories": {"location": "Foster City",
                       "allLocations": ["Foster City", "Seattle"], "team": "Autonomy"},
                       "descriptionPlain": "Minimum qualifications: 3 years."}])
    jobs4, _, _ = parse_lever(lev, "Zoox", "zoox")
    check("lever ms epoch", jobs4[0]["postedDate"], "2026-08-10")
    check("lever company", jobs4[0]["company"], "Zoox")
    jobs5, _, _ = parse_lever(lev, "AI Fund", "AIFund")
    check("aifund uses team", jobs5[0]["company"], "Autonomy")
    jobs6, _, _ = parse_lever(lev, "Jobgether", "jobgether")
    check("jobgether masked", jobs6[0]["company"], "Undisclosed (via Jobgether)")

    # 2026-10-02: parse_lever() never read lists[].content (Requirements /
    # What you'll bring sections), so work-auth/seniority screening ran on
    # descriptionPlain+additionalPlain alone across every Lever board.
    lev_lists = json.dumps([{"text": "Software Engineer", "hostedUrl": "https://jobs.lever.co/x/2",
                       "createdAt": 1786320000000, "categories": {"location": "Remote"},
                       "descriptionPlain": "We build things.",
                       "lists": [{"text": "Requirements",
                                  "content": "<ul><li>Must be a US citizen.</li></ul>"}]}])
    jobs7, _, _ = parse_lever(lev_lists, "X", "x")
    check("lever lists content included", "US citizen" in jobs7[0]["text"], True)

    sr = json.dumps({"totalFound": 1, "content": [
        {"id": "9", "name": "Software Engineer",
         "location": {"fullLocation": "Milpitas, CA, USA", "country": "us"},
         "releasedDate": "2026-08-08T00:00:00.000Z",
         "experienceLevel": {"id": "entry_level"}}]})
    jobs7, _, _ = parse_smartrecruiters(sr, "Sandisk", referral=True)
    check("sr level", jobs7[0]["experienceLevel"], "entry_level")
    check("sr referral", jobs7[0]["referral"], True)
    check("sr url", jobs7[0]["url"], "https://jobs.smartrecruiters.com/Sandisk/9")

    sim = json.dumps([
        {"company_name": "Acme", "title": "Software Engineer", "url": "https://a/1",
         "locations": ["San Jose, CA"], "date_posted": 1786320000, "active": True,
         "is_visible": True, "category": "Software", "sponsorship": "Offers Sponsorship",
         "degrees": ["Bachelor's", "Master's"]},
        {"company_name": "Stale", "title": "Software Engineer", "url": "https://a/2",
         "locations": ["Austin, TX"], "date_posted": 1786320000, "active": False,
         "is_visible": True, "category": "Software", "sponsorship": "Offers Sponsorship"},
        {"company_name": "HW", "title": "Hardware Engineer", "url": "https://a/3",
         "locations": ["Austin, TX"], "date_posted": 1786320000, "active": True,
         "is_visible": True, "category": "Hardware", "sponsorship": "Offers Sponsorship"},
    ])
    jobs8, seen_total, _ = parse_simplify(sim)
    check("simplify filters inactive+category", len(jobs8), 1)
    check("simplify epoch seconds", jobs8[0]["postedDate"], "2026-08-10")
    check("simplify sponsorship", jobs8[0]["sponsorship"], "Offers Sponsorship")

    amz = json.dumps({"hits": 1, "jobs": [
        {"title": "Software Development Engineer", "job_path": "/en/jobs/123/sde",
         "location": "US, WA, Seattle", "posted_date": "July 28, 2026"}]})
    jobs9, _, _ = parse_amazon(amz)
    check("amazon url", jobs9[0]["url"], "https://www.amazon.jobs/en/jobs/123/sde")
    check("amazon date", jobs9[0]["postedDate"], "2026-07-28")
    check("amazon referral", jobs9[0]["referral"], True)

    iq = json.dumps({"totalFound": 1, "results": [
        {"url": "https://jobs.intuit.com/job/mountain-view/software-engineer-2/27595/111",
         "title": "Software Engineer 2", "location": "Mountain View, California, United States",
         "datePosted": "2026-10-16", "description": "<p>We sponsor visas. 2 years.</p>"}]})
    jobs10, tot10, _ = parse_intuit(iq)
    check("intuit company", jobs10[0]["company"], "Intuit")
    check("intuit date", jobs10[0]["postedDate"], "2026-10-16")
    check("intuit text", "sponsor visas" in jobs10[0]["text"], True)
    check("intuit referral", jobs10[0]["referral"], True)

    wd = json.dumps({"totalFound": 1, "company": "Acme", "board": "acme/Ext", "results": [
        {"url": "https://acme.wd5.myworkdayjobs.com/Ext/job/Remote-USA/Data-Analyst_R1",
         "title": "Data Analyst", "company": "Acme Corp", "location": "Remote USA, United States of America",
         "datePosted": "2026-11-30", "description": "<p>SQL &amp; Tableau.</p>"}]})
    jobs11, tot11, _ = parse_workday(wd)
    check("workday company from record", jobs11[0]["company"], "Acme Corp")
    check("workday company override", parse_workday(wd, "Acme")[0][0]["company"], "Acme")
    check("workday date", jobs11[0]["postedDate"], "2026-11-30")
    check("workday text", jobs11[0]["text"], "SQL & Tableau.")
    check("workday source", jobs11[0]["source"], "Workday")
    check("workday total", tot11, 1)

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
