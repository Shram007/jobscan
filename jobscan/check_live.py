#!/usr/bin/env python3
"""check_live.py: is this job posting still open?

Stdlib only. Imported by serve.py (POST /api/check-live) and runnable on its own.

Why this is not just "fetch the URL and look at the status code"
----------------------------------------------------------------
Measured on real dashboard URLs (2026-09-20), the public page's HTTP status is
only a trustworthy signal on a few sites:

  amazon.jobs          page 404 = closed, and it matched Amazon's own search
                       listing 117 for 117 live and 64 for 64 dead. BUT when it
                       is hammered it serves "Server Busy" as HTTP 200, so a 200
                       only counts if the page really is a job page.
  Greenhouse, Workable the PAGE returns 200 for a closed job. The public JSON
                       API returns 404. So probe the API, not the page.
  Ashby                page is a 200 shell for everything, and there is no
                       per-job API. Membership in the board listing is the signal.
  Lever, SmartRecr.    per-job API, 200 open / 404 closed.
  Meta, Cisco, TikTok, Salesforce, Google, Microsoft, Workday and others
                       answer 200, 400, 403, 410 or 422 regardless of the job
                       (bot walls, SPAs, redirects to a search page).
                       Trusting those codes would delete live jobs.

So each site gets a small adapter that uses the one signal proven to work for it,
and every other site is reported "unknown" and left alone. A job is only ever
called "expired" on positive evidence, never because a request merely failed.

Adding a site: write a function check_xxx(key) returning evidence via _ev(), add
a case to classify(), register it in ADAPTERS. About 10 lines. Use
`python check_live.py --survey URL URL ...` to see what a site answers first.

Usage
-----
  python check_live.py URL [URL ...]
  python check_live.py --file ../job-dashboard-data.json [--company Amazon] [--host amazon.jobs] [--json out.json]
  python check_live.py --selftest
"""
import argparse
import collections
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_DATA = os.path.join(HERE, "..", "job-dashboard-data.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

ACTIVE, EXPIRED, UNKNOWN = "active", "expired", "unknown"

# Concurrent requests allowed per host, and the minimum gap between them.
HOST_CONCURRENCY = {"www.amazon.jobs": 3, "amazon.jobs": 3}
HOST_MIN_GAP = {"www.amazon.jobs": 0.25, "amazon.jobs": 0.25}
DEFAULT_CONCURRENCY = 6
BOARD_TTL = 300  # seconds a fetched Ashby board listing is reused


# ── transport ────────────────────────────────────────────────────────────────

class Resp(object):
    __slots__ = ("code", "url", "body", "retry_after", "err")

    def __init__(self, code, url, body="", retry_after=None, err=""):
        self.code, self.url, self.body = code, url, body
        self.retry_after, self.err = retry_after, err


def http_get(url, timeout=20, headers=None, max_bytes=400000):
    """One GET, redirects followed. Never raises; code is -1 on a network error."""
    h = {"User-Agent": UA, "Accept": "*/*"}
    if headers:
        h.update(headers)
    try:
        r = urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=timeout)
        body = r.read(max_bytes).decode("utf-8", "replace")
        return Resp(r.status, r.geturl(), body)
    except urllib.error.HTTPError as e:
        try:
            body = e.read(max_bytes).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        ra = e.headers.get("Retry-After") if e.headers else None
        return Resp(e.code, url, body, ra)
    except Exception as e:  # noqa: BLE001  DNS, timeout, TLS, reset
        return Resp(-1, url, "", None, "%s: %s" % (type(e).__name__, e))


_TRANSPORT = http_get      # swapped by the selftest
_SLEEP = time.sleep        # swapped by the selftest

_sem_lock = threading.Lock()
_sems = {}
_gap_lock = threading.Lock()
_last_hit = {}


def _host_of(url):
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower()
    except ValueError:
        return ""


def _fetch(url, **kw):
    """Transport call that respects the per-host concurrency and spacing."""
    host = _host_of(url)
    with _sem_lock:
        sem = _sems.get(host)
        if sem is None:
            sem = _sems[host] = threading.Semaphore(HOST_CONCURRENCY.get(host, DEFAULT_CONCURRENCY))
    with sem:
        gap = HOST_MIN_GAP.get(host, 0)
        if gap:
            with _gap_lock:
                wait = _last_hit.get(host, 0) + gap - time.time()
                _last_hit[host] = time.time() + max(wait, 0)
            if wait > 0:
                _SLEEP(wait)
        return _TRANSPORT(url, **kw)


def _fetch_retry(url, attempts=3, transient=None, **kw):
    """Retry network errors, 429 and 5xx (and anything `transient` flags) with
    backoff. Returns the last response either way."""
    r = None
    for i in range(attempts):
        r = _fetch(url, **kw)
        bad = r.code in (-1, 429, 500, 502, 503, 504) or (transient is not None and transient(r))
        if not bad:
            return r
        if i < attempts - 1:
            delay = 1.5 * (i + 1)
            try:
                if r.retry_after:
                    delay = max(delay, min(float(r.retry_after), 10))
            except ValueError:
                pass
            _SLEEP(delay)
    return r


# ── evidence ─────────────────────────────────────────────────────────────────

def _ev(verdict, ats, key, method, checked_url, code=None, note="", listed=None):
    """boardUrl and listedCount keep the names the dashboard and the audit log
    already use. boardUrl is simply "the URL that was asked"."""
    return {"verdict": verdict, "ats": ats, "key": key, "method": method,
            "boardUrl": checked_url, "code": code, "listedCount": listed, "note": note}


# ── URL classification ───────────────────────────────────────────────────────

def classify(url):
    """Return (ats, key_tuple) or None when no adapter covers this URL."""
    try:
        u = urllib.parse.urlparse(url)
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    parts = [p for p in u.path.split("/") if p]
    qs = urllib.parse.parse_qs(u.query)

    if host == "jobs.ashbyhq.com" and len(parts) >= 2:
        return "ashby", (parts[0], parts[1])

    if host.endswith("greenhouse.io"):
        if "jobs" in parts:
            i = parts.index("jobs")
            if i >= 1 and i + 1 < len(parts) and parts[i + 1].isdigit():
                return "greenhouse", (parts[i - 1], parts[i + 1])
        if parts[:2] == ["embed", "job_app"] and qs.get("for") and qs.get("token"):
            return "greenhouse", (qs["for"][0], qs["token"][0])
        return None

    if host == "jobs.lever.co" and len(parts) >= 2 and re.match(r"^[0-9a-fA-F-]{30,40}$", parts[1]):
        return "lever", (parts[0], parts[1])

    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com") and len(parts) >= 2:
        m = re.match(r"^(\d{6,})", parts[1])
        if m:
            return "smartrecruiters", (parts[0], m.group(1))

    if host == "apply.workable.com" and len(parts) >= 3 and parts[1] == "j":
        return "workable", (parts[0], parts[2])

    if host in ("www.amazon.jobs", "amazon.jobs"):
        m = re.search(r"/jobs/(\d+)", u.path)
        if m:
            return "amazon", (m.group(1),)

    return None


# ── adapters ─────────────────────────────────────────────────────────────────

def _by_api_status(ats, key, api_url):
    """Per-job JSON API: 200 open, 404 or 410 closed, anything else unknown."""
    r = _fetch_retry(api_url, headers={"Accept": "application/json"})
    if r.code == 200:
        return _ev(ACTIVE, ats, key, "api-status", api_url, 200)
    if r.code in (404, 410):
        return _ev(EXPIRED, ats, key, "api-status", api_url, r.code,
                   "job API says the posting no longer exists")
    return _ev(UNKNOWN, ats, key, "api-status", api_url, r.code,
               "could not tell (HTTP %s %s)" % (r.code, r.err))


def check_greenhouse(key):
    slug, jid = key
    return _by_api_status("greenhouse", key, "https://boards-api.greenhouse.io/v1/boards/%s/jobs/%s"
                          % (urllib.parse.quote(slug), urllib.parse.quote(jid)))


def check_lever(key):
    slug, jid = key
    return _by_api_status("lever", key, "https://api.lever.co/v0/postings/%s/%s"
                          % (urllib.parse.quote(slug), urllib.parse.quote(jid)))


def check_smartrecruiters(key):
    co, jid = key
    return _by_api_status("smartrecruiters", key, "https://api.smartrecruiters.com/v1/companies/%s/postings/%s"
                          % (urllib.parse.quote(co), urllib.parse.quote(jid)))


def check_workable(key):
    slug, code = key
    return _by_api_status("workable", key, "https://apply.workable.com/api/v2/accounts/%s/jobs/%s"
                          % (urllib.parse.quote(slug), urllib.parse.quote(code)))


# Ashby has no per-job endpoint, so fetch the whole board once and test membership.
_cache_lock = threading.Lock()
_cache = {}
_key_locks = {}


def _ashby_board(slug):
    """(board_url, set_of_listed_ids_or_None, http_code), cached for BOARD_TTL."""
    with _cache_lock:
        ent = _cache.get(slug)
        if ent and time.time() - ent[0] < BOARD_TTL:
            return ent[1]
        lk = _key_locks.setdefault(slug, threading.Lock())
    with lk:
        with _cache_lock:
            ent = _cache.get(slug)
            if ent and time.time() - ent[0] < BOARD_TTL:
                return ent[1]
        url = "https://api.ashbyhq.com/posting-api/job-board/" + urllib.parse.quote(slug)
        # Boards with full descriptions run to several MB. A body cut short by the
        # read cap fails to parse and is reported unknown, never expired.
        r = _fetch_retry(url, headers={"Accept": "application/json"}, max_bytes=30000000)
        ids = None
        if r.code == 200:
            try:
                d = json.loads(r.body)
                if isinstance(d.get("jobs"), list):
                    ids = set(str(j.get("id")) for j in d["jobs"] if j.get("isListed") is not False)
            except ValueError:
                ids = None
        result = (url, ids, r.code)
        with _cache_lock:
            _cache[slug] = (time.time(), result)
        return result


def check_ashby(key):
    slug, jid = key
    url, ids, code = _ashby_board(slug)
    if ids is None:
        return _ev(UNKNOWN, "ashby", key, "board-listing", url, code, "board unreadable")
    if not ids:
        return _ev(UNKNOWN, "ashby", key, "board-listing", url, code,
                   "board lists 0 postings, not trusted as evidence", 0)
    if jid in ids:
        return _ev(ACTIVE, "ashby", key, "board-listing", url, code, "", len(ids))
    return _ev(EXPIRED, "ashby", key, "board-listing", url, code,
               "not among the %d postings the board lists" % len(ids), len(ids))


# Amazon: the page status is real (404 = closed) but the site answers overload with
# a 200 "Server Busy" page, so a 200 must contain the job page's own markers.
_AMZ_LIVE = ("apply-button", "og:title")


def _amz_is_job_page(body):
    return all(m in body for m in _AMZ_LIVE)


def _amz_busy(r):
    return r.code == 200 and not _amz_is_job_page(r.body) and "Server Busy" in r.body


_canary = {"at": 0.0, "ok": False, "why": ""}
_canary_lock = threading.Lock()


def _amazon_canary():
    """Before believing any Amazon 404, prove Amazon is serving a job it lists as
    live right now. If it is not, we are being blocked and every 404 is suspect."""
    with _canary_lock:
        if time.time() - _canary["at"] < 300:
            return _canary["ok"], _canary["why"]
        ok, why = False, ""
        r = _fetch_retry("https://www.amazon.jobs/en/search.json?base_query=software+engineer"
                         "&country=USA&sort=recent&result_limit=1",
                         headers={"Accept": "application/json"})
        path = None
        if r.code == 200:
            try:
                path = (json.loads(r.body).get("jobs") or [{}])[0].get("job_path")
            except ValueError:
                path = None
        if not path:
            why = "amazon search listing unreachable (HTTP %s)" % r.code
        else:
            p = _fetch_retry("https://www.amazon.jobs" + path, transient=_amz_busy)
            if p.code == 200 and _amz_is_job_page(p.body):
                ok = True
            else:
                why = "a listed live job returned HTTP %s, amazon.jobs is blocking or throttling" % p.code
        _canary.update(at=time.time(), ok=ok, why=why)
        return ok, why


def check_amazon(key, url):
    (jid,) = key
    ok, why = _amazon_canary()
    page = re.sub(r"^https?://(www\.)?amazon\.jobs", "https://www.amazon.jobs", url.split("#")[0])
    if not ok:
        return _ev(UNKNOWN, "amazon", key, "page-status", page, None, "canary failed: " + why)
    r = _fetch_retry(page, transient=_amz_busy)
    if r.code == 200 and _amz_is_job_page(r.body):
        return _ev(ACTIVE, "amazon", key, "page-status", page, 200)
    if r.code == 404:
        _SLEEP(1.0)
        r2 = _fetch_retry(page, transient=_amz_busy)
        if r2.code == 404:
            return _ev(EXPIRED, "amazon", key, "page-status", page, 404,
                       "HTTP 404 on two requests while amazon.jobs was serving a listed job normally")
        if r2.code == 200 and _amz_is_job_page(r2.body):
            return _ev(ACTIVE, "amazon", key, "page-status", page, 200, "first request 404, second 200")
        return _ev(UNKNOWN, "amazon", key, "page-status", page, r2.code, "404 then HTTP %s, not conclusive" % r2.code)
    if r.code == 200:
        return _ev(UNKNOWN, "amazon", key, "page-status", page, 200,
                   "HTTP 200 but no job markers (busy page or layout change)")
    return _ev(UNKNOWN, "amazon", key, "page-status", page, r.code, "could not tell (HTTP %s %s)" % (r.code, r.err))


ADAPTERS = {
    "greenhouse": lambda key, url: check_greenhouse(key),
    "lever": lambda key, url: check_lever(key),
    "smartrecruiters": lambda key, url: check_smartrecruiters(key),
    "workable": lambda key, url: check_workable(key),
    "ashby": lambda key, url: check_ashby(key),
    "amazon": check_amazon,
}


# ── public API ───────────────────────────────────────────────────────────────

def check_url(url):
    """Evidence dict for one URL. Never raises."""
    url = (url or "").strip()
    c = classify(url) if url else None
    if not c:
        return _ev(UNKNOWN, None, None, "unsupported", None, None,
                   "no adapter for this site, left alone")
    ats, key = c
    try:
        return ADAPTERS[ats](key, url)
    except Exception as e:  # noqa: BLE001  one bad job must not sink a run
        return _ev(UNKNOWN, ats, key, "error", None, None, "%s: %s" % (type(e).__name__, e))


def check_many(urls, workers=8):
    """Evidence per URL, in input order. Duplicate URLs are checked once."""
    uniq = list(collections.OrderedDict.fromkeys(urls))
    with ThreadPoolExecutor(max_workers=max(1, min(workers, 16))) as ex:
        done = dict(zip(uniq, ex.map(check_url, uniq)))
    out = []
    for u in urls:
        e = dict(done[u])
        e["url"] = u
        out.append(e)
    return out


# ── CLI ──────────────────────────────────────────────────────────────────────

def _say(s=""):
    if sys.stdout is not None:
        sys.stdout.write(s + "\n")


def _survey(urls):
    """What does each site actually answer? Used before writing a new adapter."""
    for u in urls:
        r = http_get(u, max_bytes=60000)
        _say("%s  HTTP %s  final=%s  bytes=%d" % (u[:70], r.code, r.url[:60], len(r.body)))


def _summarise(results, jobs_by_url):
    by = collections.Counter((r["ats"] or "unsupported", r["verdict"]) for r in results)
    _say("%-16s %7s %8s %8s" % ("site", "active", "expired", "unknown"))
    for site in sorted(set(k[0] for k in by)):
        _say("%-16s %7d %8d %8d" % (site, by[(site, ACTIVE)], by[(site, EXPIRED)], by[(site, UNKNOWN)]))
    exp = [r for r in results if r["verdict"] == EXPIRED]
    if exp:
        _say("\nExpired (%d):" % len(exp))
        for r in exp:
            j = jobs_by_url.get(r["url"], {})
            _say("  %-14s %s  %s" % ((j.get("company") or "")[:14], (j.get("title") or "")[:60], r["url"]))
    unk = [r for r in results if r["verdict"] == UNKNOWN and r["method"] != "unsupported"]
    if unk:
        _say("\nCould not tell (%d), these are left alone:" % len(unk))
        for r in unk[:25]:
            _say("  %s  %s" % (r["url"], r["note"]))


def main(argv=None):
    p = argparse.ArgumentParser(description="Check whether job postings are still open")
    p.add_argument("urls", nargs="*")
    p.add_argument("--file", help="dashboard data JSON (a list of jobs with url fields)")
    p.add_argument("--company", help="only jobs whose company contains this text")
    p.add_argument("--host", help="only jobs whose URL contains this text")
    p.add_argument("--workers", type=int, default=8)
    p.add_argument("--json", help="write full results to this file")
    p.add_argument("--survey", action="store_true", help="print raw status per URL, no verdicts")
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args(argv)
    if a.selftest:
        return _selftest()
    jobs = {}
    urls = list(a.urls)
    if a.file:
        with open(a.file, "r", encoding="utf-8") as f:
            data = json.load(f)
        for j in (data if isinstance(data, list) else data.get("jobs", [])):
            u = j.get("url")
            if not u:
                continue
            if a.company and a.company.lower() not in (j.get("company") or "").lower():
                continue
            if a.host and a.host.lower() not in u.lower():
                continue
            jobs[u] = j
            urls.append(u)
    if not urls:
        p.error("give URLs or --file")
    if a.survey:
        _survey(urls)
        return 0
    t0 = time.time()
    results = check_many(urls, a.workers)
    _say("Checked %d URL(s) in %.1fs\n" % (len(results), time.time() - t0))
    _summarise(results, jobs)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=1)
    return 0


# ── selftest (offline, fake transport) ───────────────────────────────────────

def _selftest():
    global _TRANSPORT, _SLEEP
    fails = []

    def check(name, got, want):
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    real_t, real_s = _TRANSPORT, _SLEEP
    _SLEEP = lambda s: None

    # classification, including the URL shapes the dashboard really holds
    check("gh job-boards", classify("https://job-boards.greenhouse.io/hightouch/jobs/4620430004"), ("greenhouse", ("hightouch", "4620430004")))
    check("gh gh_jid suffix", classify("https://job-boards.greenhouse.io/chime/jobs/8578967002?gh_jid=8578967002"), ("greenhouse", ("chime", "8578967002")))
    check("gh embed", classify("https://boards.greenhouse.io/embed/job_app?for=acme&token=123"), ("greenhouse", ("acme", "123")))
    check("gh no id", classify("https://boards.greenhouse.io/acme"), None)
    check("ashby application url", classify("https://jobs.ashbyhq.com/Lightfield/9a7ef2f9-577a-4242-b884-719e3cdf4420/application?embed=true"), ("ashby", ("Lightfield", "9a7ef2f9-577a-4242-b884-719e3cdf4420")))
    check("lever", classify("https://jobs.lever.co/zoox/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"), ("lever", ("zoox", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")))
    check("lever board page", classify("https://jobs.lever.co/zoox"), None)
    check("smartrecruiters slug suffix", classify("https://jobs.smartrecruiters.com/ServiceNow/744000141804089-software-engineer"), ("smartrecruiters", ("ServiceNow", "744000141804089")))
    check("workable", classify("https://apply.workable.com/szns/j/D24DE0E111/"), ("workable", ("szns", "D24DE0E111")))
    check("amazon www", classify("https://www.amazon.jobs/en/jobs/10487545/software-development-engineer-amazon-msk"), ("amazon", ("10487545",)))
    check("amazon bare host", classify("https://amazon.jobs/en/jobs/3111761/software-engineer-i"), ("amazon", ("3111761",)))
    check("unsupported host", classify("https://www.metacareers.com/jobs/123"), None)
    check("garbage", classify("not a url"), None)

    def fake(routes, log=None):
        def t(url, **kw):
            if log is not None:
                log.append(url)
            for prefix, resp in routes:
                if url.startswith(prefix):
                    r = resp.pop(0) if isinstance(resp, list) and len(resp) > 1 else (resp[0] if isinstance(resp, list) else resp)
                    return r
            return Resp(-1, url, "", None, "no route")
        return t

    JOBPAGE = '<meta property="og:title" content="x"><a class="apply-button">'

    # API status adapters
    _TRANSPORT = fake([("https://boards-api.greenhouse.io/v1/boards/a/jobs/1", Resp(200, "", "{}")),
                       ("https://boards-api.greenhouse.io/v1/boards/a/jobs/2", Resp(404, "")),
                       ("https://boards-api.greenhouse.io/v1/boards/a/jobs/3", Resp(403, ""))])
    check("gh 200 active", check_url("https://job-boards.greenhouse.io/a/jobs/1")["verdict"], ACTIVE)
    check("gh 404 expired", check_url("https://job-boards.greenhouse.io/a/jobs/2")["verdict"], EXPIRED)
    check("gh 403 unknown, never expired", check_url("https://job-boards.greenhouse.io/a/jobs/3")["verdict"], UNKNOWN)

    # retry: a 503 then a 200 must end up active
    _TRANSPORT = fake([("https://api.lever.co/", [Resp(503, ""), Resp(200, "", "{}")])])
    check("503 then 200 retries to active", check_url("https://jobs.lever.co/z/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")["verdict"], ACTIVE)

    # network failure is unknown, not expired
    _TRANSPORT = fake([])
    check("network error is unknown", check_url("https://jobs.lever.co/z/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")["verdict"], UNKNOWN)

    # ashby board membership
    _cache.clear()
    board = json.dumps({"jobs": [{"id": "j1"}, {"id": "j2", "isListed": False}]})
    calls = []
    _TRANSPORT = fake([("https://api.ashbyhq.com/", Resp(200, "", board))], calls)
    check("ashby listed is active", check_url("https://jobs.ashbyhq.com/co/j1")["verdict"], ACTIVE)
    check("ashby unlisted is expired", check_url("https://jobs.ashbyhq.com/co/j2")["verdict"], EXPIRED)
    check("ashby absent is expired", check_url("https://jobs.ashbyhq.com/co/j9")["verdict"], EXPIRED)
    check("ashby board fetched once", len(calls), 1)
    _cache.clear()
    _TRANSPORT = fake([("https://api.ashbyhq.com/", Resp(200, "", json.dumps({"jobs": []})))])
    check("ashby empty board is unknown", check_url("https://jobs.ashbyhq.com/co/j1")["verdict"], UNKNOWN)
    _cache.clear()
    _TRANSPORT = fake([("https://api.ashbyhq.com/", Resp(200, "", board[:-9]))])
    check("ashby truncated board is unknown, not expired", check_url("https://jobs.ashbyhq.com/co/j9")["verdict"], UNKNOWN)
    _cache.clear()
    _TRANSPORT = fake([("https://api.ashbyhq.com/", Resp(404, ""))])
    check("ashby board 404 is unknown", check_url("https://jobs.ashbyhq.com/co/j1")["verdict"], UNKNOWN)
    _cache.clear()

    # amazon
    def amz(routes):
        _canary.update(at=0.0, ok=False, why="")
        return fake([("https://www.amazon.jobs/en/search.json", Resp(200, "", json.dumps({"jobs": [{"job_path": "/en/jobs/1/live"}]}))),
                     ("https://www.amazon.jobs/en/jobs/1/live", Resp(200, "", JOBPAGE))] + routes)
    U = "https://www.amazon.jobs/en/jobs/2/dead-job"
    _TRANSPORT = amz([("https://www.amazon.jobs/en/jobs/2/", Resp(404, "", "shell"))])
    check("amazon 404 twice is expired", check_url(U)["verdict"], EXPIRED)
    _TRANSPORT = amz([("https://www.amazon.jobs/en/jobs/2/", Resp(200, "", JOBPAGE))])
    check("amazon 200 with markers is active", check_url(U)["verdict"], ACTIVE)
    _TRANSPORT = amz([("https://www.amazon.jobs/en/jobs/2/", [Resp(200, "", "Server Busy"), Resp(200, "", JOBPAGE)])])
    check("amazon Server Busy then page is active", check_url(U)["verdict"], ACTIVE)
    _TRANSPORT = amz([("https://www.amazon.jobs/en/jobs/2/", Resp(200, "", "Server Busy"))])
    check("amazon Server Busy forever is unknown, not active", check_url(U)["verdict"], UNKNOWN)
    _TRANSPORT = amz([("https://www.amazon.jobs/en/jobs/2/", [Resp(404, ""), Resp(200, "", JOBPAGE)])])
    check("amazon flaky 404 then 200 is active", check_url(U)["verdict"], ACTIVE)
    # canary: if a listed live job does not load, no 404 may be believed
    _canary.update(at=0.0, ok=False, why="")
    _TRANSPORT = fake([("https://www.amazon.jobs/en/search.json", Resp(200, "", json.dumps({"jobs": [{"job_path": "/en/jobs/1/live"}]}))),
                       ("https://www.amazon.jobs/en/jobs/", Resp(404, "", "shell"))])
    ev = check_url(U)
    check("amazon canary failure gives unknown", ev["verdict"], UNKNOWN)
    check("amazon canary failure says why", "canary failed" in ev["note"], True)

    # unsupported site is left alone
    _TRANSPORT = fake([])
    check("unsupported is unknown", check_url("https://www.metacareers.com/jobs/1")["method"], "unsupported")

    # check_many keeps order, dedupes, tags the url
    calls = []
    _TRANSPORT = fake([("https://boards-api.greenhouse.io/", Resp(200, "", "{}"))], calls)
    res = check_many(["https://job-boards.greenhouse.io/a/jobs/1", "https://x.example/1", "https://job-boards.greenhouse.io/a/jobs/1"])
    check("many: order + url", [r["url"] for r in res], ["https://job-boards.greenhouse.io/a/jobs/1", "https://x.example/1", "https://job-boards.greenhouse.io/a/jobs/1"])
    check("many: dedupes fetches", len(calls), 1)

    _TRANSPORT, _SLEEP = real_t, real_s
    _canary.update(at=0.0, ok=False, why="")
    _cache.clear()
    if fails:
        _say("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            _say("  " + f)
        return 1
    _say("SELFTEST PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
