#!/usr/bin/env python3
"""
Canonical job-scan filter rules for Your Name's pipeline.

SINGLE SOURCE OF TRUTH. The scheduled scans (job-scan-6am, job-scan-11am,
job-scan-chrome-weekly) and pipeline/backend/filters.py must both defer to this
file. If you change a rule, change it here and nowhere else.

Stdlib only. No network. Safe to run inside the bash sandbox.

Candidate context that drives these rules:
  (your degree, graduation date and home city)
  REQUIRES visa sponsorship. Targeting early-career roles.

Job record shape (dict) used throughout the pipeline:
  {
    "title":       str,
    "company":     str,
    "location":    str,
    "url":         str,
    "postedDate":  "YYYY-MM-DD" or None,
    "source":      "Greenhouse"|"Ashby"|"Lever"|"Amazon API"|"SmartRecruiters"
                   |"Simplify"|"Exa"|"WebSearch"|"Chrome",
    "referral":    bool          (optional, default False)
    "text":        str           (optional, description text for work-auth/YOE scan)
    "sponsorship": str           (optional, literal Simplify sponsorship value)
  }

CLI:
  python filters.py --in jobs.json --after 2026-08-07 \
      --seen "../seen-urls.txt" --out kept.json --report report.txt
  python filters.py --selftest
"""
import argparse
import json
import re
import sys

# --------------------------------------------------------------------------
# TD-02: the rule tables and stage predicates live in sibling modules.
# filters.py stays the single public entry point: every name below is
# re-exported, so `from filters import X` keeps working unchanged.
# --------------------------------------------------------------------------
from filters_common import (  # noqa: F401  (re-exported for call sites)
    _blob,
    _has_word,
)
from filters_url import (  # noqa: F401  (re-exported for call sites)
    load_seen,
    normalize_url,
)
from filters_auth import (  # noqa: F401  (re-exported for call sites)
    EMPLOYER_DENYLIST,
    EXCLUDED_COMPANIES,
    EXPORT_BOILERPLATE,
    SPONSORSHIP_REJECT,
    WORKAUTH_CONTEXT_KEYWORDS,
    WORKAUTH_POSITIVE_CUES,
    WORKAUTH_REJECT,
    WORKAUTH_REJECT_RE,
    WORKAUTH_REJECT_WORD,
    WORKAUTH_TITLE_MARKERS,
    is_excluded_company,
    work_auth_ambiguous,
    work_auth_reject,
)
from filters_title import (  # noqa: F401  (re-exported for call sites)
    EARLY_CAREER_MARKERS,
    MAX_YOE,
    NCG_ACCEPT_PATTERNS,
    NCG_REJECT_PATTERNS,
    NCG_TITLE_MARKERS,
    SENIORITY_SIGNAL,
    STRICT_YOE_TITLE_RE,
    TITLE_NEGATIVE,
    TITLE_NEGATIVE_RE,
    TITLE_POSITIVE,
    TITLE_POSITIVE_RE,
    _MIN_HEADINGS,
    _PREF_HEADINGS,
    _SENIORITY_RE,
    _YOE_PATTERNS,
    _min_quals_scope,
    extract_yoe,
    is_software_role,
    match_grade,
    ncg_gate,
    seniority_reject,
    title_forces_yoe_check,
    title_has_seniority_signal,
    title_reject,
)
from filters_location import (  # noqa: F401  (re-exported for call sites)
    NON_US_MARKERS,
    NON_US_WORD,
    US_MARKERS,
    US_STATE_ABBREV,
    _segment_is_non_us,
    _segment_is_us,
    _segments,
    location_reject,
)

# --------------------------------------------------------------------------
# Referral companies. Relaxed date rule, cap 5 per company, no Apollo.
# --------------------------------------------------------------------------
REFERRAL_COMPANIES = [
    "google", "meta", "microsoft", "amazon", "whoop", "sandisk",
    "cisco", "oracle", "uber", "salesforce", "commure", "sixfold",
    "zoox", "clay labs", "intuit",
]
REFERRAL_CAP_PER_COMPANY = 5
def is_referral_company(company):
    c = (company or "").lower()
    # Whole-word match: "intuit" must not hit "Intuitive Surgical".
    return any(re.search(r"(?<![a-z0-9])" + re.escape(r) + r"(?![a-z0-9])", c)
               for r in REFERRAL_COMPANIES)
def screen(job, after_date=None, seen=None, strict_seniority=False):
    """Run every filter in the mandated order.

    Order: excluded-company, dedup, work authorization, title, NCG gate,
    location, date, seniority. Work authorization ALWAYS precedes the title
    filters. The excluded-company check runs first so a removed company cannot
    consume a dedup slot or appear in any downstream audit list.

    Returns a verdict dict:
      {"keep": bool, "reason": str, "stage": str, "flags": [str], "referral": bool}
    """
    flags = []
    referral = bool(job.get("referral")) or is_referral_company(job.get("company"))

    if is_excluded_company(job.get("company"), job.get("url")):
        return {"keep": False, "reason": "company excluded from scan",
                "stage": "excluded", "flags": flags, "referral": referral}

    if seen is not None and normalize_url(job.get("url")) in seen:
        return {"keep": False, "reason": "already in seen-urls",
                "stage": "dedup", "flags": flags, "referral": referral}

    reason = work_auth_reject(job)
    if reason:
        return {"keep": False, "reason": reason, "stage": "work-auth",
                "flags": flags, "referral": referral}
    if work_auth_ambiguous(job):
        flags.append("ambiguous export-control language, kept for review")

    reason = title_reject(job.get("title"))
    if reason:
        return {"keep": False, "reason": reason, "stage": "title",
                "flags": flags, "referral": referral}

    ok, note = ncg_gate(job.get("title"), job.get("text"))
    if not ok:
        return {"keep": False, "reason": note, "stage": "ncg-gate",
                "flags": flags, "referral": referral}
    if note:
        flags.append(note)
    if any(m in (job.get("title") or "").lower() for m in NCG_TITLE_MARKERS):
        if not is_software_role(job.get("title")):
            flags.append("NCG role is not core software engineering")

    reason = location_reject(job.get("location"))
    if reason:
        return {"keep": False, "reason": reason, "stage": "location",
                "flags": flags, "referral": referral}

    # Referral companies are exempt from the date window.
    if after_date and not referral:
        posted = job.get("postedDate")
        if not posted:
            flags.append("postedDate missing")
        elif posted < after_date:
            return {"keep": False, "reason": "posted %s < %s" % (posted, after_date),
                    "stage": "date", "flags": flags, "referral": referral}

    # Strict-by-default (changed 2026-08-20 at the candidate's request): run the YOE
    # check on EVERY posting, not only seniority-titled ones, so a plain
    # "Software Engineer" asking for 4+ years is rejected too. seniority_reject
    # still fires only when an explicit YOE > MAX_YOE (3) is stated in the
    # minimum-quals scope, so ambiguous or unstated reqs still pass.
    strict = True
    reason = seniority_reject(job.get("title"), job.get("text"), strict)
    if reason:
        return {"keep": False, "reason": reason, "stage": "seniority",
                "flags": flags, "referral": referral}

    return {"keep": True, "reason": "", "stage": "", "flags": flags,
            "referral": referral}
def apply_referral_cap(jobs, cap=REFERRAL_CAP_PER_COMPANY):
    """Cap referral-company jobs per company, preferring newest."""
    by_company = {}
    out = []
    for j in sorted(jobs, key=lambda x: (x.get("postedDate") or ""), reverse=True):
        if j.get("referral"):
            key = (j.get("company") or "").lower()
            by_company[key] = by_company.get(key, 0) + 1
            if by_company[key] > cap:
                continue
        out.append(j)
    return out
def cap_duplicate_titles(jobs, cap=3):
    """Cap how many postings share one (company, title) pair.

    Some employers list the same req once per US state. Innodata shipped 55
    identical "Generative AI Associate" postings this way, which would have
    been 55 dashboard rows for one job. A cap of 3 kills the flood while
    preserving genuinely distinct same-title reqs at large companies.
    Prefers the newest, and prefers a remote/nationwide location.
    """
    def rank(j):
        loc = (j.get("location") or "").lower()
        remote = 0 if ("remote" in loc or "united states" in loc or "usa" in loc) else 1
        return (remote, "" if not j.get("postedDate") else j["postedDate"])

    groups, out, dropped = {}, [], 0
    for j in sorted(jobs, key=lambda x: (rank(x)[0], (x.get("postedDate") or "")), reverse=False):
        key = ((j.get("company") or "").lower(), (j.get("title") or "").lower())
        groups.setdefault(key, []).append(j)
    for items in groups.values():
        items.sort(key=lambda j: (j.get("postedDate") or ""), reverse=True)
        out.extend(items[:cap])
        dropped += max(0, len(items) - cap)
    return out, dropped
def _run_cli(args):
    with open(args.infile, "r", encoding="utf-8") as fh:
        jobs = json.load(fh)
    if isinstance(jobs, dict):
        jobs = jobs.get("jobs", [])

    seen = None
    if args.seen:
        seen = load_seen(args.seen)
        if seen is None:
            print("WARNING: seen file not found: %s (proceeding without dedup)"
                  % args.seen, file=sys.stderr)

    kept, rejected = [], []
    counts = {}
    for job in jobs:
        v = screen(job, args.after, seen, args.strict_seniority)
        if v["keep"]:
            job["referral"] = v["referral"]
            job.setdefault("match", match_grade(job.get("title")))
            if v["flags"]:
                job["flags"] = v["flags"]
            kept.append(job)
        else:
            counts[v["stage"]] = counts.get(v["stage"], 0) + 1
            rejected.append({"title": job.get("title"), "company": job.get("company"),
                             "url": job.get("url"), "stage": v["stage"],
                             "reason": v["reason"]})

    kept = apply_referral_cap(kept)
    kept, dup_dropped = cap_duplicate_titles(kept, args.dup_cap)

    # Strip bulky description text before writing.
    for j in kept:
        j.pop("text", None)
        j.pop("qualifications", None)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(kept, fh, indent=2, ensure_ascii=False)

    lines = []
    lines.append("SCANNED %d | KEPT %d | REJECTED %d | dup-capped %d"
                 % (len(jobs), len(kept), len(rejected), dup_dropped))
    lines.append("")
    lines.append("KEPT:")
    for j in kept:
        flagtxt = ("  [" + "; ".join(j.get("flags", [])) + "]") if j.get("flags") else ""
        lines.append("%s | %s | %s | %s | %s%s%s" % (
            j.get("title"), j.get("company"), j.get("location"), j.get("url"),
            j.get("postedDate"), "  [REFERRAL]" if j.get("referral") else "", flagtxt))
    lines.append("")
    lines.append("REJECT COUNTS BY STAGE:")
    for stage in ("excluded", "dedup", "work-auth", "title", "ncg-gate", "location", "date", "seniority"):
        lines.append("  %-10s %d" % (stage, counts.get(stage, 0)))
    lines.append("")
    lines.append("WORK-AUTH REJECTS (audit):")
    for r in rejected:
        if r["stage"] == "work-auth":
            lines.append("  %s @ %s -- %s" % (r["title"], r["company"], r["reason"]))
    lines.append("")
    lines.append("SENIORITY REJECTS (audit):")
    for r in rejected:
        if r["stage"] == "seniority":
            lines.append("  %s @ %s -- %s" % (r["title"], r["company"], r["reason"]))
    report = "\n".join(lines)

    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(report + "\n")
    print(report)
    return 0
def _selftest():
    fails = []
    ran = [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    # Location: any US option qualifies (GC AI / Fieldguide regression).
    check("loc us+ca", location_reject("Remote - United States / Remote - Canada"), None)
    check("loc ca only", location_reject("Remote - Canada") is not None, True)
    check("loc seoul", location_reject("Seoul, South Korea") is not None, True)
    check("loc taipei bare", location_reject("Taipei") is not None, True)  # 2026-09-25: Ubiquiti posting slipped through with bare city name
    check("loc sharjah bare", location_reject("Sharjah, AE") is not None, True)  # 2026-09-26: Esri posting slipped through, bare non-US city+country code not in NON_US_MARKERS
    check("loc sf", location_reject("San Francisco, CA"), None)
    check("loc blank", location_reject(""), None)
    check("loc remote", location_reject("Remote"), None)
    check("loc boston", location_reject("Boston, MA"), None)
    check("loc paris", location_reject("Paris, France") is not None, True)
    check("loc austria", location_reject("Austria") is not None, True)  # 2026-10-02: bjakcareer postings (x6) slipped through, Austria not in NON_US_MARKERS
    check("loc barcelona", location_reject("Barcelona") is not None, True)  # 2026-10-02: Stripe posting slipped through, Barcelona not in NON_US_MARKERS
    # 2026-10-06: Impact (Cape Town), Justanswer (Ukraine) slipped through --
    # neither was in NON_US_MARKERS, so an unrecognized location defaulted
    # to keep.
    check("loc cape town", location_reject("Cape Town") is not None, True)
    check("loc ukraine", location_reject("Ukraine") is not None, True)
    # 2026-10-06: Spin's "M\u00e9xico, M\u00e9xico" (accented) silently bypassed
    # the plain-ASCII "mexico" marker.
    check("loc accented mexico", location_reject("M\u00e9xico, M\u00e9xico") is not None, True)
    check("loc madrid", location_reject("Madrid, ES") is not None, True)  # 2026-10-27: Auctane posting slipped through
    check("loc prague bare", location_reject("Prague") is not None, True)  # 2026-10-27: Ubiquiti posting slipped through
    check("loc england bare", location_reject("England") is not None, True)  # 2026-11-24: True Talent Solutions Partners posting slipped through

    # Title.
    check("title swe", title_reject("Software Engineer"), None)
    check("title frontend", title_reject("Frontend Engineer"), None)
    check("title senior", title_reject("Senior Software Engineer") is not None, True)
    check("title staff", title_reject("Staff Software Engineer") is not None, True)
    check("title recruiter", title_reject("Recruiter, Applied AI") is not None, True)
    check("title gtm", title_reject("Account Executive") is not None, True)
    # Interposed-word regression: these were dropped by literal matching only.
    check("title fullstack product", title_reject("Full-Stack Product Engineer - Agentic First"), None)
    check("title software product", title_reject("Software Product Engineer"), None)
    check("title backend platform", title_reject("Backend Platform Engineer"), None)
    check("title product eng", title_reject("Product Engineer"), None)
    check("title senior fullstack still rejected",
          title_reject("Senior Full-Stack Product Engineer") is not None, True)
    check("title eng manager still rejected",
          title_reject("Software Engineering Manager") is not None, True)
    check("title still excludes sales", title_reject("Enterprise Account Manager") is not None, True)

    # Work authorization.
    check("wa clearance", work_auth_reject(
        {"title": "Software Engineer", "text": "Active TS/SCI required"}) is not None, True)
    check("wa denylist", work_auth_reject(
        {"title": "Software Engineer", "company": "Leidos"}) is not None, True)
    check("wa sponsorship field", work_auth_reject(
        {"title": "Software Engineer", "sponsorship": "Does Not Offer Sponsorship"}) is not None, True)
    check("wa simplify citizenship", work_auth_reject(
        {"title": "Software Engineer", "sponsorship": "U.S. Citizenship is Required"}) is not None, True)
    check("wa sixfold body", work_auth_reject(
        {"title": "Forward Deployed Engineer",
         "text": "Compensation ... This position does not include visa sponsorship."}) is not None, True)
    check("wa excludedco ok", work_auth_reject(
        {"title": "Software Engineer", "text": "Visa sponsorship: We do sponsor visas!"}), None)
    check("wa poly not polynomial", work_auth_reject(
        {"title": "ML Engineer", "text": "polynomial regression and policy gradients"}), None)
    # 2026-10-06 regression: Cloudflare's standard EAR export-control
    # boilerplate ("...authorization to receive software or technology
    # controlled under these U.S. export laws without sponsorship for an
    # export license") was matching the "without sponsorship" no-sponsorship
    # regex and hard-rejecting all 414/414 jobs on the board. This is about
    # export-LICENSE sponsorship, not visa/work sponsorship, and must be kept.
    check("wa export-license boilerplate ok", work_auth_reject(
        {"title": "Software Engineer",
         "text": "Any offer of employment may be conditioned on your "
                 "authorization to receive software or technology controlled "
                 "under these U.S. export laws without sponsorship for an "
                 "export license."}), None)
    # Make sure a genuine visa-sponsorship reject right next to export
    # language still fires -- the boilerplate strip must not be so broad it
    # swallows real rejections.
    check("wa export language plus real visa reject still rejects", work_auth_reject(
        {"title": "Software Engineer",
         "text": "Export control laws and regulations may apply. Separately, "
                 "we are unable to sponsor work visas for this role."}) is not None, True)

    # NCG Master's gate. A BS-only requirement is NOT a rejection.
    check("ncg bs only", ncg_gate("Software Engineer, New College Grad",
                                  "Requires a BS in Computer Science")[0], True)
    check("ncg ms named", ncg_gate("New College Grad Engineer",
                                   "BS or MS in Computer Science")[0], True)
    check("ncg phd required", ncg_gate("Recent Graduate Researcher",
                                       "A PhD is required for this role")[0], False)
    check("ncg undergrad only", ncg_gate("College Grad Engineer",
                                         "Must be currently pursuing a Bachelor's degree")[0], False)
    check("ncg unreadable", ncg_gate("New College Grad Engineer", "")[1], "degree requirement unverified")

    # YOE scoping: preferred quals must not leak into the minimum.
    jd = ("Minimum qualifications: 2 years of experience with Python. "
          "Preferred qualifications: 10 years of distributed systems experience.")
    check("yoe scoped", extract_yoe(jd), 2)
    check("yoe google swe3", seniority_reject("Software Engineer III, Architect", jd), None)
    jd2 = "Minimum qualifications: 8+ years of experience leading teams."
    check("yoe reject", seniority_reject("AI Architect", jd2) is not None, True)
    check("yoe no signal", seniority_reject("Software Engineer", jd2), None)
    check("yoe strict", seniority_reject("Perception Engineer", jd2, strict=True) is not None, True)

    # URL normalization: the Simplify /apply suffix regression.
    check("url apply", normalize_url("https://jobs.lever.co/acme/abc-123/apply"),
          normalize_url("https://jobs.lever.co/acme/abc-123"))
    check("url www", normalize_url("https://www.Example.com/JOBS/1/"), "example.com/jobs/1")
    check("url query", normalize_url("https://x.com/a?gh_src=abc"), "x.com/a")

    # Order: work authorization must beat a positive title.
    v = screen({"title": "Software Engineer", "company": "CACI",
                "location": "Remote - United States", "url": "u", "postedDate": "2026-08-09"},
               after_date="2026-08-07")
    check("order wa first", v["stage"], "work-auth")

    # Referral company exempt from the date window.
    v = screen({"title": "Software Engineer", "company": "Google", "location": "Mountain View, CA",
                "url": "g", "postedDate": "2026-01-01"}, after_date="2026-08-07")
    check("referral date exempt", v["keep"], True)

    # Commure and Sixfold added to REFERRAL_COMPANIES 2026-08-14. Referral
    # status only relaxes the date window and Apollo skip; it does NOT bypass
    # work-authorization or title, so a senior/no-sponsorship posting from
    # either still hard-rejects even though the company is a referral target.
    check("commure is referral", is_referral_company("Commure"), True)
    check("sixfold is referral", is_referral_company("Sixfold"), True)
    # Zoox added to REFERRAL_COMPANIES 2026-08-26 at the candidate's request.
    check("zoox is referral", is_referral_company("Zoox"), True)
    # Clay (Ashby board "claylabs") added 2026-08-27. Token is "clay labs",
    # not bare "clay", so unrelated companies like Barclays do NOT match.
    check("clay labs is referral", is_referral_company("Clay Labs"), True)
    check("barclays is NOT referral", is_referral_company("Barclays"), False)
    # Intuit added 2026-10-17 (jobs.intuit.com, fetched by intuit_twopass.py).
    check("intuit is referral", is_referral_company("Intuit"), True)
    check("intuit inc is referral", is_referral_company("Intuit Inc."), True)
    check("intuitive surgical is NOT referral", is_referral_company("Intuitive Surgical"), False)
    v = screen({"title": "Senior Forward Deployed Engineer", "company": "Sixfold",
                "location": "Remote", "url": "sf1", "postedDate": "2026-01-01",
                "text": "This position does not include visa sponsorship"},
               after_date="2026-08-07")
    check("sixfold referral still work-auth rejected", v["stage"], "work-auth")
    v = screen({"title": "Software Engineer", "company": "Tiny Startup", "location": "SF, CA",
                "url": "t", "postedDate": "2026-01-01"}, after_date="2026-08-07")
    check("non-referral date applies", v["stage"], "date")

    # --- 2026-08-16 regression: lead/senior never triggered the YOE check ---
    check("lead signals", title_has_seniority_signal("Lead Machine Learning Engineer"), True)
    check("senior signals", title_has_seniority_signal("Senior Software Engineer"), True)
    check("senior/lead signals", title_has_seniority_signal("Senior/Lead AI Software Engineer"), True)
    check("staff signals", title_has_seniority_signal("Staff Engineer"), True)
    check("sr. signals", title_has_seniority_signal("Sr. Backend Engineer"), True)
    check("leadership still signals", title_has_seniority_signal("SWE (Technical Leadership)"), True)
    # Word-boundary: these must NOT fire.
    check("leading does not signal", title_has_seniority_signal("Leading Edge Engineer"), False)
    check("plain SWE does not signal", title_has_seniority_signal("Software Engineer"), False)
    check("newgrad does not signal", title_has_seniority_signal("Software Engineer, New Grad"), False)

    quals = ("Minimum Qualifications: 8+ years of professional software "
             "engineering experience. Preferred Qualifications: MS degree.")
    check("lead + 8 YOE rejects",
          seniority_reject("Lead Machine Learning Engineer", quals),
          "seniority: 8 YOE stated (max 3)")
    check("senior + 8 YOE rejects",
          seniority_reject("Senior/Lead AI Software Engineer", quals),
          "seniority: 8 YOE stated (max 3)")
    entry = ("Minimum Qualifications: 2+ years of experience. "
             "Preferred Qualifications: MS degree.")
    check("lead + 2 YOE passes", seniority_reject("Lead Engineer", entry), None)
    check("lead with no text passes", seniority_reject("Lead Engineer", ""), None)

    # Full pipeline: the P0 shape that reached the dashboard on 2026-08-16.
    v = screen({"title": "Senior/Lead AI Software Engineer, Agentforce",
                "company": "Salesforce", "location": "San Francisco, CA",
                "url": "https://careers.salesforce.com/en/jobs/jr323328/x/",
                "text": quals, "postedDate": "2026-08-14"},
               after_date="2026-08-13")
    check("P0 salesforce row now rejects", v["keep"], False)
    # Caught at TITLE now, not seniority: the word-boundary rule added later on
    # 2026-08-16 rejects "Senior/Lead" on the title alone, so it never reaches
    # the YOE check. Cheaper and works even with no description text.
    check("P0 salesforce stage", v["stage"], "title")

    # Meta row, 12+ years stated. extract_yoe takes the LOWEST figure, so the
    # "OR 8+ years with a PhD" alternative is the one that binds.
    meta_quals = ("Minimum Qualifications: Bachelor's degree in Computer Science. "
                  "12+ years of programming experience in a relevant language OR "
                  "8+ years experience with a PhD. Preferred Qualifications: MS.")
    v = screen({"title": "Software Engineer (Technical Leadership) - Machine Learning",
                "company": "Meta", "location": "Sunnyvale, CA",
                "url": "https://www.metacareers.com/profile/job_details/1075389717795087/",
                "text": meta_quals, "postedDate": "2026-08-14"},
               after_date="2026-08-13")
    check("P0 meta row now rejects", v["keep"], False)
    # Same: "(Technical Leadership)" is caught on the title by the word rule.
    check("P0 meta stage", v["stage"], "title")

    # Referral status must NOT exempt a role from the seniority gate. Only the
    # date window is exempt for referral companies.
    check("referral does not bypass seniority", v["referral"], True)

    # --- 2026-08-16: ExcludedCo removed from the scan entirely --------------
    check("excluded by company name", is_excluded_company("ExcludedCo"), True)
    check("excluded case-insensitive", is_excluded_company("excludedco"), True)
    check("excluded by greenhouse slug", is_excluded_company(
        "", "https://job-boards.greenhouse.io/excludedco/jobs/5391151008"), True)
    check("excluded by ashby slug", is_excluded_company(
        "", "https://jobs.ashbyhq.com/excludedco/abc"), True)
    check("unrelated company not excluded", is_excluded_company("Databricks"), False)
    check("unrelated url not excluded", is_excluded_company(
        "Vercel", "https://job-boards.greenhouse.io/vercel/jobs/1"), False)
    # Must not false-match a company that merely mentions the word elsewhere.
    check("substring in path only", is_excluded_company(
        "Scale AI", "https://boards.greenhouse.io/scaleai/jobs/excludedcoish"), False)

    # Exclusion runs FIRST, ahead of dedup, so an excluded row never reaches
    # any downstream stage or audit list.
    v = screen({"title": "AI Operations Engineer, Partnerships", "company": "ExcludedCo",
                "location": "San Francisco, CA",
                "url": "https://job-boards.greenhouse.io/excludedco/jobs/5391151008",
                "text": "We sponsor visas.", "postedDate": "2026-08-14"},
               after_date="2026-08-13")
    check("excludedco row rejected", v["keep"], False)
    check("excludedco stage is excluded", v["stage"], "excluded")
    # Even when the URL is already in seen-urls, exclusion wins the attribution.
    v = screen({"title": "Software Engineer", "company": "ExcludedCo",
                "location": "Remote - US",
                "url": "https://job-boards.greenhouse.io/excludedco/jobs/1",
                "text": "", "postedDate": "2026-08-14"},
               after_date="2026-08-13",
               seen={normalize_url("https://job-boards.greenhouse.io/excludedco/jobs/1")})
    check("exclusion precedes dedup", v["stage"], "excluded")

    # --- 2026-08-16: MoTS removed from the positive list -------------------
    check("MoTS not in positive list",
          "member of technical staff" in [p.lower() for p in TITLE_POSITIVE], False)
    check("MoTS rejected", bool(title_reject("Member of Technical Staff")), True)
    check("MoTS with suffix rejected",
          bool(title_reject("Member of Technical Staff (Applied AI Research)")), True)
    # No trailing space, so the old "staff " entry alone would have missed it.
    check("MoTS bare title rejected",
          title_reject("Member of Technical Staff"), "title negative: member of technical staff")

    # --- 2026-08-16: forward-deployed kept, judged on YOE ------------------
    check("hyphenated FDE passes title", title_reject("Forward-Deployed Engineer"), None)
    check("unhyphenated FDE passes title", title_reject("Forward Deployed Engineer"), None)
    check("bare deployed engineer passes", title_reject("Deployed Engineer"), None)
    check("FDE forces yoe check", title_forces_yoe_check("Forward-Deployed Engineer"), True)
    check("solutions architect forces yoe", title_forces_yoe_check("Solutions Architect"), True)
    check("plain SWE does not force yoe", title_forces_yoe_check("Software Engineer"), False)
    # An explicit new-grad marker must exempt it.
    check("FDE new grad exempt",
          title_forces_yoe_check("Forward Deployed Engineer, New Grad"), False)

    senior_fde = ("Minimum Qualifications: 7+ years of professional experience "
                  "deploying software. Preferred Qualifications: MS degree.")
    junior_fde = ("Minimum Qualifications: 2+ years of experience. "
                  "Preferred Qualifications: MS degree.")
    v = screen({"title": "Forward-Deployed Engineer", "company": "Vercel",
                "location": "San Francisco, CA", "url": "https://x.com/fde1",
                "text": senior_fde, "postedDate": "2026-08-14"})
    check("senior FDE rejected on YOE", v["keep"], False)
    check("senior FDE stage", v["stage"], "seniority")
    v = screen({"title": "Forward-Deployed Engineer", "company": "Vercel",
                "location": "San Francisco, CA", "url": "https://x.com/fde2",
                "text": junior_fde, "postedDate": "2026-08-14"})
    check("junior FDE kept", v["keep"], True)
    # With no text we cannot judge, so it is kept rather than silently dropped.
    v = screen({"title": "Forward-Deployed Engineer", "company": "Vercel",
                "location": "San Francisco, CA", "url": "https://x.com/fde3",
                "text": "", "postedDate": "2026-08-14"})
    check("FDE with no text is kept", v["keep"], True)

    # --- 2026-08-16: word-boundary seniority rejects on the title ----------
    # The literal TITLE_NEGATIVE list only held specific phrases, so titles
    # placing the seniority word elsewhere slipped through. 19 such rows were
    # live on the dashboard.
    for t in ("Lead ML Engineer", "Lead Software Engineer",
              "Principal Applied AI Engineer", "Lead Solutions Architect",
              "Software Engineer (Technical Leadership)", "Team Lead, Platform",
              "Distinguished Engineer", "Engineering Fellow",
              "Senior/Lead AI Software Engineer"):
        check("word-neg rejects %r" % t[:34], bool(title_reject(t)), True)
    # Must NOT fire on these.
    check("leading does not word-reject",
          "title negative (word)" in (title_reject("Leading Edge Engineer") or ""), False)
    for t in ("Software Engineer", "Forward-Deployed Engineer",
              "Founding AI Engineer", "Applied AI Engineer",
              "Full Stack Product Engineer - Agentic AI"):
        check("word-neg keeps %r" % t[:34], title_reject(t), None)
    # Early-career marker overrides the word rule.
    check("new grad overrides word-neg",
          title_reject("Software Engineer, New Grad (Leadership Development)"), None)
    check("AI Engineer New Grad kept", title_reject("AI Engineer, New Grad"), None)

    # --- 2026-08-16: over-rejections caught while applying the word rule ---
    # "Lead Ads" is a Meta/TikTok PRODUCT NAME. The role level is "Graduate".
    check("graduate + product-name Lead kept",
          title_reject("Machine Learning Engineer Graduate - Lead Ads"), None)
    # A fellowship is an early-career programme, not a Distinguished Fellow.
    check("FDE Fellowship kept",
          title_reject("Forward Deployed Engineer Fellowship"), None)
    check("junior kept", title_reject("Junior Software Engineer"), None)
    # But the senior forms must still reject.
    check("bare Fellow still rejects",
          bool(title_reject("Engineering Fellow")), True)
    check("Lead Engineer still rejects",
          bool(title_reject("Lead Software Engineer")), True)
    check("Distinguished still rejects",
          bool(title_reject("Distinguished Engineer")), True)

    check("boeing denylisted", work_auth_reject(
        {"title": "Entry-Level Software Engineer", "company": "The Boeing Company"}) is not None, True)
    check("palantir defense title", work_auth_reject(
        {"title": "Software Engineer New Grad - Defense", "company": "Palantir"}) is not None, True)
    check("palantir commercial ok", work_auth_reject(
        {"title": "Forward Deployed Software Engineer New Grad - Commercial",
         "company": "Palantir"}), None)
    _dupes = [{"company": "Innodata", "title": "Generative AI Associate",
               "location": "Ohio", "postedDate": "2026-07-0%d" % (i % 9 + 1)} for i in range(55)]
    _capped, _dropped = cap_duplicate_titles(_dupes, 3)
    check("dup cap keeps 3", len(_capped), 3)
    check("dup cap drops rest", _dropped, 52)

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0
def main():
    p = argparse.ArgumentParser(description="Canonical job-scan filters")
    p.add_argument("--in", dest="infile", help="input JSON array of job records")
    p.add_argument("--after", help="afterDate YYYY-MM-DD")
    p.add_argument("--seen", help="path to seen-urls.txt")
    p.add_argument("--out", help="write kept jobs JSON here")
    p.add_argument("--report", help="write text report here")
    p.add_argument("--dup-cap", type=int, default=3,
                   help="max postings sharing one (company, title) pair")
    p.add_argument("--strict-seniority", action="store_true",
                   help="apply the YOE check to every title, not just seniority-signalled ones")
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args()

    if args.selftest:
        return _selftest()
    if not args.infile:
        p.error("--in is required unless --selftest")
    return _run_cli(args)
if __name__ == "__main__":
    sys.exit(main())
