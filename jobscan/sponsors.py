#!/usr/bin/env python3
"""H-1B sponsorship history per company: a positive signal for ranking.

The filters only REJECT a posting that says it will not sponsor. Most postings say
nothing either way, and for a candidate who needs a visa the best available
evidence is the employer's own record: how many H-1B Labor Condition Applications
(LCAs) it filed, and how many of those were engineering roles. This module looks
that up from h1bdata.info (a searchable copy of the US Department of Labor's public
LCA disclosure data; the DOL and USCIS sites themselves refuse automated requests)
and caches it in ../data/h1b-sponsors.json.

An LCA is filed before an H-1B petition, so it shows intent to sponsor rather than
an approval. That is the right question here ("does this company sponsor engineers
at all?"), and it is a ranking input only: it never drops a posting.

Cache entry, keyed by normalized company name:
  {"company": "Stripe", "year": 2024, "total": 317, "eng": 201,
   "employers": ["STRIPE INC"], "checked": "2026-10-15"}
  eng = LCAs whose job title names an engineer, developer, programmer or scientist.
  A company with no LCAs found is cached as total 0 / eng 0 (known non-sponsor or
  a name mismatch; the employers list is empty either way, so it can be audited).

  python sponsors.py --update [--data ../job-dashboard-data.json] [--limit N]
        look up every board company missing from the cache (or older than 180 days),
        then stamp "h1b" (eng count) onto each board entry
        --no-stamp: refresh the cache only
  python sponsors.py --company "Scale AI"   look one up and print it
  python sponsors.py --selftest
"""
import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
CACHE_PATH = os.path.join(ROOT, "data", "h1b-sponsors.json")
DATA_PATH = os.path.join(ROOT, "job-dashboard-data.json")

SOURCE = "https://h1bdata.info/index.php?em=%s&job=&city=&year=%d"
YEARS = (2025, 2024)          # newest first; the first year with any rows wins
MAX_AGE_DAYS = 180
MAX_BYTES = 40 * 1024 * 1024  # Amazon-sized employers return tens of MB
ENG_RE = re.compile(r"ENGINEER|DEVELOPER|PROGRAMMER|SCIENTIST|SDE\b|SWE\b|ARCHITECT", re.I)
ROW_RE = re.compile(r"<tr><td><a[^>]*>([^<]+)</a></td><td><a[^>]*>([^<]+)</a>")
SUFFIXES = re.compile(r"\b(inc|incorporated|llc|l l c|ltd|limited|corp|corporation|co|company|pbc|plc|lp|llp|"
                      r"technologies|technology|labs|holdings|group|usa|us|the)\b")


def norm(name):
    """Lowercase, punctuation to spaces, legal suffixes dropped: 'Amazon.com Services LLC'
    -> 'amazon com services', 'Scale AI, Inc.' -> 'scale ai'."""
    s = re.sub(r"[^a-z0-9]+", " ", (name or "").lower())
    s = SUFFIXES.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def employer_matches(company, employer):
    """True when the filing employer is this company: whole-word prefix match on the
    normalized names, so 'Meta' matches 'META PLATFORMS INC' but not 'METALOGIX'."""
    c, e = norm(company), norm(employer)
    if not c or not e:
        return False
    return e == c or e.startswith(c + " ") or e.replace(" ", "") == c.replace(" ", "")


def parse_rows(body, company):
    """Return (total, eng, employers) for rows whose employer is this company.

    A one-word name prefix-matches unrelated filers ('Meta' -> 'META IT CORP'), so
    only the dominant employer and any other matching employer with at least a fifth
    of its filings count. 'Amazon' keeps its several large entities; 'Meta' keeps
    META PLATFORMS and drops the small IT consultancies."""
    per = {}
    for emp, title in ROW_RE.findall(body or ""):
        emp, title = html.unescape(emp).strip(), html.unescape(title).strip()
        if not employer_matches(company, emp):
            continue
        t = per.setdefault(emp, [0, 0])
        t[0] += 1
        if ENG_RE.search(title):
            t[1] += 1
    if not per:
        return 0, 0, []
    top = max(v[0] for v in per.values())
    keep = {e: v for e, v in per.items() if v[0] * 5 >= top}
    return sum(v[0] for v in keep.values()), sum(v[1] for v in keep.values()), sorted(keep)


def query_names(company):
    """Search terms to try, most specific first: the full normalized name, then its first
    word. h1bdata does not prefix-match partial phrases ('amazon web' finds nothing while
    'amazon web services' finds 4,000 filings), so a partial name is never sent."""
    words = norm(company).split()
    out = []
    # The first-word fallback only for a distinctive word: 'ag' or 'cvs' alone matches
    # thousands of unrelated filers and the page times out.
    first = words[0] if words and len(words[0]) >= 5 else ""
    full = " ".join(words)
    if len(full) < 4:  # 'AG Technologies' normalizes to 'ag': search the name as written instead
        full = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (company or "").lower())).strip()
    for q in (full, first):
        if q and q not in out:
            out.append(q)
    return out


def valid_page(body):
    """A real results page: has the results table or at least one row. A throttled or
    consent-wall response has neither, and must not be cached as 'no filings'."""
    return 'id="myTable"' in (body or "") or bool(ROW_RE.search(body or ""))


def lookup(company, get=None, years=YEARS, today=None):
    """Fetch and summarize one company. Never raises; returns None on a network failure
    (so the caller retries next run instead of caching a false zero)."""
    if get is None:
        import check_live
        get = lambda u: check_live.http_get(u, max_bytes=MAX_BYTES, timeout=60)  # noqa: E731
    queries = query_names(company)
    if not queries:
        return None
    for n, q in enumerate(queries):
        for y in years:
            try:
                r = get(SOURCE % (urllib.parse.quote_plus(q), y))
            except Exception:  # noqa: BLE001
                r = None
            if r is None or getattr(r, "code", 0) != 200 or not valid_page(r.body):
                if n == 0:
                    return None  # the exact-name query itself failed: retry next run
                break  # fallback failed; the exact name's valid empty answer stands
            total, eng, employers = parse_rows(r.body, company)
            if total:
                return {"company": company, "year": y, "total": total, "eng": eng, "employers": employers,
                        "checked": (today or dt.date.today()).isoformat()}
    return {"company": company, "year": years[-1], "total": 0, "eng": 0, "employers": [],
            "checked": (today or dt.date.today()).isoformat()}


def load_cache(path=CACHE_PATH):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cache(cache, path=CACHE_PATH):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(dict(sorted(cache.items())), f, ensure_ascii=False, indent=0)
        f.write("\n")
    os.replace(tmp, path)


def h1b_for(company, cache):
    """Engineering LCA count for a company, or None when unknown."""
    e = cache.get(norm(company))
    return None if e is None else e.get("eng")


def stale(entry, today):
    try:
        return (today - dt.date.fromisoformat(entry.get("checked", ""))).days > MAX_AGE_DAYS
    except ValueError:
        return True


def update(data_path=DATA_PATH, cache_path=CACHE_PATH, limit=None, get=None, today=None, pause=1.0, stamp=True):
    """Look up board companies missing from the cache, then stamp h1b onto entries."""
    today = today or dt.date.today()
    with open(data_path, encoding="utf-8") as f:
        entries = json.load(f)
    cache = load_cache(cache_path)
    companies = {}
    for e in entries:
        c = (e.get("company") or "").strip()
        if c and norm(c) and norm(c) not in companies:
            companies[norm(c)] = c
    todo = [c for k, c in sorted(companies.items()) if k not in cache or stale(cache[k], today)]
    if limit:
        todo = todo[:limit]
    looked = failed = 0
    for i, c in enumerate(todo):
        r = lookup(c, get=get, today=today)
        if r is None:
            failed += 1
        else:
            cache[norm(c)] = r
            looked += 1
            if looked % 20 == 0:
                save_cache(cache, cache_path)
        if pause and i < len(todo) - 1:
            time.sleep(pause)
    save_cache(cache, cache_path)
    stamped = 0
    if stamp:
        for e in entries:
            v = h1b_for(e.get("company"), cache)
            if v is not None and e.get("h1b") != v:
                e["h1b"] = v
                stamped += 1
        if stamped:
            import push
            push.save_data(data_path, entries)
    return {"companies": len(companies), "looked_up": looked, "failed": failed,
            "remaining": max(0, len([1 for k in companies if k not in cache])), "stamped": stamped}


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    check("norm drops suffix", norm("Scale AI, Inc."), "scale ai")
    check("norm amazon", norm("Amazon.com Services LLC"), "amazon com services")
    check("meta matches meta platforms", employer_matches("Meta", "META PLATFORMS INC"), True)
    check("meta does not match metalogix", employer_matches("Meta", "METALOGIX SOFTWARE"), False)
    check("amazon matches amazon.com services", employer_matches("Amazon", "AMAZON.COM SERVICES LLC"), True)
    check("exact match", employer_matches("Stripe", "STRIPE INC"), True)
    check("spacing-insensitive", employer_matches("TikTok", "TIK TOK INC"), True)
    check("empty never matches", employer_matches("", "X INC"), False)
    check("queries: full name, then first word", query_names("Amazon Web Services"), ["amazon web services", "amazon"])
    check("queries: short first word not used alone", query_names("CVS Health"), ["cvs health"])
    check("queries: a name that normalizes too short is searched as written", query_names("AG Technologies"), ["ag technologies"])
    check("queries: one word once", query_names("Stripe, Inc."), ["stripe"])
    check("consent wall is not a valid page", valid_page("<html>cannot get ez consent data</html>"), False)
    check("empty results table is valid", valid_page('<table id="myTable"></table>'), True)

    def row(emp, title):
        return "<tr><td><a href='x'>%s</a></td><td><a href='y'>%s</a></td><td>1</td></tr>" % (emp, title)
    body = row("STRIPE INC", "SOFTWARE ENGINEER") + row("STRIPE INC", "DATA ANALYTICS LEAD") + \
        row("STRIPES &amp; CO", "SOFTWARE ENGINEER") + row("STRIPE INC", "MACHINE LEARNING SCIENTIST")
    check("parse counts only this employer", parse_rows(body, "Stripe"), (3, 2, ["STRIPE INC"]))
    noisy = row("META PLATFORMS INC", "SOFTWARE ENGINEER") * 10 + row("META IT CORP", "SOFTWARE ENGINEER")
    check("small same-prefix filers dropped", parse_rows(noisy, "Meta"), (10, 10, ["META PLATFORMS INC"]))
    big = row("AMAZON.COM SERVICES LLC", "SDE") * 5 + row("AMAZON WEB SERVICES INC", "SDE") * 4
    check("large sibling entities kept", parse_rows(big, "Amazon")[0], 9)

    class R:
        def __init__(self, code, body=""):
            self.code, self.body = code, body
    calls = []

    def fake(url):
        calls.append(url)
        if "year=2025" in url:
            return R(200, '<table id="myTable"></table>')
        return R(200, body)
    t = dt.date(2026, 10, 15)
    r = lookup("Stripe", get=fake, today=t)
    check("falls back to older year", (r["year"], r["total"], r["eng"]), (2024, 3, 2))
    check("queries newest year first", "year=2025" in calls[0], True)
    check("unknown company cached as zero", lookup("Nobody", get=lambda u: R(200, '<table id="myTable"></table>'), today=t)["total"], 0)
    check("throttled page is None, not zero", lookup("Nobody", get=lambda u: R(200, "busy"), today=t), None)
    check("failed fallback keeps the exact name's empty answer",
          lookup("Nobody Systems", get=lambda u: R(200, '<table id="myTable"></table>') if "nobody+systems" in u else R(-1, ""),
                 today=t)["total"], 0)
    check("network failure is None, not zero", lookup("Stripe", get=lambda u: R(503), today=t), None)

    def boom(url):
        raise OSError("down")
    check("exception is None", lookup("Stripe", get=boom, today=t), None)
    check("stale after 180 days", stale({"checked": "2026-01-01"}, t), True)
    check("fresh within 180 days", stale({"checked": "2026-10-01"}, t), False)

    import tempfile
    d = tempfile.mkdtemp()
    dp, cp = os.path.join(d, "data.json"), os.path.join(d, "cache.json")
    with open(dp, "w", encoding="utf-8") as f:
        json.dump([{"company": "Stripe", "url": "u1"}, {"company": "Stripe, Inc.", "url": "u2"},
                   {"company": "Nobody", "url": "u3"}], f)
    rep = update(dp, cp, get=lambda u: R(200, body if "stripe" in u and "2024" in u else '<table id="myTable"></table>'),
                 today=t, pause=0)
    check("update looks up each company once", rep["looked_up"], 2)
    with open(dp, encoding="utf-8") as f:
        rows = json.load(f)
    check("update stamps h1b", [x.get("h1b") for x in rows], [2, 2, 0])
    rep2 = update(dp, cp, get=boom, today=t, pause=0)
    check("cached companies are not refetched", (rep2["looked_up"], rep2["failed"]), (0, 0))
    check("h1b_for unknown", h1b_for("Elsewhere", load_cache(cp)), None)

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--update", action="store_true")
    ap.add_argument("--company")
    ap.add_argument("--data", default=DATA_PATH)
    ap.add_argument("--cache", default=CACHE_PATH)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--no-stamp", action="store_true", help="refresh the cache only; leave the data file alone")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    if a.company:
        print(json.dumps(lookup(a.company), indent=1))
        return 0
    if a.update:
        import candidate
        print(json.dumps(update(a.data, a.cache, a.limit, today=candidate.local_today(), stamp=not a.no_stamp)))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
