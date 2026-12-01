"""filters_auth -- extracted from filters.py (TD-02).

Import via `filters`; this module is an implementation detail of that facade.
"""
import re
from filters_common import _blob, _has_word


# --------------------------------------------------------------------------
# EXCLUDED COMPANIES. Removed from the scan at the candidate's request, 2026-08-16.
# Deliberately NOT folded into EMPLOYER_DENYLIST: that list exists for defense
# primes and reports a work-auth reject, which would be the wrong reason here
# and would corrupt the work-auth reject counts. This gets its own stage so the
# audit trail stays honest.
#
# Matched on the company field AND on the board slug inside the URL, because
# Phase 2 Exa discovery can surface a board URL without a clean company name.
# --------------------------------------------------------------------------
try:  # personal additions live in ../profile.json; "excludedco" is always excluded
    from candidate import excluded_companies as _excluded_companies
    EXCLUDED_COMPANIES = _excluded_companies()
except ImportError:
    EXCLUDED_COMPANIES = ["excludedco"]
def is_excluded_company(company, url=""):
    """True when a posting belongs to a company removed from the scan."""
    c = (company or "").strip().lower()
    u = (url or "").lower()
    for name in EXCLUDED_COMPANIES:
        if name in c:
            return True
        # Board-slug forms: greenhouse.io/excludedco/, ashbyhq.com/excludedco/,
        # lever.co/excludedco/, and the bare company subdomain.
        if re.search(r"[/.]%s[/.]" % re.escape(name), u):
            return True
    return False
# --------------------------------------------------------------------------
# (A) WORK AUTHORIZATION. Hard reject. Runs BEFORE every other filter.
# --------------------------------------------------------------------------
WORKAUTH_REJECT = [
    "us citizen", "u.s. citizen", "citizenship required", "must be a us person",
    "us person", "u.s. person",
    "security clearance", "active clearance", "clearance required", "cleared",
    "ts/sci", "top secret", "secret clearance", "public trust", "polygraph",
    "ctj", "dod secret", "govcloud", "federal sector", "national security",
    "sponsorship is not available", "will not sponsor", "unable to sponsor",
    "no visa sponsorship", "does not offer sponsorship",
]
# Matched as a standalone word only, to avoid hitting "polynomial", "policy".
WORKAUTH_REJECT_WORD = ["poly"]
# Negated-sponsorship phrasings. Companies word this a dozen ways and a flat
# keyword list keeps missing one; Sixfold's "This position does not include
# visa sponsorship" sat in the compensation section and slipped a literal match.
WORKAUTH_REJECT_RE = [
    r"(?:do(?:es)?\s+not|will\s+not|cannot|can'?t|unable\s+to|not\s+able\s+to)"
    r"\s+(?:currently\s+|be\s+able\s+to\s+)?(?:offer|provide|include|support|sponsor)"
    r"[^.]{0,40}?sponsor",
    r"sponsorship\s+is\s+not\s+(?:available|offered|provided)",
    r"(?:no|without)\s+(?:visa\s+|immigration\s+)?sponsorship",
    r"not\s+eligible\s+for\s+(?:visa\s+)?sponsorship",
    r"must\s+not\s+require\s+(?:visa\s+)?sponsorship",
    r"(?:do|does|must)\s+not\s+(?:now\s+or\s+in\s+the\s+future\s+)?require\s+sponsorship",
]
# Context-sensitive. "green card" and "permanent resident" gate a role when
# stated as a requirement, but a company saying it SPONSORS green cards is a
# positive signal. A flat keyword match rejected "We support H-1B and green
# card sponsorship", which is exactly the kind of employer the candidate wants.
WORKAUTH_CONTEXT_KEYWORDS = ["green card", "permanent resident", "us permanent residency"]
WORKAUTH_POSITIVE_CUES = [
    "sponsor", "sponsorship available", "we offer", "we support", "we provide",
    "assist with", "we can support", "we will support", "path to",
]
# Checked against the TITLE only. Defense, government, and intelligence program
# roles are US-person-only in practice regardless of employer. Body scanning
# cannot settle these: Palantir's jd_text is a 108K full-page dump shared by
# every req, so keyword hits there belong to some other posting.
WORKAUTH_TITLE_MARKERS = [
    "defense", "us government", "u.s. government", "government solutions",
    "public sector", "intelligence community", "natsec", "govtech",
    "federal civilian", "national labs",
]
# Simplify feed sponsorship field: these literal values are hard rejects.
SPONSORSHIP_REJECT = [
    "u.s. citizenship is required",
    "does not offer sponsorship",
]
# Defense primes. Essentially every software req is US-person-only, so yield
# for a sponsorship-needing candidate is zero. Reject on sight.
EMPLOYER_DENYLIST = [
    "leidos", "caci", "mantech", "booz allen", "saic", "rtx", "raytheon",
    "lockheed martin", "northrop grumman", "general dynamics", "gdms",
    "peraton", "l3harris", "bae systems", "amentum", "kbr", "icf",
    "boeing defense", "the boeing company", "boeing", "spacex",
    "parsons", "mitre", "aerospace corporation", "draper",
    "sandia", "battelle",
]
# Phrases that mention export law but do NOT gate the role. Checked first, and
# the matched span is removed before the reject keywords are applied.
EXPORT_BOILERPLATE = [
    "equal opportunity", "eeo", "affirmative action",
    "in compliance with applicable export control laws",
    "export control laws and regulations may apply",
    # 2026-10-06: Cloudflare-style EAR boilerplate ("...authorization to
    # receive software or technology controlled under these U.S. export laws
    # without sponsorship for an export license") was tripping the
    # no-sponsorship regex (WORKAUTH_REJECT_RE's "without sponsorship"
    # pattern) and hard-rejecting the ENTIRE board (414/414 Cloudflare jobs)
    # even though the boilerplate is about export-LICENSE sponsorship, not
    # visa/work sponsorship. Strip it before the keyword/regex scan runs.
    "without sponsorship for an export license",
    "sponsorship for an export license",
]
def work_auth_reject(job):
    """Return a reject reason string, or None if the job passes.

    Order: employer denylist, Simplify sponsorship field, then keywords.
    """
    company = (job.get("company") or "").lower()
    for bad in EMPLOYER_DENYLIST:
        if bad in company:
            return "employer denylist: %s" % bad

    sponsorship = (job.get("sponsorship") or "").strip().lower()
    if sponsorship:
        for bad in SPONSORSHIP_REJECT:
            if bad == sponsorship or bad in sponsorship:
                return "sponsorship field: %s" % job.get("sponsorship")

    title_l = (job.get("title") or "").lower()
    for marker in WORKAUTH_TITLE_MARKERS:
        if marker in title_l:
            return "program marker in title: %s" % marker

    blob = _blob(job)
    # Remove EEO/export boilerplate so it cannot trigger a keyword reject.
    for phrase in EXPORT_BOILERPLATE:
        blob = blob.replace(phrase, " ")

    for kw in WORKAUTH_REJECT:
        if kw in blob:
            in_title = kw in (job.get("title") or "").lower()
            return "keyword%s: %s" % (" in title" if in_title else " in text", kw)

    for kw in WORKAUTH_REJECT_WORD:
        if _has_word(blob, kw):
            return "keyword: %s" % kw

    for pat in WORKAUTH_REJECT_RE:
        m = re.search(pat, blob)
        if m:
            return "no-sponsorship phrasing: %s" % m.group(0)[:60].strip()

    for kw in WORKAUTH_CONTEXT_KEYWORDS:
        for m in re.finditer(re.escape(kw), blob):
            window = blob[max(0, m.start() - 80):m.end() + 80]
            if any(cue in window for cue in WORKAUTH_POSITIVE_CUES):
                continue  # employer offers it, not requires it
            return "status requirement: %s" % kw

    return None
def work_auth_ambiguous(job):
    """True when export-control language appears but does not clearly gate.

    Per the run rules, ambiguous cases are KEPT and flagged rather than
    silently dropped.
    """
    blob = _blob(job)
    if "itar" in blob or "export control" in blob or "ear99" in blob:
        return not any(k in blob for k in ("us person", "u.s. person", "us citizen"))
    return False
