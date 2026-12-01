#!/usr/bin/env python3
"""workday_twopass.py -- two-pass fetch of any company's Workday careers site.

Banks, insurers, healthcare, consulting and most large non-tech employers post
on Workday (`<company>.wd<N>.myworkdayjobs.com/<site>`). Every Workday site is
backed by the same public JSON API ("CXS"), so one fetcher covers all of them.
Plain HTTP, no browser, no sign-in.

  PASS 1  POST https://<host>/wday/cxs/<tenant>/<site>/jobs
          body {"appliedFacets": {}, "limit": 20, "offset": N, "searchText": q}
          -> {"total": T, "jobPostings": [{title, externalPath, locationsText,
          postedOn: "Posted 3 Days Ago", ...}]}. No description, no real date,
          so on its own it would make work-auth, the new-grad gate and
          seniority silent no-ops.
  PASS 2  GET https://<host>/wday/cxs/<tenant>/<site><externalPath>
          -> {"jobPostingInfo": {title, jobDescription (HTML), location,
          additionalLocations, startDate, externalUrl, country, jobReqId},
          "hiringOrganization": {name}}.

Output is a board payload {"totalFound": N, "company": ..., "results": [...]}
that `parse_board.py --ats workday` normalizes like any other board.

  # one board
  python3 workday_twopass.py --fetch --url https://acme.wd5.myworkdayjobs.com/Acme_Careers \
      --name "Acme" --query "data analyst" --query "business analyst" \
      --seen ../seen-urls.txt --out runs/<date>/workday_acme.json
  # every active board in scan-config.json > boards.workday
  python3 workday_twopass.py --fetch --config ../scan-config.json --seen ../seen-urls.txt \
      --out-dir runs/<date>/
  # what is this URL?
  python3 workday_twopass.py --parse-url "<any Workday job or board URL>"
  python3 workday_twopass.py --selftest

Seen URLs, titles that title_reject would drop, and rows older than
--max-age-days are skipped BEFORE pass 2 to save requests; filters.screen()
still makes every real keep/drop decision.

Built from Workday's documented page structure and canned responses; the
author's sandbox could not reach Workday hosts, so the first real run is the
live test. If a board prints the FETCH FAILURE line, open the board in a
browser and compare the requests it makes with the two above.
"""
import argparse, json, os, re, sys, time
import urllib.parse, urllib.request
from datetime import date, timedelta

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
DEFAULT_QUERIES = ["analyst"]
PAGE = 20          # Workday's own page size; larger values are often refused
MAX_PAGES = 10     # per query: 200 newest matches is plenty for a daily scan

_LOCALE = re.compile(r"^[a-z]{2}-[A-Z]{2}$")


# --------------------------------------------------------------------------
# URLs
# --------------------------------------------------------------------------

def parse_board_url(url):
    """Any Workday board or job URL -> dict(host, tenant, site, board_url, cxs), or None.

    Handles both public host styles:
      https://<tenant>.wd<N>.myworkdayjobs.com/[<locale>/]<site>[/job/...]
      https://wd<N>.myworkdaysite.com/[<locale>/]recruiting/<tenant>/<site>[/job/...]
    and the API form https://<host>/wday/cxs/<tenant>/<site>/...
    """
    try:
        u = urllib.parse.urlparse((url or "").strip())
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    parts = [p for p in u.path.split("/") if p]
    if not host or not (host.endswith(".myworkdayjobs.com") or host.endswith(".myworkdaysite.com")):
        return None
    if parts[:2] == ["wday", "cxs"] and len(parts) >= 4:
        tenant, site = parts[2], parts[3]
    elif host.endswith(".myworkdaysite.com"):
        if parts and _LOCALE.match(parts[0]):
            parts = parts[1:]
        if len(parts) < 3 or parts[0] != "recruiting":
            return None
        tenant, site = parts[1], parts[2]
    else:
        tenant = host.split(".")[0]
        if parts and _LOCALE.match(parts[0]):
            parts = parts[1:]
        if not parts or parts[0] in ("job", "details", "wday"):
            return None
        site = parts[0]
    if host.endswith(".myworkdaysite.com"):
        board_url = "https://%s/recruiting/%s/%s" % (host, tenant, site)
    else:
        board_url = "https://%s/%s" % (host, site)
    return {"host": host, "tenant": tenant, "site": site, "board_url": board_url,
            "cxs": "https://%s/wday/cxs/%s/%s" % (host, tenant, site),
            "slug": "%s/%s" % (tenant, site)}


def detail_api_url(url):
    """Public job URL -> its pass-2 API URL, or None (used by jd_tools too)."""
    b = parse_board_url(url)
    if not b:
        return None
    path = urllib.parse.urlparse(url).path
    i = path.find("/job/")
    if i < 0:
        return None
    return b["cxs"] + path[i:]


def public_job_url(board, external_path):
    return board["board_url"] + external_path


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

def _request(url, body=None, timeout=30):
    data = None
    headers = {"User-Agent": UA, "Accept": "application/json", "Accept-Language": "en-US"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers,
                                 method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------

def posted_age_days(posted_on):
    """'Posted Today' -> 0, 'Posted Yesterday' -> 1, 'Posted 3 Days Ago' -> 3,
    'Posted 30+ Days Ago' -> 31. None when it cannot tell."""
    s = (posted_on or "").lower()
    if "today" in s or "just posted" in s:
        return 0
    if "yesterday" in s:
        return 1
    m = re.search(r"(\d+)\s*\+?\s*days?\s*ago", s)
    if m:
        n = int(m.group(1))
        return n + 1 if "+" in s else n
    return None


def posted_day(info, today=None):
    """Real YYYY-MM-DD for a detail record: startDate, else derived from postedOn."""
    sd = str(info.get("startDate") or "")
    if re.match(r"^\d{4}-\d{2}-\d{2}", sd):
        return sd[:10]
    age = posted_age_days(info.get("postedOn"))
    if age is None:
        return None
    return ((today or date.today()) - timedelta(days=age)).isoformat()


def parse_list(payload):
    """-> (rows[{externalPath,title,location,postedOn}], total)."""
    d = json.loads(payload)
    rows = []
    for j in d.get("jobPostings") or []:
        if not j.get("externalPath"):
            continue
        rows.append({"externalPath": j["externalPath"], "title": j.get("title") or "",
                     "location": j.get("locationsText") or "",
                     "postedOn": j.get("postedOn") or ""})
    return rows, int(d.get("total") or 0)


def _location(info):
    locs = []
    for x in [info.get("location")] + list(info.get("additionalLocations") or []):
        if isinstance(x, str) and x.strip() and x.strip() not in locs:
            locs.append(x.strip())
    s = " / ".join(locs)
    country = (info.get("country") or {}).get("descriptor") if isinstance(info.get("country"), dict) else None
    if country and country.lower() not in s.lower():
        s = (s + ", " + country) if s else country
    return s


def detail_record(board, row, payload, company="", today=None):
    d = json.loads(payload)
    info = d.get("jobPostingInfo") or {}
    if not info:
        return None
    org = (d.get("hiringOrganization") or {}).get("name") or ""
    return {"url": info.get("externalUrl") or public_job_url(board, row["externalPath"]),
            "title": info.get("title") or row.get("title", ""),
            "company": company or org or board["tenant"].title(),
            "location": _location(info) or row.get("location", ""),
            "datePosted": posted_day(info, today),
            "jobId": info.get("jobReqId") or "",
            "description": info.get("jobDescription") or ""}


# --------------------------------------------------------------------------
# Fetch
# --------------------------------------------------------------------------

def fetch_board(board_url, queries, company="", seen=None, limit=None, max_age_days=None,
                delay=0.5, log=print, request=_request, today=None, title_reject=None):
    board = parse_board_url(board_url)
    if not board:
        raise ValueError("not a Workday board URL: %r" % board_url)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    try:
        import filters_url
    except ImportError:
        filters_url = None
    if title_reject is None:
        try:
            import filters_title
            title_reject = filters_title.title_reject
        except ImportError:
            title_reject = lambda _t: False  # noqa: E731
    listed, order = {}, []
    stats = {"listed": 0, "seen": 0, "title_reject": 0, "too_old": 0, "fetched": 0, "failed": 0}
    for q in queries:
        for page in range(MAX_PAGES):
            body = {"appliedFacets": {}, "limit": PAGE, "offset": page * PAGE, "searchText": q}
            try:
                rows, total = parse_list(request(board["cxs"] + "/jobs", body))
            except Exception as e:  # noqa
                log("workday pass1 failed %s q=%r offset=%d: %s" % (board["slug"], q, page * PAGE, e))
                stats["failed"] += 1
                break
            for r in rows:
                if r["externalPath"] not in listed:
                    listed[r["externalPath"]] = r
                    order.append(r["externalPath"])
            if not rows or (page + 1) * PAGE >= total:
                break
            time.sleep(delay)
    stats["listed"] = len(order)
    todo = []
    for p in order:
        r = listed[p]
        url = public_job_url(board, p)
        if seen and filters_url and filters_url.normalize_url(url) in seen:
            stats["seen"] += 1
            continue
        if title_reject(r["title"]):
            stats["title_reject"] += 1
            continue
        age = posted_age_days(r["postedOn"])
        if max_age_days is not None and age is not None and age > max_age_days:
            stats["too_old"] += 1
            continue
        todo.append(r)
    if limit:
        todo = todo[:limit]
    results = []
    for r in todo:
        rec = None
        for _attempt in (1, 2):
            try:
                rec = detail_record(board, r, request(board["cxs"] + r["externalPath"]),
                                    company=company, today=today)
                if rec:
                    break
            except Exception:  # noqa
                pass
            time.sleep(delay * 2)
        if rec:
            if seen and filters_url and filters_url.normalize_url(rec["url"]) in seen:
                stats["seen"] += 1
            else:
                results.append(rec)
                stats["fetched"] += 1
        else:
            stats["failed"] += 1
        time.sleep(delay)
    return {"totalFound": len(results), "company": company or board["tenant"].title(),
            "board": board["slug"], "results": results, "stats": stats}


def summary_line(slug, s):
    return ("workday:%s listed %d, skipped seen %d, title-reject %d, too old %d, "
            "fetched %d, failed %d" % (slug, s["listed"], s["seen"], s["title_reject"],
                                         s["too_old"], s["fetched"], s["failed"]))


def is_failure(s):
    return s["listed"] == 0 and s["failed"] > 0 or (s["fetched"] == 0 and s["failed"] > 0)


def _out_name(slug):
    return "workday_" + re.sub(r"[^A-Za-z0-9]+", "_", slug).strip("_") + ".json"


def main():
    p = argparse.ArgumentParser(description="Two-pass Workday careers fetch")
    p.add_argument("--fetch", action="store_true")
    p.add_argument("--url", help="one Workday board or job URL")
    p.add_argument("--name", default="", help="company display name")
    p.add_argument("--config", help="scan-config.json: fetch every active boards.workday entry")
    p.add_argument("--out", help="output file (with --url)")
    p.add_argument("--out-dir", help="output folder (with --config)")
    p.add_argument("--seen", help="seen-urls.txt; seen jobs skip pass 2")
    p.add_argument("--query", action="append")
    p.add_argument("--limit", type=int, help="max detail fetches per board")
    p.add_argument("--max-age-days", type=int, default=7,
                   help="skip rows Workday says are older than this before pass 2 (default 7)")
    p.add_argument("--parse-url")
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args()
    if a.selftest:
        return _selftest()
    if a.parse_url:
        b = parse_board_url(a.parse_url)
        print(json.dumps(b, indent=2) if b else "not a Workday URL")
        return 0 if b else 1
    if not a.fetch or not (a.url or a.config):
        p.error("pass --fetch with --url or --config, or --parse-url, or --selftest")
    seen = None
    if a.seen:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import filters_url
        seen = filters_url.load_seen(a.seen)

    jobs = []
    if a.url:
        jobs.append((a.url, a.name, a.query or DEFAULT_QUERIES, a.out))
    else:
        with open(a.config, encoding="utf-8") as fh:
            cfg = json.load(fh)
        default_q = (cfg.get("tunables") or {}).get("workday_queries") or DEFAULT_QUERIES
        out_dir = a.out_dir or "."
        os.makedirs(out_dir, exist_ok=True)
        for b in (cfg.get("boards") or {}).get("workday") or []:
            if b.get("status") != "active":
                continue
            board = parse_board_url(b.get("url", ""))
            if not board:
                print("workday:%s bad url %r, skipped" % (b.get("slug"), b.get("url")))
                continue
            jobs.append((b["url"], b.get("name", ""), a.query or b.get("queries") or default_q,
                         os.path.join(out_dir, _out_name(board["slug"]))))
    ok, failed = [], []
    for url, name, queries, out in jobs:
        board = fetch_board(url, queries, company=name, seen=seen, limit=a.limit,
                            max_age_days=a.max_age_days)
        if out:
            with open(out, "w", encoding="utf-8") as fh:
                json.dump(board, fh)
        print(summary_line(board["board"], board["stats"]) + (("  -> " + out) if out else ""))
        (failed if is_failure(board["stats"]) else ok).append("workday:" + board["board"])
    if failed:
        print("WARNING: FETCH FAILURE on %s. Report under Errors (site down, blocked, or the "
              "API changed); put them in run_summary.json fetch_failures." % ", ".join(failed))
    print("fetched_ok: " + json.dumps(ok))
    print("fetch_failures: " + json.dumps(failed))
    return 1 if failed and not ok else 0


# --------------------------------------------------------------------------
def _selftest():
    n = 0

    def check(name, got, want):
        nonlocal n
        n += 1
        if got != want:
            print("FAIL %s: got %r want %r" % (name, got, want))
            sys.exit(1)

    b = parse_board_url("https://acme.wd5.myworkdayjobs.com/en-US/Acme_Careers/job/Remote-USA/Data-Analyst_R123")
    check("host style tenant", b["tenant"], "acme")
    check("host style site", b["site"], "Acme_Careers")
    check("host style cxs", b["cxs"], "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/Acme_Careers")
    check("host style board", b["board_url"], "https://acme.wd5.myworkdayjobs.com/Acme_Careers")
    check("no locale", parse_board_url("https://acme.wd1.myworkdayjobs.com/External")["site"], "External")
    s = parse_board_url("https://wd3.myworkdaysite.com/en-US/recruiting/bigbank/Careers/job/NY/BA_JR9")
    check("site style tenant", s["tenant"], "bigbank")
    check("site style cxs", s["cxs"], "https://wd3.myworkdaysite.com/wday/cxs/bigbank/Careers")
    check("site style board", s["board_url"], "https://wd3.myworkdaysite.com/recruiting/bigbank/Careers")
    check("api style", parse_board_url("https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/Ext/jobs")["slug"], "acme/Ext")
    check("not workday", parse_board_url("https://boards.greenhouse.io/acme/jobs/1"), None)
    check("bare host", parse_board_url("https://acme.wd5.myworkdayjobs.com/"), None)
    check("detail api", detail_api_url("https://acme.wd5.myworkdayjobs.com/en-US/Acme_Careers/job/Remote-USA/Data-Analyst_R123"),
          "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/Acme_Careers/job/Remote-USA/Data-Analyst_R123")
    check("detail api needs job", detail_api_url("https://acme.wd5.myworkdayjobs.com/Acme_Careers"), None)

    check("age today", posted_age_days("Posted Today"), 0)
    check("age yesterday", posted_age_days("Posted Yesterday"), 1)
    check("age n", posted_age_days("Posted 3 Days Ago"), 3)
    check("age 30+", posted_age_days("Posted 30+ Days Ago"), 31)
    check("age unknown", posted_age_days(""), None)
    t = date(2026, 12, 1)
    check("day from startDate", posted_day({"startDate": "2026-11-28"}, t), "2026-11-28")
    check("day from postedOn", posted_day({"postedOn": "Posted 2 Days Ago"}, t), "2026-11-29")

    lst = json.dumps({"total": 3, "jobPostings": [
        {"title": "Data Analyst I", "externalPath": "/job/Remote-USA/Data-Analyst-I_R1",
         "locationsText": "Remote USA", "postedOn": "Posted Today"},
        {"title": "Senior Manager, Analytics", "externalPath": "/job/NY/Senior-Manager_R2",
         "locationsText": "New York, NY", "postedOn": "Posted Today"},
        {"title": "Business Analyst", "externalPath": "/job/Chicago/Business-Analyst_R3",
         "locationsText": "Chicago, IL", "postedOn": "Posted 30+ Days Ago"},
        {"title": "no path"}]})
    rows, total = parse_list(lst)
    check("list rows", len(rows), 3)
    check("list total", total, 3)
    det = json.dumps({"jobPostingInfo": {
        "title": "Data Analyst I", "jobDescription": "<p>SQL and Tableau. 0-2 years.</p>",
        "location": "Remote USA", "additionalLocations": ["St. Louis, MO"],
        "startDate": "2026-11-30", "jobReqId": "R1",
        "externalUrl": "https://acme.wd5.myworkdayjobs.com/Acme_Careers/job/Remote-USA/Data-Analyst-I_R1",
        "country": {"descriptor": "United States of America"}},
        "hiringOrganization": {"name": "Acme Corp"}})
    board = parse_board_url("https://acme.wd5.myworkdayjobs.com/Acme_Careers")
    rec = detail_record(board, rows[0], det, today=t)
    check("detail date", rec["datePosted"], "2026-11-30")
    check("detail company from org", rec["company"], "Acme Corp")
    check("detail location", rec["location"], "Remote USA / St. Louis, MO, United States of America")
    check("detail url", rec["url"], "https://acme.wd5.myworkdayjobs.com/Acme_Careers/job/Remote-USA/Data-Analyst-I_R1")
    check("detail name wins", detail_record(board, rows[0], det, company="Acme", today=t)["company"], "Acme")
    check("detail empty", detail_record(board, rows[0], "{}"), None)

    calls = []

    def fake(url, body=None):
        calls.append((url, body))
        if url.endswith("/jobs"):
            return lst if body["offset"] == 0 else json.dumps({"total": 3, "jobPostings": []})
        if url.endswith("_R1"):
            return det
        raise OSError("404")
    out = fetch_board("https://acme.wd5.myworkdayjobs.com/en-US/Acme_Careers", ["analyst"],
                      company="Acme", max_age_days=7, delay=0, log=lambda *_: None,
                      request=fake, today=t,
                      title_reject=lambda title: "senior" in title.lower())
    st = out["stats"]
    check("e2e listed", st["listed"], 3)
    check("e2e title reject", st["title_reject"], 1)
    check("e2e too old", st["too_old"], 1)
    check("e2e fetched", st["fetched"], 1)
    check("e2e post body", calls[0][1], {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "analyst"})
    check("e2e record", out["results"][0]["title"], "Data Analyst I")
    check("e2e not failure", is_failure(st), False)
    check("failure when nothing", is_failure({"listed": 0, "failed": 1, "fetched": 0}), True)
    check("out name", _out_name("acme/Acme_Careers"), "workday_acme_Acme_Careers.json")
    print("SELFTEST PASSED (all %d checks)" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
