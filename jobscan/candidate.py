"""Candidate profile loader. Personal facts live in ../profile.json (gitignored);
../profile.example.json documents the shape. Code never hard-codes a person.

Missing file -> the example profile, so the pipeline still runs on a fresh clone.
Answers left blank are reported by missing_answers() (surfaced as an apply_pack.py pack
warning), never invented.
"""
import copy
import datetime as dt
import json
import os
import re
import zoneinfo

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PATH = os.path.join(ROOT, "profile.json")
EXAMPLE = os.path.join(ROOT, "profile.example.json")
REFERRALS = os.path.join(ROOT, "referrals.json")
REFERRALS_EXAMPLE = os.path.join(ROOT, "referrals.example.json")

# Excluded on every profile: a company the user has ruled out for good. profile.json
# can add more but cannot remove these.
ALWAYS_EXCLUDED = ["excludedco"]


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def load(path=None):
    """The profile dict. Falls back to profile.example.json, then to {}."""
    d = _read(path or PATH) or _read(EXAMPLE)
    return copy.deepcopy(d)


def excluded_companies(profile=None):
    p = load() if profile is None else profile
    extra = [str(c).strip().lower() for c in p.get("excluded_companies", []) if str(c).strip()]
    return ALWAYS_EXCLUDED + [c for c in extra if c not in ALWAYS_EXCLUDED]


def missing_answers(profile=None):
    """Answer keys the profile leaves blank; apply_pack.py surfaces them as a warning."""
    p = load() if profile is None else profile
    return [k for k, v in (p.get("answers") or {}).items() if not str(v).strip()]


def load_referrals(path=None):
    """{company: {referrer, email?, messageDraft?}} from ../referrals.json (gitignored,
    holds third parties' contact details), else the fake referrals.example.json."""
    return copy.deepcopy(_read(path or REFERRALS) or _read(REFERRALS_EXAMPLE))


def file_prefix(profile=None):
    """Prefix of resume filenames, e.g. "Jane Doe" -> "JaneDoe" (JaneDoe_Acme_SWE.pdf)."""
    p = load() if profile is None else profile
    return re.sub(r"[^A-Za-z0-9]", "", str(p.get("name") or "")) or "Candidate"


def local_today(profile=None):
    """Calendar date in the candidate's home timezone (profile.json "timezone", an IANA
    name like "America/New_York"; UTC if unset or unrecognized).

    Packs, the digest and follow-up ages are files shared between this machine and the
    cloud daily-scan sandbox, and each has its own wall-clock timezone. A call site that
    used dt.date.today() (the HOST's local date) stamped a different calendar day
    depending on which machine happened to build it -- confirmed 2026-09-21: this
    machine's own local date and UTC date already disagreed by one day in the evening.
    Every "what day is it for the user" call must go through this function instead, so
    the answer is the same regardless of where the code runs.
    """
    p = load() if profile is None else profile
    tz = str(p.get("timezone") or "").strip() or "UTC"
    try:
        return dt.datetime.now(zoneinfo.ZoneInfo(tz)).date()
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return dt.datetime.now(dt.timezone.utc).date()


def boot_profile(profile=None):
    """The subset of the profile the dashboard page may see. Contact details for
    referral drafts and display only; never work-authorization or answers."""
    p = load() if profile is None else profile
    return {"name": p.get("name", ""), "email": p.get("email", ""), "outreach_email": p.get("outreach_email", ""),
            "phone": p.get("phone", ""), "headline": p.get("headline", ""), "summary": p.get("summary", ""),
            "linkedin": ((p.get("links") or {}).get("linkedin") or ""), "filePrefix": file_prefix(p)}


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    check("excludes excludedco always", "excludedco" in excluded_companies({}), True)
    check("cannot remove excludedco", "excludedco" in excluded_companies({"excluded_companies": []}), True)
    check("file_prefix strips punctuation", file_prefix({"name": "Jane O'Doe-Smith"}), "JaneODoeSmith")
    check("file_prefix fallback", file_prefix({}), "Candidate")
    check("missing_answers finds blanks only", missing_answers({"answers": {"a": "", "b": "x", "c": "  "}}), ["a", "c"])

    def direct(tz):
        """What local_today() should produce for `tz`, computed the same resilient way
        (falls back to UTC if this environment has no IANA tzdata) so the selftest
        itself can never crash the way it did on a Windows CI runner missing tzdata --
        the direct comparison calls here used to run unguarded outside local_today()."""
        try:
            return dt.datetime.now(zoneinfo.ZoneInfo(tz)).date()
        except (zoneinfo.ZoneInfoNotFoundError, ValueError):
            return dt.datetime.now(dt.timezone.utc).date()

    ny = local_today({"timezone": "America/New_York"})
    check("named timezone matches direct computation", ny, direct("America/New_York"))
    check("unset timezone falls back to UTC", local_today({}), dt.datetime.now(dt.timezone.utc).date())
    check("unrecognized timezone falls back to UTC, never raises", local_today({"timezone": "Not/AZone"}),
          dt.datetime.now(dt.timezone.utc).date())
    check("blank timezone string treated as unset", local_today({"timezone": "  "}), dt.datetime.now(dt.timezone.utc).date())
    check("local_today returns a date, not a datetime", type(local_today({})), dt.date)
    # Two zones ~19h apart give different calendar dates for most of the day; this is
    # the exact class of bug that made the same run produce two pack folders. Compared
    # against `direct()` rather than asserting tokyo != la: on a host with no tzdata at
    # all, both correctly degrade to the same UTC date, which is right, not a failure.
    check("different zones computed independently (not silently collapsed to one)",
          (local_today({"timezone": "Asia/Tokyo"}), local_today({"timezone": "America/Los_Angeles"})),
          (direct("Asia/Tokyo"), direct("America/Los_Angeles")))

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_selftest() if "--selftest" in sys.argv[1:] else 0)
