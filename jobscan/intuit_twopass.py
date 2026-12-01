#!/usr/bin/env python3
"""intuit_twopass.py -- two-pass fetch of Intuit's careers site.

Intuit has no public ATS API. jobs.intuit.com is a server-rendered TalentBrew
site (verified 2026-10-17), so plain HTTP works: no JavaScript, no browser.

  PASS 1  GET /search-jobs/results?Keywords=<q>&RecordsPerPage=100&CurrentPage=<n>
          returns JSON {"results": "<html>"} listing title, location and the
          /job/... path for each match. The list carries NO description and NO
          date, so on its own it would make work-auth, the NCG gate and
          seniority silent no-ops (the SanDisk lesson).
  PASS 2  GET each /job/... page. It embeds a JSON-LD JobPosting with the real
          datePosted and the full description HTML.

Output is a board payload {"totalFound": N, "results": [...]} that
`parse_board.py --ats intuit` normalizes like any other board.

  python3 intuit_twopass.py --fetch --out runs/<date>/intuit_board.json \
      --seen ../seen-urls.txt [--query "software engineer" ...] [--limit N]
  python3 intuit_twopass.py --selftest

Seen URLs and obviously-senior titles are skipped BEFORE pass 2 to save
requests; filters.screen() still makes every real keep/drop decision.
"""
import argparse, json, re, sys, time, html as _html
import urllib.parse, urllib.request

BASE = "https://jobs.intuit.com"
RESULTS = BASE + "/search-jobs/results"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
DEFAULT_QUERIES = ["software engineer", "machine learning engineer", "AI engineer"]


def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "en-US"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def results_url(query, page, per_page=100):
    q = {"ActiveFacetID": 0, "CurrentPage": page, "RecordsPerPage": per_page,
         "Distance": 50, "RadiusUnitType": 0, "Keywords": query, "Location": "",
         "ShowRadius": "False", "IsPagination": "False", "CustomFacetName": "",
         "FacetTerm": "", "FacetType": 0, "SearchResultsModuleName": "Search Results",
         "SortCriteria": 0, "SortDirection": 0, "SearchType": 5, "PostalCode": "",
         "ResultsType": 0, "fc": "", "fl": "", "fcf": "", "afc": "", "afl": "",
         "afcf": "", "TotalContentResults": 0}
    return RESULTS + "?" + urllib.parse.urlencode(q)


def _clean(s):
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def parse_listing(fragment):
    """-> (rows[{url,title,location}], total_pages, total_results)."""
    rows = []
    for m in re.finditer(r'<a href="(/job/[^"]+)"[^>]*>(.*?)</a>', fragment, re.S):
        body = m.group(2)
        t = re.search(r"<h2[^>]*>(.*?)</h2>", body, re.S)
        loc = re.search(r'class="job-location"[^>]*>(.*?)</span>', body, re.S)
        rows.append({"url": BASE + m.group(1),
                     "title": _clean(t.group(1)) if t else _clean(body),
                     "location": _clean(loc.group(1)) if loc else ""})
    pages = re.search(r'data-total-pages="(\d+)"', fragment)
    total = re.search(r'data-total-results="(\d+)"', fragment)
    return rows, int(pages.group(1)) if pages else 1, int(total.group(1)) if total else len(rows)


def parse_detail(page_html):
    """Pull the JSON-LD JobPosting out of a job page, or None."""
    for m in re.finditer(r'<script type="application/ld\+json">(.*?)</script>', page_html, re.S):
        try:
            d = json.loads(m.group(1), strict=False)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("@type") == "JobPosting":
            return d
    return None


def _loc_string(d):
    locs = d.get("jobLocation") or []
    if isinstance(locs, dict):
        locs = [locs]
    out = []
    for l in locs:
        a = (l or {}).get("address") or {}
        s = ", ".join(x for x in (a.get("addressLocality"), a.get("addressRegion"),
                                  a.get("addressCountry")) if x)
        if s and s not in out:
            out.append(s)
    return " / ".join(out)


def detail_record(row, d):
    return {"url": row["url"], "title": d.get("title") or row.get("title", ""),
            "location": _loc_string(d) or row.get("location", ""),
            "datePosted": d.get("datePosted"),
            "jobId": ((d.get("identifier") or {}).get("value") if isinstance(d.get("identifier"), dict) else None),
            "description": d.get("description") or ""}


def fetch_board(queries, seen=None, limit=None, delay=0.25, log=print, getter=_get):
    sys.path.insert(0, ".")
    try:
        import filters_title, filters_url
    except ImportError:
        filters_title = filters_url = None
    listed, order = {}, []
    stats = {"listed": 0, "seen": 0, "title_reject": 0, "fetched": 0, "failed": 0}
    for q in queries:
        page = 1
        while True:
            try:
                data = json.loads(getter(results_url(q, page)))
                rows, pages, _ = parse_listing(data.get("results", ""))
            except Exception as e:  # noqa
                log("pass1 failed q=%r page=%d: %s" % (q, page, e))
                stats["failed"] += 1
                break
            for r in rows:
                if r["url"] not in listed:
                    listed[r["url"]] = r
                    order.append(r["url"])
            if page >= pages or not rows:
                break
            page += 1
            time.sleep(delay)
    stats["listed"] = len(order)
    todo = []
    for u in order:
        r = listed[u]
        if seen and filters_url and filters_url.normalize_url(u) in seen:
            stats["seen"] += 1
            continue
        if filters_title and filters_title.title_reject(r["title"]):
            stats["title_reject"] += 1
            continue
        todo.append(r)
    if limit:
        todo = todo[:limit]
    results = []
    for r in todo:
        d = None
        for _attempt in (1, 2):
            try:
                d = parse_detail(getter(r["url"]))
                if d:
                    break
            except Exception:  # noqa
                pass
            time.sleep(delay * 2)
        if d:
            results.append(detail_record(r, d))
            stats["fetched"] += 1
        else:
            stats["failed"] += 1
        time.sleep(delay)
    return {"totalFound": len(results), "results": results, "stats": stats}


def main():
    p = argparse.ArgumentParser(description="Two-pass Intuit careers fetch")
    p.add_argument("--fetch", action="store_true")
    p.add_argument("--out")
    p.add_argument("--seen", help="seen-urls.txt; seen jobs skip pass 2")
    p.add_argument("--query", action="append")
    p.add_argument("--limit", type=int)
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args()
    if a.selftest:
        return _selftest()
    if not a.fetch:
        p.error("pass --fetch or --selftest")
    seen = None
    if a.seen:
        sys.path.insert(0, ".")
        import filters_url
        seen = filters_url.load_seen(a.seen)
    board = fetch_board(a.query or DEFAULT_QUERIES, seen=seen, limit=a.limit)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(board, fh)
    s = board["stats"]
    print("intuit: listed %(listed)d, skipped seen %(seen)d, title-reject %(title_reject)d, "
          "fetched %(fetched)d, failed %(failed)d" % s)
    if s["listed"] == 0 or (s["fetched"] == 0 and s["failed"] > 0):
        print("WARNING: Intuit fetch produced nothing usable. Treat as a FETCH FAILURE "
              "(site down, blocked, or markup changed) and fall back to the weekly browser scan.")
        return 1
    return 0


def _selftest():
    n = 0

    def check(name, got, want):
        nonlocal n
        n += 1
        if got != want:
            print("FAIL %s: got %r want %r" % (name, got, want))
            sys.exit(1)

    frag = ('<section data-total-results="3" data-total-pages="2">'
            '<ul><li><a href="/job/mountain-view/software-engineer-2/27595/111" data-job-id="111">'
            '<h2>Software Engineer 2</h2><span class="job-location">Mountain View, California</span></a></li>'
            '<li><a href="/job/atlanta/senior-software-engineer/27595/222">'
            '<h2>Senior Software Engineer</h2><span class="job-location">Atlanta, Georgia</span></a></li></ul>')
    rows, pages, total = parse_listing(frag)
    check("listing rows", len(rows), 2)
    check("listing url", rows[0]["url"], BASE + "/job/mountain-view/software-engineer-2/27595/111")
    check("listing title", rows[0]["title"], "Software Engineer 2")
    check("listing loc", rows[1]["location"], "Atlanta, Georgia")
    check("listing pages", pages, 2)
    check("listing total", total, 3)
    ld = {"@type": "JobPosting", "title": "Software Engineer 2", "datePosted": "2026-10-16",
          "description": "<p>Must be authorized to work. 2+ years.</p>",
          "identifier": {"name": "Job ID", "value": "24630"},
          "jobLocation": [{"address": {"addressLocality": "Mountain View",
                                       "addressRegion": "California",
                                       "addressCountry": "United States"}}]}
    page = 'x<script type="application/ld+json">%s</script>y' % json.dumps(ld)
    d = parse_detail(page)
    check("detail parsed", d["datePosted"], "2026-10-16")
    rec = detail_record(rows[0], d)
    check("detail location", rec["location"], "Mountain View, California, United States")
    check("detail id", rec["jobId"], "24630")
    check("no ld -> None", parse_detail("<html></html>"), None)
    check("bad ld -> None", parse_detail('<script type="application/ld+json">{oops</script>'), None)
    # end-to-end with a fake getter (one page of results, one detail)
    def getter(url):
        if "/search-jobs/results" in url:
            return json.dumps({"results": frag.replace('data-total-pages="2"', 'data-total-pages="1"')})
        return page
    board = fetch_board(["software engineer"], getter=getter, delay=0, log=lambda *_: None)
    check("e2e listed", board["stats"]["listed"], 2)
    check("e2e senior title skipped", board["stats"]["title_reject"] >= 1, True)
    check("e2e fetched", board["stats"]["fetched"], 1)
    check("e2e record date", board["results"][0]["datePosted"], "2026-10-16")
    print("SELFTEST PASSED (all %d checks)" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
