#!/usr/bin/env python3
"""Fetch each dashboard job's description and score it against its base resume.

Writes ../match-scores.json (gitignored, derived) and caches JD text under
../jd-cache/ so a resume edit rescores everything without refetching.

  python score_matches.py                 score jobs that have no score yet
  python score_matches.py --limit 150     at most 150 fetches this run
  python score_matches.py --rescore       recompute every score from cached JDs (no network)
  python score_matches.py --refetch       refetch JDs too (slow)
  python score_matches.py --stats         distribution summary
  python score_matches.py --selftest

A job is rescored automatically when its base resume changes (the file stores
each variant's hash). serve.py calls score_pending() in the background, so new
jobs from the daily scan get a score without anyone running this by hand.
"""
import argparse
import collections
import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import os
import sys
import tempfile
import threading
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import resume_match  # noqa: E402

ROOT = os.path.dirname(HERE)
DATA = os.path.join(ROOT, "job-dashboard-data.json")
SCORES = os.path.join(ROOT, "match-scores.json")
CACHE_DIR = os.path.join(ROOT, "jd-cache")
HOST_LIMIT = collections.defaultdict(lambda: 3, {"www.amazon.jobs": 2, "amazon.jobs": 2})
_write_lock = threading.Lock()


def _cache_path(url, cache_dir):
    return os.path.join(cache_dir, hashlib.sha1(url.encode("utf-8")).hexdigest() + ".json")


def read_cached_jd(url, cache_dir=CACHE_DIR):
    try:
        with open(_cache_path(url, cache_dir), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def write_cached_jd(url, rec, cache_dir=CACHE_DIR):
    os.makedirs(cache_dir, exist_ok=True)
    with open(_cache_path(url, cache_dir), "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False)


def load_scores(path=SCORES):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("scores"), dict):
            return d
    except (OSError, ValueError):
        pass
    return {"version": 1, "resumes": {}, "scores": {}}


def save_scores(d, path=SCORES):
    with _write_lock:
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=0, sort_keys=True)
        os.replace(tmp, path)


def compact(scores):
    """{url: [score, est, variant, matched[:8], missing[:8], yoe]} for the page."""
    out = {}
    for u, s in (scores.get("scores") or {}).items():
        out[u] = [s.get("score"), 1 if s.get("est") else 0, s.get("variant", ""),
                  (s.get("matched") or [])[:8], (s.get("missing") or [])[:8], s.get("yoe")]
    return out


def bigtech_companies(root=ROOT):
    try:
        with open(os.path.join(root, "scan-config.json"), encoding="utf-8") as f:
            return [c for c in json.load(f).get("referral_companies", [])]
    except (OSError, ValueError):
        return []


def variant_for(job, big):
    """Same rule as apply_pack.pick_resume when no tailored resume exists."""
    import applications
    co = job.get("company") or ""
    if any(applications.norm(co) == applications.norm(c) or applications.same_company(co, c) for c in big):
        return "bigtech"
    return "startup"


class _Transport:
    """http_get with a per-host concurrency cap and a memo for whole-board Ashby fetches."""

    def __init__(self, get):
        self.get = get
        self.sems = collections.defaultdict(lambda: None)
        self.lock = threading.Lock()
        self.memo = {}

    def _sem(self, host):
        with self.lock:
            if self.sems[host] is None:
                self.sems[host] = threading.Semaphore(HOST_LIMIT[host])
            return self.sems[host]

    def __call__(self, url, **kw):
        memo = "api.ashbyhq.com/posting-api/job-board/" in url
        if memo:
            with self.lock:
                if url in self.memo:
                    return self.memo[url]
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        with self._sem(host):
            r = self.get(url, **kw)
        if memo and r.code == 200:
            with self.lock:
                self.memo[url] = r
        return r


def fetch_jd_cached(url, transport, refetch=False, cache_dir=CACHE_DIR):
    rec = None if refetch else read_cached_jd(url, cache_dir)
    if rec is None:
        import apply_pack
        text, source, _w = apply_pack.fetch_jd(url, transport=transport)
        rec = {"text": text, "source": source, "at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        write_cached_jd(url, rec, cache_dir)
    return rec


def score_one(job, variant, resumes, jd_rec):
    text, _h, have = resumes[variant]
    r = resume_match.score(job.get("title", ""), jd_rec.get("text", ""), text, have)
    r.update(variant=variant, resumeHash=resumes[variant][1], jdSource=jd_rec.get("source", ""), jdChars=len(jd_rec.get("text") or ""),
             at=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    return r


def load_resumes(base_dir=resume_match.BASE_DIR):
    out = {}
    for v in ("startup", "bigtech"):
        text, h = resume_match.load_base(v, base_dir)
        out[v] = (text, h, resume_match.skills_in(text))
    return out


def score_pending(limit=None, rescore=False, refetch=False, workers=8, log=print,
                  data=DATA, scores_path=SCORES, cache_dir=CACHE_DIR, get=None):
    """Score every job missing a current score. Returns (scored, fetched)."""
    if get is None:
        import check_live
        get = check_live.http_get
    with open(data, encoding="utf-8") as f:
        jobs = [j for j in json.load(f) if j.get("url")]
    resumes = load_resumes()
    store = load_scores(scores_path)
    hashes = {v: resumes[v][1] for v in resumes}
    big = bigtech_companies()

    todo = []
    for j in jobs:
        v = variant_for(j, big)
        cur = store["scores"].get(j["url"])
        if rescore or refetch or cur is None or cur.get("variant") != v or cur.get("resumeHash") != hashes[v]:
            todo.append((j, v))
    need_fetch = [t for t in todo if refetch or read_cached_jd(t[0]["url"], cache_dir) is None]
    if limit is not None and len(need_fetch) > limit:
        keep = {id(t[0]) for t in need_fetch[:limit]}
        todo = [t for t in todo if id(t[0]) in keep or t not in need_fetch]
    if not todo:
        return 0, 0
    log("scoring %d job(s), %d need a JD fetch" % (len(todo), min(len(need_fetch), limit or len(need_fetch))))
    transport = _Transport(get)
    done, fetched = [0], [0]

    def work(t):
        j, v = t
        had = read_cached_jd(j["url"], cache_dir) is not None and not refetch
        rec = fetch_jd_cached(j["url"], transport, refetch, cache_dir)
        if not had:
            fetched[0] += 1
        return j["url"], score_one(j, v, resumes, rec)

    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for i, fut in enumerate(cf.as_completed([ex.submit(work, t) for t in todo]), 1):
            try:
                url, s = fut.result()
            except Exception as e:  # noqa: BLE001 -- one bad posting must not stop the batch
                log("  ! %s" % e)
                continue
            store["scores"][url] = s
            done[0] += 1
            if i % 50 == 0:
                save_scores(store, scores_path)
                log("  %d/%d" % (i, len(todo)))
    store["resumes"] = hashes
    live = {j["url"] for j in jobs}
    store["scores"] = {u: s for u, s in store["scores"].items() if u in live}
    save_scores(store, scores_path)
    return done[0], fetched[0]


def stats(scores_path=SCORES):
    s = load_scores(scores_path)["scores"]
    real = [x["score"] for x in s.values() if not x.get("est")]
    est = [x["score"] for x in s.values() if x.get("est")]
    print("scored %d (%d from JD text, %d title-only estimates)" % (len(s), len(real), len(est)))
    for lo, hi in ((85, 101), (75, 85), (65, 75), (50, 65), (0, 50)):
        print("  %3d-%-3d  JD %4d   est %4d" % (lo, hi - 1, sum(lo <= x < hi for x in real), sum(lo <= x < hi for x in est)))
    print("JD sources:", collections.Counter(x.get("jdSource") for x in s.values()).most_common())


def _selftest():
    import check_live
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    # Synthetic base resumes, so the test runs without the private ones on disk.
    global load_resumes
    real_load = load_resumes
    fake_text = "Python FastAPI React TypeScript PostgreSQL AWS Docker LangChain RAG LLM agents"

    def load_resumes(base_dir=None):  # noqa: F811
        return {v: (fake_text, "h-" + v, resume_match.skills_in(fake_text)) for v in ("startup", "bigtech")}

    tmp = tempfile.mkdtemp()
    data = os.path.join(tmp, "data.json")
    jobs = [{"url": "https://boards.greenhouse.io/acme/jobs/1", "title": "Software Engineer", "company": "Acme"},
            {"url": "https://www.metacareers.com/profile/job_details/9", "title": "Software Engineer", "company": "Meta"}]
    with open(data, "w") as f:
        json.dump(jobs, f)
    calls = []

    def fake_get(url, **kw):
        calls.append(url)
        if "greenhouse" in url:
            body = json.dumps({"content": "&lt;p&gt;Requirements&lt;/p&gt;&lt;ul&gt;&lt;li&gt;2+ years of experience with Python, FastAPI, React, TypeScript, AWS, LLMs&lt;/li&gt;&lt;/ul&gt;"})
            return check_live.Resp(200, url, body)
        return check_live.Resp(200, url, "<html><body>loading</body></html>")

    sp, cd = os.path.join(tmp, "s.json"), os.path.join(tmp, "c")
    n, fetched = score_pending(data=data, scores_path=sp, cache_dir=cd, get=fake_get, log=lambda *_: None)
    st = load_scores(sp)
    check("both scored", n, 2)
    check("both fetched", fetched, 2)
    gh = st["scores"][jobs[0]["url"]]
    check("greenhouse scored from JD", (gh["est"], gh["score"] >= 80, gh["yoe"]), (False, True, 2))
    check("meta is bigtech variant", st["scores"][jobs[1]["url"]]["variant"], "bigtech")
    check("meta is estimate", st["scores"][jobs[1]["url"]]["est"], True)
    calls.clear()
    check("second run is a no-op", score_pending(data=data, scores_path=sp, cache_dir=cd, get=fake_get, log=lambda *_: None), (0, 0))
    check("no network on no-op", calls, [])
    check("rescore uses cache", score_pending(rescore=True, data=data, scores_path=sp, cache_dir=cd, get=fake_get, log=lambda *_: None), (2, 0))
    check("compact shape", compact(st)[jobs[0]["url"]][:3], [gh["score"], 0, "startup"])
    with open(data, "w") as f:
        json.dump(jobs[:1], f)
    score_pending(rescore=True, data=data, scores_path=sp, cache_dir=cd, get=fake_get, log=lambda *_: None)
    check("dropped jobs pruned", list(load_scores(sp)["scores"]), [jobs[0]["url"]])
    load_resumes = real_load
    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--rescore", action="store_true")
    ap.add_argument("--refetch", action="store_true")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    if a.stats:
        stats()
        return 0
    n, fetched = score_pending(a.limit, a.rescore, a.refetch, a.workers)
    print("scored %d, fetched %d JD(s)" % (n, fetched))
    return 0


if __name__ == "__main__":
    sys.exit(main())
