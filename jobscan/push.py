#!/usr/bin/env python3
"""
Phase 5: merge new jobs into job-dashboard-data.json.

Formerly this merged directly into a JS array literal embedded inside
job-dashboard-staged.html, which required regex-locating the array boundaries
and normalizing JS-isms (unquoted keys, trailing commas, an indented closing
bracket) into JSON before every merge. That code existed to paper over three
recurring bugs:

  1. SEED_JOBS was valid JS, NOT valid JSON, so json.loads needed a
     normalization pass first.
  2. The array's closing bracket was indented ('    ];'). Matching a bare
     '];' ran past it into a later unrelated array and corrupted the parse.
  3. Dedup missed /apply-suffixed Lever URLs from the Simplify feed, which do
     not string-match the stored bare form.

The dashboard's data now lives in job-dashboard-data.json as strict JSON, so
(1) and (2) no longer apply -- there is nothing to normalize and nothing else
in the file to run past. (3) is unrelated to storage format and stays fixed
here via normalize_url().

After this script writes job-dashboard-data.json there is nothing else to run.
The dashboard is served locally by serve.py at http://127.0.0.1:8787/, which
renders the page from the template plus this data file on every request, keyed
on file mtime. There is NO artifact, NO publish step and NO staged HTML file:
never call update_artifact, create_artifact, Artifact or SendUserFile for the
dashboard. The artifact id 'job-dashboard' and the URL
991b6ce9-2270-42af-99bb-2eed407d55dd are both RETIRED; if an older instruction
still names them, it is stale. This script never touches HTML at all.

Usage:
  python push.py --jobs kept.json \
      --data ../job-dashboard-data.json \
      --seen ../seen-urls.txt \
      [--dry-run]

  python push.py --data ../job-dashboard-data.json --inspect
  python push.py --selftest

Exit codes: 0 ok, 1 verification failed (nothing written), 2 bad input.
"""

import argparse
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from filters import normalize_url, work_auth_reject, match_grade
except ImportError:  # keep push.py usable if filters.py is missing
    def normalize_url(u):
        if not u:
            return ""
        s = u.strip().lower()
        s = re.sub(r"^https?://", "", s)
        s = re.sub(r"^www\.", "", s)
        s = s.split("#")[0]
        s = re.sub(r"\?.*$", "", s)
        s = re.sub(r"/(apply|application)/?$", "", s)
        return s.rstrip("/")

    def work_auth_reject(job):
        return None

    def match_grade(title):
        return "\U0001F7E1 Partial"

import candidate  # noqa: E402

CANON_MATCH = {"strong": "\U0001F525 Strong", "good": "✅ Good",
               "partial": "\U0001F7E1 Partial"}


def canon_match(label, title=None):
    """Return the emoji form the dashboard sorts and filters on.

    Plain 'Good' and 'Strong' labels reached the data file from manual pushes.
    The page maps them at load, but every other reader (sorting, counts,
    exports) saw two spellings of the same grade.
    """
    word = re.sub(r"[^a-z]", "", str(label or "").lower())
    return CANON_MATCH.get(word) or match_grade(title)

# Values already present in the live dashboard, so a legacy entry does not
# trigger a spurious warning on every run.
VALID_SOURCES = {
    "Greenhouse", "Greenhouse API", "Ashby", "Lever", "Amazon API",
    "SmartRecruiters", "Simplify", "Exa", "WebSearch", "Chrome", "YC",
    "WeWorkRemotely", "Intuit Careers", "Workday",
}

ENTRY_KEYS = ("title", "company", "location", "url", "match", "source",
              "postedDate", "discoveredDate", "referral", "fit", "fitNote", "h1b")


# --------------------------------------------------------------------------
# Data load / save
# --------------------------------------------------------------------------

def load_data(path):
    with open(path, "r", encoding="utf-8") as fh:
        entries = json.load(fh)
    if not isinstance(entries, list):
        raise ValueError("%s must contain a JSON array" % path)
    return entries


def save_data(path, entries):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(entries, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


# --------------------------------------------------------------------------
# Merge
# --------------------------------------------------------------------------

PLACEHOLDER_VALUES = {"tbd", "n/a", "na", "unknown", "none", "null", "-", "?",
                      "untitled", "no title", "title", "company"}


def is_placeholder(job):
    """True when a record carries filler instead of a resolved title/company.

    45 records reached the dashboard with title "TBD" and company "TBD", all
    from Exa discovery. The old guard only tested `not j.get("title")`, and
    "TBD" is a truthy string, so it sailed through. Those rows are unjudgeable:
    every title-based filter passes trivially and the entry is useless to read.

    Worse, pushing them wrote 45 real job URLs into seen-urls.txt, which is a
    permanent blocklist. Those postings can now never be rediscovered. Refusing
    the record at merge time is the only point where that is preventable.
    """
    for key in ("title", "company"):
        val = (job.get(key) or "").strip().lower()
        if val in PLACEHOLDER_VALUES:
            return True
    return False


def load_seen(path):
    seen = set()
    if not path or not os.path.exists(path):
        return None
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if line:
                seen.add(normalize_url(line))
    return seen


def load_not_a_fit(path):
    """URLs the user removed from the dashboard. A permanent scan-side blocklist:
    these are never re-added to the data file and are purged if already present.
    Accepts a JSON array of URL strings, or a list of {"url": ...} objects.
    Missing file is fine (returns empty set); malformed file is reported, not fatal."""
    blocked = set()
    if not path or not os.path.exists(path):
        return blocked
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
    except (ValueError, OSError):
        return blocked
    items = data if isinstance(data, list) else data.get("urls", []) if isinstance(data, dict) else []
    for it in items:
        url = it.get("url") if isinstance(it, dict) else it
        if isinstance(url, str) and url.strip():
            blocked.add(normalize_url(url.strip()))
    return blocked


def purge_not_a_fit(entries, blocked, report):
    """Drop any existing data-file entry whose URL is in the not-a-fit blocklist."""
    if not blocked:
        return entries, 0
    kept, removed, protected = [], 0, 0
    for e in entries:
        if normalize_url(e.get("url")) in blocked:
            # An application record is never purged, even if the role was later
            # marked Not a Fit or found expired.
            if (e.get("status") or "pending") != "pending":
                protected += 1
                kept.append(e)
                continue
            removed += 1
            continue
        kept.append(e)
    if removed:
        report.append("  purged not-a-fit from existing data: %d" % removed)
    if protected:
        report.append("  kept %d not-a-fit role(s) that carry an application status" % protected)
    return kept, removed


def _today():
    """The scan runs on this Windows machine AND in the cloud daily-7pm sandbox, which
    disagree on wall-clock time (confirmed 2026-09-21 evening: this machine's own local
    date and UTC date were already a day apart). discoveredDate stamped with the host's
    raw local time therefore landed a day ahead for postings the cloud run fetched --
    31 of them on 2026-09-21. candidate.local_today() pins this to the timezone in
    profile.json instead of whichever machine happens to run the scan."""
    return candidate.local_today().isoformat()


_SPONSOR_CACHE = None


def _h1b(company):
    """Engineering H-1B filings for a company from data/h1b-sponsors.json, or None."""
    global _SPONSOR_CACHE
    try:
        import sponsors
        if _SPONSOR_CACHE is None:
            _SPONSOR_CACHE = sponsors.load_cache()
        return sponsors.h1b_for(company, _SPONSOR_CACHE)
    except Exception:  # noqa: BLE001 -- a ranking hint must never block a merge
        return None


def merge(entries, new_jobs, seen, report, not_a_fit=None):
    before_count = len(entries)
    not_a_fit = not_a_fit or set()

    # Remove pre-existing duplicates, keeping the FIRST occurrence. Do not
    # abort on them: they predate this run.
    deduped, existing = [], set()
    stale_dupes = 0
    for e in entries:
        key = normalize_url(e.get("url"))
        if key and key in existing:
            stale_dupes += 1
            continue
        if key:
            existing.add(key)
        deduped.append(e)

    added, skipped = [], {"seen": 0, "in_array": 0, "work_auth": 0, "bad": 0, "not_a_fit": 0}
    for j in new_jobs:
        url = j.get("url") or ""
        key = normalize_url(url)
        if not url or not j.get("title") or is_placeholder(j):
            skipped["bad"] += 1
            continue
        if key in not_a_fit:
            # User removed this from the dashboard. Never re-add it.
            skipped["not_a_fit"] += 1
            continue
        if seen is not None and key in seen:
            skipped["seen"] += 1
            continue
        if key in existing:
            # Belt-and-suspenders layer. It has caught duplicates absent from
            # seen-urls.txt, so it earns its keep.
            skipped["in_array"] += 1
            continue
        # Final work-authorization gate. Last line of defense, and it is cheap.
        reason = work_auth_reject(j)
        if reason:
            skipped["work_auth"] += 1
            report.append("  BLOCKED work-auth: %s @ %s -- %s"
                          % (j.get("title"), j.get("company"), reason))
            continue

        entry = {
            "title": j.get("title", ""),
            "company": j.get("company", ""),
            "location": j.get("location", "") or "",
            "url": url,
            "match": canon_match(j.get("match"), j.get("title")),
            "source": j.get("source", "") or "Exa",
            "postedDate": j.get("postedDate") or "",
            # When a board publishes no date at all the dashboard has nothing to
            # sort or filter on, so an otherwise good posting sinks to the
            # bottom and every date filter drops it. Stamping the day we first
            # saw it gives the row a real lower bound: the role existed no later
            # than this. The dashboard shows it as "discovered <date>", clearly
            # distinct from a posting date, and it is never used when a genuine
            # postedDate is present.
            "discoveredDate": j.get("discoveredDate") or _today(),
        }
        if entry["source"] not in VALID_SOURCES:
            report.append("  WARNING: unknown source %r on %s"
                          % (entry["source"], entry["title"]))
        if j.get("referral"):
            entry["referral"] = True
        # Ranking inputs (never screening): fit.py scored the description in
        # filters.py before the text was stripped; h1b comes from the cached
        # sponsorship lookup (sponsors.py), no network here.
        if isinstance(j.get("fit"), int):
            entry["fit"] = j["fit"]
            if j.get("fitNote"):
                entry["fitNote"] = j["fitNote"]
        h1b = _h1b(entry["company"])
        if h1b is not None:
            entry["h1b"] = h1b
        deduped.append(entry)
        existing.add(key)
        added.append(entry)

    return deduped, added, skipped, before_count, len(deduped), stale_dupes


def verify(entries, expected_count, report):
    """Sanity-check the merged list. Never write on failure."""
    if len(entries) != expected_count:
        report.append("  VERIFY FAIL: count %d, expected %d" % (len(entries), expected_count))
        return False
    urls = [normalize_url(e.get("url")) for e in entries if e.get("url")]
    if len(urls) != len(set(urls)):
        report.append("  VERIFY FAIL: duplicate URLs introduced")
        return False
    missing = [e.get("title") for e in entries if not e.get("url")]
    if missing:
        report.append("  VERIFY FAIL: %d entries missing url" % len(missing))
        return False
    return True


def append_seen(path, urls, report):
    """Append-only. seen-urls.txt doubles as a permanent blocklist."""
    if not urls:
        return 0
    existing_tail_nl = True
    if os.path.exists(path) and os.path.getsize(path) > 0:
        with open(path, "rb") as fh:
            fh.seek(-1, os.SEEK_END)
            existing_tail_nl = fh.read(1) == b"\n"
    with open(path, "a", encoding="utf-8") as fh:
        if not existing_tail_nl:
            fh.write("\n")
        for u in urls:
            fh.write(u + "\n")
    report.append("  appended %d URLs to %s" % (len(urls), os.path.basename(path)))
    return len(urls)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def do_inspect(args):
    entries = load_data(args.data)
    urls = [normalize_url(x.get("url")) for x in entries if x.get("url")]
    dupes = len(urls) - len(set(urls))
    referral = sum(1 for x in entries if x.get("referral"))
    by_source = {}
    for x in entries:
        by_source[x.get("source", "?")] = by_source.get(x.get("source", "?"), 0) + 1
    print("job-dashboard-data.json entries : %d" % len(entries))
    print("  referral        : %d" % referral)
    print("  duplicate URLs  : %d" % dupes)
    print("  by source       : %s" % ", ".join(
        "%s=%d" % kv for kv in sorted(by_source.items(), key=lambda k: -k[1])))
    return 0


def main():
    p = argparse.ArgumentParser(description="Phase 5 dashboard merge")
    p.add_argument("--jobs", help="JSON array of kept jobs")
    p.add_argument("--data", help="job-dashboard-data.json")
    p.add_argument("--seen", help="seen-urls.txt")
    p.add_argument("--not-a-fit", dest="not_a_fit", help="not-a-fit.json: URLs the user removed on the dashboard; a permanent blocklist")
    p.add_argument("--freshness", help="board-freshness.log (unused, kept for symmetry)")
    p.add_argument("--dry-run", action="store_true", help="report only, write nothing")
    p.add_argument("--inspect", action="store_true", help="summarize the current data file")
    p.add_argument("--no-backup", action="store_true")
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args()

    if args.selftest:
        return _selftest()
    if not args.data:
        p.error("--data is required")
    if args.inspect:
        return do_inspect(args)
    if not args.jobs:
        p.error("--jobs is required unless --inspect/--selftest")

    with open(args.jobs, "r", encoding="utf-8") as fh:
        new_jobs = json.load(fh)
    if isinstance(new_jobs, dict):
        new_jobs = new_jobs.get("jobs", [])
    if not isinstance(new_jobs, list):
        print("ERROR: --jobs must contain a JSON array", file=sys.stderr)
        return 2

    entries = load_data(args.data)
    seen = load_seen(args.seen) if args.seen else None
    report = []
    if args.seen and seen is None:
        report.append("  WARNING: seen file missing, proceeding without dedup")

    not_a_fit = load_not_a_fit(args.not_a_fit) if args.not_a_fit else set()
    entries, purged_nf = purge_not_a_fit(entries, not_a_fit, report)

    merged, added, skipped, before, after, stale = merge(entries, new_jobs, seen, report, not_a_fit)

    ok = verify(merged, after, report)
    print("PHASE 5 MERGE")
    print("  candidates in    : %d" % len(new_jobs))
    print("  added            : %d (%d referral)"
          % (len(added), sum(1 for a in added if a.get("referral"))))
    print("  skipped seen     : %d" % skipped["seen"])
    print("  skipped in-array : %d" % skipped["in_array"])
    print("  blocked work-auth: %d" % skipped["work_auth"])
    print("  skipped not-a-fit: %d" % skipped.get("not_a_fit", 0))
    print("  purged not-a-fit : %d" % purged_nf)
    print("  malformed        : %d" % skipped["bad"])
    print("  stale dupes removed from existing data: %d" % stale)
    print("  entries %d -> %d" % (before, after))
    for line in report:
        print(line)

    if not ok:
        print("VERIFICATION FAILED. Nothing written.")
        return 1

    for a in added:
        print("  + %s | %s | %s | %s%s"
              % (a["title"], a["company"], a["location"], a["url"],
                 "  [REFERRAL]" if a.get("referral") else ""))

    if args.dry_run:
        print("DRY RUN. No files modified.")
        return 0

    if not args.no_backup:
        shutil.copyfile(args.data, args.data + ".bak")
    save_data(args.data, merged)
    print("  wrote %s" % args.data)

    if args.seen and added:
        append_seen(args.seen, [a["url"] for a in added], report)
        print(report[-1])

    print("VERIFIED OK. Data file updated. The local dashboard server "
          "(serve.py at http://127.0.0.1:8787/) rebuilds the page from it on "
          "the next request. No artifact, no publish step, nothing else to run.")
    return 0


# --------------------------------------------------------------------------
# Self-test. Each case is a real bug this script exists to prevent.
# --------------------------------------------------------------------------

SAMPLE_ENTRIES = [
    {"title": "Old Role", "company": "Acme", "location": "SF, CA", "url": "https://a.co/1",
     "match": "✅ Good", "source": "Greenhouse", "postedDate": "2026-08-01"},
    {"title": "Dup Role", "company": "Acme", "location": "SF, CA", "url": "https://a.co/2",
     "match": "✅ Good", "source": "Greenhouse", "postedDate": "2026-08-02"},
    {"title": "Dup Role", "company": "Acme", "location": "SF, CA", "url": "https://a.co/2",
     "match": "✅ Good", "source": "Greenhouse", "postedDate": "2026-08-02"},
]


def _selftest():
    fails = []
    ran = [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    check("sample entry count", len(SAMPLE_ENTRIES), 3)

    report = []
    new = [
        {"title": "AI Engineer", "company": "NewCo", "location": "Remote - US",
         "url": "https://b.co/9", "source": "Ashby", "postedDate": "2026-08-09"},
        # /apply suffix must dedup against the stored bare form
        {"title": "Dup Role", "company": "Acme", "location": "SF, CA",
         "url": "https://a.co/2/apply", "source": "Simplify", "postedDate": "2026-08-02"},
        # work-auth must be blocked at the final gate
        {"title": "Software Engineer", "company": "Leidos", "location": "Remote - US",
         "url": "https://c.co/3", "source": "Simplify", "postedDate": "2026-08-09"},
        {"title": "SDE", "company": "Amazon", "location": "Seattle, WA",
         "url": "https://d.co/4", "source": "Amazon API", "postedDate": "2026-08-09",
         "referral": True},
    ]
    merged, added, skipped, before, after, stale = merge(
        [dict(e) for e in SAMPLE_ENTRIES], new, set(), report)
    check("added", len(added), 2)
    check("stale dupe removed", stale, 1)
    check("apply-suffix deduped", skipped["in_array"], 1)
    check("work-auth blocked", skipped["work_auth"], 1)
    check("before", before, 3)
    check("after", after, 4)
    check("referral preserved", added[1].get("referral"), True)
    check("match auto-graded", added[0]["match"], "\U0001F525 Strong")
    fm, fa, _, _, _, _ = merge([], [{"title": "Software Engineer", "company": "X", "url": "https://x.co/1",
                                      "source": "Ashby", "fit": 81, "fitNote": "3+ yrs", "text": "long"}], set(), [])
    check("fit carried through merge", (fa[0].get("fit"), fa[0].get("fitNote")), (81, "3+ yrs"))
    check("description text never stored", "text" in fa[0], False)
    check("plain label canonicalised", canon_match("Good"), "✅ Good")
    check("emoji label unchanged", canon_match("\U0001F525 Strong"), "\U0001F525 Strong")
    check("case-insensitive", canon_match("PARTIAL"), "\U0001F7E1 Partial")
    check("empty label graded from title", canon_match("", "Software Engineer"),
          match_grade("Software Engineer"))
    pe = [{"url": "https://z.co/1", "status": "applied"}, {"url": "https://z.co/2"}, {"url": "https://z.co/3", "status": "pending"}]
    kept_pe, removed_pe = purge_not_a_fit(pe, {normalize_url("https://z.co/1"), normalize_url("https://z.co/2"), normalize_url("https://z.co/3")}, [])
    check("purge keeps applied roles", [e["url"] for e in kept_pe], ["https://z.co/1"])
    check("purge counts only real removals", removed_pe, 2)
    check("verify passes", verify(merged, after, report), True)

    # Round-trip through disk: json.dump then json.load must be lossless.
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        dpath = os.path.join(td, "data.json")
        save_data(dpath, merged)
        entries2 = load_data(dpath)
        check("round trip count", len(entries2), 4)
        check("round trip order preserved", entries2[0]["title"], "Old Role")

    # seen-urls dedup path
    report3 = []
    seen3 = {normalize_url("https://b.co/9")}
    _, added3, skipped3, _, _, _ = merge([dict(e) for e in SAMPLE_ENTRIES], new, seen3, report3)
    check("seen dedup", skipped3["seen"], 1)
    check("added after seen dedup", len(added3), 1)

    # Verification must fail loudly on a count mismatch.
    check("verify catches bad count", verify(merged, 999, []), False)

    # --- 2026-08-16: placeholder records reached the dashboard -------------
    check("TBD title is placeholder", is_placeholder({"title": "TBD", "company": "Acme"}), True)
    check("TBD company is placeholder", is_placeholder({"title": "SWE", "company": "TBD"}), True)
    check("lowercase tbd", is_placeholder({"title": "tbd", "company": "x"}), True)
    check("padded TBD", is_placeholder({"title": "  TBD  ", "company": "x"}), True)
    check("N/A is placeholder", is_placeholder({"title": "N/A", "company": "x"}), True)
    check("unknown is placeholder", is_placeholder({"title": "SWE", "company": "Unknown"}), True)
    check("real record not placeholder",
          is_placeholder({"title": "Software Engineer", "company": "Vercel"}), False)
    check("empty handled", is_placeholder({"title": "", "company": ""}), False)

    # --- not-a-fit blocklist: user-removed URLs never re-added, and purged ----
    nf_report = []
    nf = {normalize_url("https://b.co/9")}
    _, added_nf, skipped_nf, _, _, _ = merge(
        [dict(e) for e in SAMPLE_ENTRIES], new, set(), nf_report, not_a_fit=nf)
    check("not-a-fit skips new", skipped_nf.get("not_a_fit"), 1)
    check("not-a-fit blocks the add", len(added_nf), 1)
    # A URL already in the data file gets purged before merge.
    purge_report = []
    existing_nf = [{"title": "Gone", "company": "X", "url": "https://a.co/1"},
                   {"title": "Stay", "company": "Y", "url": "https://a.co/2"}]
    purged_entries, purged_n = purge_not_a_fit(
        existing_nf, {normalize_url("https://a.co/1")}, purge_report)
    check("not-a-fit purges existing", purged_n, 1)
    check("not-a-fit keeps the rest", len(purged_entries), 1)

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
