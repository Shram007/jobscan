#!/usr/bin/env python3
"""Ranked "apply next" queue: what to apply to, in what order, in the time you have.

Ranks roles you have not applied to by their resume match score (0-100, from
score_matches.py against the base resume that would be sent), in two sections:
referral companies first, then everyone else. It never touches the scan or the
dashboard's job list, only this queue. Application counts say how much time you
had, not what is worth finding, so nothing here uses them to demote a source.
Config lives in ../queue-config.json:

  min_score          only roles scoring at least this (title-only estimates never qualify
                     unless include_estimates is true)
  per_company_cap    max roles per company
  min_match          optional old grade floor (Strong/Good/Partial), unset = off

Rank inside a section = match score + H-1B sponsorship bonus (sponsors.py: strong +15,
some +10, few +5, none -10; unknown 0). The bonus only reorders; the min_score gate
uses the raw match score. Ties break on a priority that favours fresh postings, quick
application forms, a tailored resume already on disk and title keywords:

  priority = match grade + freshness + ease of the application form
             + tailored resume ready + referral company + title-keyword boosts

At a referral company with a named referrer and no ask logged yet, the item's action
is "ask": ask for the referral before applying (a referred application converts far
better than a cold one). The ask is logged as a referral_ask event in applications.db;
after that the item goes back to "apply", and the digest flags asks with no
application after a few days.

Eligible: status pending, not in Not-a-Fit, not known-expired (latest Check-active
verdict), not at an excluded company, posted within max_age_days, match grade at
least min_match (unset = no floor). At most per_company_cap roles per company so
one employer's duplicate reqs cannot fill the list.

Each item carries an estimated effort in minutes (form length by ATS, plus tailoring
time when no tailored resume exists). --minutes N fills a session that fits in N.

  python apply_queue.py [--limit 10] [--minutes 30] [--json] [--no-sheet]
  python apply_queue.py --prepare 5    build apply packs for the top 5 ahead of time
  python apply_queue.py --selftest
"""
import argparse
import collections
import datetime as dt
import json
import os
import re
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import applications  # noqa: E402
import candidate  # noqa: E402
from filters import normalize_url  # noqa: E402

ROOT = os.path.dirname(HERE)
CONFIG_PATH = os.path.join(ROOT, "queue-config.json")
CHECK_LOG = os.path.join(ROOT, "check-active-log.jsonl")

GRADE_ORDER = {"partial": 0, "good": 1, "strong": 2}

DEFAULT_CONFIG = {
    "max_age_days": 45, "per_company_cap": 2, "min_match": None, "min_score": None,
    "include_estimates": False,
    "weights": {"match": {"strong": 30, "good": 18, "partial": 8}, "freshness_max": 25, "ease_max": 15,
                "resume_ready": 12, "referral": 8, "title_boost_each": 3, "title_boost_max": 12,
                "fit_max": 30, "fit_unknown": 0.4,
                "sponsor": {"strong": 15, "some": 10, "few": 5, "none": -10}},
    "sponsor_tiers": {"strong": 50, "some": 5, "few": 1},
    "minutes_to_ask_referral": 3,
    "title_boost_keywords": [],
    "minutes_by_ats": {"ashby": 5, "lever": 5, "greenhouse": 5, "other": 12},
    "minutes_to_tailor": 15,
}

ATS_HOSTS = (("ashbyhq.com", "ashby"), ("lever.co", "lever"), ("greenhouse.io", "greenhouse"),
             ("smartrecruiters.com", "smartrecruiters"), ("workatastartup.com", "workatastartup"),
             ("workable.com", "workable"), ("icims.com", "icims"), ("myworkdayjobs.com", "workday"))


def load_config(path=None):
    try:
        with open(path or CONFIG_PATH, encoding="utf-8") as f:
            user = json.load(f)
    except (OSError, ValueError):
        user = {}
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    return cfg


def ats_of(url):
    host = (urllib.parse.urlparse(url or "").hostname or "").lower()
    for frag, name in ATS_HOSTS:
        if host.endswith(frag):
            return name
    return "other"


def _grade(match):
    m = re.sub(r"[^a-z]", "", str(match or "").lower())
    return m if m in ("strong", "good", "partial") else "partial"


def _job_date(j):
    for k in ("postedDate", "discoveredDate"):
        v = (j.get(k) or "")[:10]
        if re.match(r"^\d{4}-\d{2}-\d{2}$", v):
            return dt.date.fromisoformat(v)
    return None


CLOUD_CHECK_LOG = os.path.join(ROOT, "check-active-cloud.jsonl")


def all_verdicts(root=ROOT):
    """Check-active verdicts from the dashboard's own log plus the cloud scan's
    (check-active-cloud.jsonl, committed to git). Newest entry per URL wins."""
    out = {}
    for name in ("check-active-cloud.jsonl", "check-active-log.jsonl"):
        out.update(_verdicts_with_ts(os.path.join(root, name)))
    best = {}
    for (u, _ts), v in sorted(out.items(), key=lambda kv: kv[0][1]):
        best[u] = v
    return best


def _verdicts_with_ts(path):
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("url") and e.get("verdict"):
                    out[(normalize_url(e["url"]), str(e.get("checkedAt") or e.get("loggedAt") or ""))] = e["verdict"]
    except OSError:
        pass
    return out


def latest_verdicts(path=CHECK_LOG):
    """{normalized url: verdict} from the Check-active audit log, newest wins."""
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("url") and e.get("verdict"):
                    out[normalize_url(e["url"])] = e["verdict"]
    except OSError:
        pass
    return out


def resumes_for(company, resumes):
    return [r for r in resumes if r["kind"] == "resume" and applications.same_company(r["company"], company)]


def sponsor_tier(h1b, cfg):
    """'strong' / 'some' / 'few' / 'none' from an engineering H-1B filing count, or None if unknown."""
    if not isinstance(h1b, int) or isinstance(h1b, bool):
        return None
    t = cfg["sponsor_tiers"]
    for name in ("strong", "some", "few"):
        if h1b >= t[name]:
            return name
    return "none"


def score_job(j, resumes, cfg, today):
    """Return (score, reasons, est_minutes, ats, resume_paths). Pure."""
    w = cfg["weights"]
    reasons, score = [], 0.0
    g = _grade(j.get("match"))
    pts = w["match"][g]
    score += pts
    reasons.append("%s match +%d" % (g, pts))


    d = _job_date(j)
    if d is None:
        pts = w["freshness_max"] * 0.4
        reasons.append("no date +%d" % round(pts))
    else:
        age = max((today - d).days, 0)
        pts = w["freshness_max"] * max(0.0, 1 - age / float(cfg["max_age_days"]))
        reasons.append("%s +%d" % ("posted today" if age == 0 else "posted %dd ago" % age, round(pts)))
    score += pts

    ats = ats_of(j.get("url"))
    base = cfg["minutes_by_ats"].get(ats, cfg["minutes_by_ats"]["other"])
    slowest = max(cfg["minutes_by_ats"].values())
    pts = w["ease_max"] * (1 - (base - 1) / float(slowest))
    score += pts
    reasons.append("%s form ~%dm +%d" % (ats, base, round(pts)))

    mine = resumes_for(j.get("company"), resumes)
    est = base
    if mine:
        score += w["resume_ready"]
        reasons.append("company resume ready +%d" % w["resume_ready"])
    else:
        est += cfg["minutes_to_tailor"]
        reasons.append("needs resume (+%dm)" % cfg["minutes_to_tailor"])

    if j.get("referral"):
        score += w["referral"]
        reasons.append("referral company +%d" % w["referral"])

    title = (j.get("title") or "").lower()
    hits = [k for k in cfg["title_boost_keywords"] if re.search(r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(k), title)]
    if hits:
        pts = min(len(hits) * w["title_boost_each"], w["title_boost_max"])
        score += pts
        reasons.append("title: %s +%d" % (", ".join(hits[:3]), pts))
    return round(score, 1), reasons, est, ats, [r["path"] for r in mine]


def is_referral(j, referral_companies=()):
    if j.get("referral"):
        return True
    co = j.get("company") or ""
    return any(applications.same_company(co, c) for c in referral_companies)


def referrer_for(company, referrals):
    """Named referrer at this company from referrals.json, or None."""
    for name, r in (referrals or {}).items():
        if applications.same_company(name, company) and isinstance(r, dict) and r.get("referrer"):
            return r["referrer"]
    return None


def asked_days(company, asks, today):
    """Days since the latest referral ask at this company, or None if never asked."""
    best = None
    for c, ts in (asks or {}).items():
        if applications.same_company(c, company):
            try:
                d = (today - dt.date.fromisoformat(ts[:10])).days
            except ValueError:
                continue
            best = d if best is None else min(best, d)
    return best


def build_queue(jobs, resumes, cfg, today, blocked=frozenset(), verdicts=None, excluded=(),
                limit=10, minutes=None, scores=None, referral_companies=(), referrals=None, asks=None):
    """jobs: {url: job}; scores: {url: score_matches record}; referrals: {company: {referrer}};
    asks: {company: latest referral_ask ts}. Returns ranked list of dicts, referral
    section first. Pure: no I/O."""
    verdicts = verdicts or {}
    scores = scores or {}
    blocked = {normalize_url(u) for u in blocked}
    scored = []
    for url, j in jobs.items():
        n = normalize_url(url)
        if (j.get("status") or "pending") != "pending" or n in blocked or verdicts.get(n) == "expired":
            continue
        company = (j.get("company") or "").lower()
        if not j.get("title") or any(x in company for x in excluded):
            continue
        if cfg.get("min_match") and GRADE_ORDER.get(_grade(j.get("match")), 0) < GRADE_ORDER[_grade(cfg["min_match"])]:
            continue
        d = _job_date(j)
        if d is not None and (today - d).days > cfg["max_age_days"]:
            continue
        ms = scores.get(url) or {}
        m_score = ms.get("score") if isinstance(ms.get("score"), (int, float)) else None
        m_est = bool(ms.get("est"))
        if cfg.get("min_score") is not None:
            if m_score is None or m_score < cfg["min_score"] or (m_est and not cfg.get("include_estimates")):
                continue
        priority, reasons, est, ats, paths = score_job(j, resumes, cfg, today)
        ref = is_referral(j, referral_companies)
        if m_score is not None:
            lead = ["match %s%d vs %s resume" % ("~" if m_est else "", m_score, ms.get("variant", "base"))]
            if ms.get("matched"):
                lead.append("has: " + ", ".join(ms["matched"][:5]))
            if ms.get("missing"):
                lead.append("missing: " + ", ".join(ms["missing"][:3]))
            reasons = lead + reasons
        tier = sponsor_tier(j.get("h1b"), cfg)
        sp_pts = cfg["weights"]["sponsor"][tier] if tier else 0
        if tier:
            reasons.append("H-1B %s (%d eng filings) %+d rank" % (tier, j["h1b"], sp_pts))
        action, referrer = "apply", referrer_for(j.get("company"), referrals)
        if referrer:
            ago = asked_days(j.get("company"), asks, today)
            if ago is None:
                action = "ask"
                est = cfg["minutes_to_ask_referral"]
                reasons.insert(0, "ask %s for a referral first" % referrer)
            else:
                reasons.insert(0, "referral asked %s" % ("today" if ago == 0 else "%dd ago" % ago))
        scored.append({"url": url, "id": j.get("id"), "company": j.get("company", ""), "title": j.get("title", ""),
                       "location": j.get("location", ""), "match": j.get("match", ""),
                       "score": m_score, "scoreEst": m_est, "variant": ms.get("variant", ""),
                       "matched": (ms.get("matched") or [])[:6], "missing": (ms.get("missing") or [])[:4],
                       "priority": priority, "group": "referral" if ref else "other",
                       "reasons": reasons, "estMinutes": est, "ats": ats, "resumes": paths,
                       "referral": ref, "postedDate": (j.get("postedDate") or "")[:10],
                       "ageDays": (today - d).days if d else None, "h1b": j.get("h1b"), "sponsorPts": sp_pts,
                       "rank": (m_score if m_score is not None else -1) + sp_pts,
                       "action": action, "referrer": referrer})
    scored.sort(key=lambda x: (x["group"] != "referral", -x["rank"],
                               -x["priority"], x["ageDays"] if x["ageDays"] is not None else 999, x["company"]))

    per, capped = collections.Counter(), []
    for it in scored:
        k = applications.norm(it["company"])
        if per[k] < cfg["per_company_cap"]:
            per[k] += 1
            capped.append(it)
    if minutes is not None:
        out, used = [], 0
        for it in capped:
            if used + it["estMinutes"] <= minutes:
                out.append(it)
                used += it["estMinutes"]
        return out[:limit] if limit else out
    # Referral roles first, then everyone else. Each section gets half the slots;
    # whatever one section cannot fill goes to the other, so a thin day for
    # referrals still yields a full list.
    ref = [i for i in capped if i["group"] == "referral"]
    oth = [i for i in capped if i["group"] != "referral"]
    if not limit:
        return ref + oth
    half = (limit + 1) // 2
    n_ref = min(len(ref), max(half, limit - len(oth)))
    return ref[:n_ref] + oth[:limit - n_ref]


def load_context(root=ROOT, use_sheet=True):
    """Everything build_queue needs from disk (and, optionally, the status sheet)."""
    jobs = applications.load_jobs(root)
    if use_sheet:
        sheet = applications.fetch_sheet()
        if sheet is not None:
            jobs, _ = applications.merge_sheet(jobs, sheet, applications.load_url_hints(root))
    jobs = applications.merge_store(jobs, applications.load_store_events(root))
    blocked = set()
    try:
        with open(os.path.join(root, "not-a-fit.json"), encoding="utf-8") as f:
            blocked = {u for u in json.load(f) if isinstance(u, str)}
    except (OSError, ValueError):
        pass
    import score_matches
    return {"jobs": jobs, "resumes": applications.scan_resumes(os.path.join(root, "tailored")),
            "blocked": blocked, "verdicts": all_verdicts(root),
            "excluded": candidate.excluded_companies(),
            "scores": score_matches.load_scores(os.path.join(root, "match-scores.json"))["scores"],
            "referralCompanies": list(candidate.load_referrals() or {}),
            "referrals": candidate.load_referrals(), "asks": referral_asks(root)}


def referral_asks(root=ROOT):
    """{company: latest referral_ask ts} from ../applications.db, or {} without one."""
    path = os.path.join(root, "applications.db")
    if not os.path.exists(path):
        return {}
    try:
        import store
        conn = store.connect(path)
        try:
            return store.referral_asks(conn)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 -- the queue must render without the DB
        return {}


def queue_for_today(minutes=None, limit=10, use_sheet=True):
    ctx = load_context(use_sheet=use_sheet)
    return build_queue(ctx["jobs"], ctx["resumes"], load_config(), candidate.local_today(), ctx["blocked"],
                       ctx["verdicts"], ctx["excluded"], limit, minutes, scores=ctx["scores"],
                       referral_companies=ctx["referralCompanies"], referrals=ctx["referrals"], asks=ctx["asks"])


def render(items, minutes=None):
    if not items:
        return "Nothing eligible."
    head = "APPLY NEXT: %d role(s), ~%d min total%s" % (
        len(items), sum(i["estMinutes"] for i in items), " (fits %d min)" % minutes if minutes else "")
    lines = [head]
    group = None
    for n, i in enumerate(items, 1):
        if i.get("group") != group:
            group = i.get("group")
            lines.append("-- %s --" % ("REFERRAL" if group == "referral" else "OTHER"))
        sc = "--" if i.get("score") is None else ("~%d" if i.get("scoreEst") else "%d") % i["score"]
        lines.append("%2d. [%3s] %s%s | %s | ~%dm | %s" % (n, sc, "ASK " if i.get("action") == "ask" else "",
                                                          i["company"], i["title"][:52], i["estMinutes"], i["ats"]))
        lines.append("      %s" % "; ".join(i["reasons"]))
        lines.append("      %s" % i["url"])
    return "\n".join(lines)


def _selftest():
    fails, ran = [], [0]
    _P = candidate.file_prefix()

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    cfg = load_config(os.path.join(HERE, "no-such-file.json"))
    cfg["title_boost_keywords"] = ["founding"]
    today = dt.date(2026, 9, 20)

    def job(url, company, title="Software Engineer", match="🔥 Strong", posted="2026-09-19", **kw):
        return {"url": url, "company": company, "title": title, "match": match, "postedDate": posted, **kw}

    check("ats ashby", ats_of("https://jobs.ashbyhq.com/x/1"), "ashby")
    check("ats workday", ats_of("https://acme.wd5.myworkdayjobs.com/x"), "workday")
    check("ats unknown", ats_of("https://careers.acme.com/1"), "other")
    check("grade strips emoji", _grade("🔥 Strong"), "strong")
    check("grade unknown -> partial", _grade("???"), "partial")

    fresh = score_job(job("https://jobs.ashbyhq.com/a/1", "Acme"), [], cfg, today)
    stale = score_job(job("https://jobs.ashbyhq.com/a/1", "Acme", posted="2026-08-20"), [], cfg, today)
    check("fresher scores higher", fresh[0] > stale[0], True)
    weak = score_job(job("https://jobs.ashbyhq.com/a/1", "Acme", match="🟡 Partial"), [], cfg, today)
    check("stronger match scores higher", fresh[0] > weak[0], True)
    slow = score_job(job("https://acme.wd5.myworkdayjobs.com/x", "Acme"), [], cfg, today)
    check("easier form scores higher", fresh[0] > slow[0], True)
    check("workday takes longer", slow[2] > fresh[2], True)
    rs = [{"company": "Acme", "kind": "resume", "path": _P + "_Acme_SWE.pdf"}]
    ready = score_job(job("https://jobs.ashbyhq.com/a/1", "Acme"), rs, cfg, today)
    check("ready resume scores higher", ready[0] > fresh[0], True)
    check("ready resume saves tailoring time", fresh[2] - ready[2], cfg["minutes_to_tailor"])
    check("resume path returned", ready[4], [_P + "_Acme_SWE.pdf"])
    boost = score_job(job("https://jobs.ashbyhq.com/a/1", "Acme", title="Founding Engineer"), [], cfg, today)
    check("title keyword boosts", boost[0] > fresh[0], True)
    cfg2 = dict(cfg, title_boost_keywords=["software engineer i"])
    check("keyword matches whole words only (III is not I)",
          score_job(job("https://jobs.ashbyhq.com/a/1", "Acme", title="Software Engineer III"), [], cfg2, today)[0],
          fresh[0])
    check("keyword matches the real level",
          score_job(job("https://jobs.ashbyhq.com/a/1", "Acme", title="Software Engineer I"), [], cfg2, today)[0] > fresh[0], True)
    check("score is deterministic", score_job(job("https://jobs.ashbyhq.com/a/1", "Acme"), [], cfg, today), fresh)

    jobs = {
        "https://jobs.ashbyhq.com/a/1": job("https://jobs.ashbyhq.com/a/1", "Acme"),
        "https://jobs.ashbyhq.com/a/2": job("https://jobs.ashbyhq.com/a/2", "Acme", title="Backend"),
        "https://jobs.ashbyhq.com/a/3": job("https://jobs.ashbyhq.com/a/3", "Acme", title="Data"),
        "https://jobs.ashbyhq.com/b/1": job("https://jobs.ashbyhq.com/b/1", "Beta", match="✅ Good"),
        "https://jobs.ashbyhq.com/c/1": job("https://jobs.ashbyhq.com/c/1", "Applied", status="applied"),
        "https://jobs.ashbyhq.com/d/1": job("https://jobs.ashbyhq.com/d/1", "Blocked"),
        "https://jobs.ashbyhq.com/e/1": job("https://jobs.ashbyhq.com/e/1", "Dead"),
        "https://jobs.ashbyhq.com/f/1": job("https://jobs.ashbyhq.com/f/1", "Old", posted="2026-06-01"),
        "https://jobs.ashbyhq.com/g/1": job("https://jobs.ashbyhq.com/g/1", "ExcludedCo PBC"),
        "https://jobs.ashbyhq.com/h/1": job("https://jobs.ashbyhq.com/h/1", "Undated", posted=""),
    }
    q = build_queue(jobs, [], cfg, today, blocked={"https://jobs.ashbyhq.com/d/1/apply"},
                    verdicts={normalize_url("https://jobs.ashbyhq.com/e/1"): "expired"}, excluded=["excludedco"], limit=50)
    cos = [i["company"] for i in q]
    check("applied excluded", "Applied" in cos, False)
    check("not-a-fit excluded (apply-suffix normalised)", "Blocked" in cos, False)
    check("expired excluded", "Dead" in cos, False)
    check("too old excluded", "Old" in cos, False)
    check("excluded company dropped", "ExcludedCo PBC" in cos, False)
    check("undated kept", "Undated" in cos, True)
    check("per-company cap", cos.count("Acme"), cfg["per_company_cap"])
    cfg_strong = dict(cfg, min_match="strong")
    q_strong = build_queue(jobs, [], cfg_strong, today, limit=50)
    check("min_match drops good", any(i["company"] == "Beta" for i in q_strong), False)
    check("min_match keeps strong", any(i["company"] == "Acme" for i in q_strong), True)
    check("sorted by priority without scores", [i["priority"] for i in q], sorted((i["priority"] for i in q), reverse=True))
    sc = {"https://jobs.ashbyhq.com/a/1": {"score": 70, "variant": "startup"},
          "https://jobs.ashbyhq.com/b/1": {"score": 90, "variant": "startup", "matched": ["python"]},
          "https://jobs.ashbyhq.com/h/1": {"score": 88, "variant": "startup", "est": True},
          "https://jobs.ashbyhq.com/a/2": {"score": 95, "variant": "startup"}}
    cfg_s = dict(cfg, min_score=75, per_company_cap=5)
    qs = build_queue(jobs, [], cfg_s, today, limit=50, scores=sc)
    check("min_score floor", [i["url"] for i in qs], ["https://jobs.ashbyhq.com/a/2", "https://jobs.ashbyhq.com/b/1"])
    check("estimates excluded by default", any(i["url"].endswith("/h/1") for i in qs), False)
    check("estimates allowed when asked", any(i["url"].endswith("/h/1") for i in
          build_queue(jobs, [], dict(cfg_s, include_estimates=True), today, limit=50, scores=sc)), True)
    check("score carried", qs[0]["score"], 95)
    check("reason leads with match", qs[1]["reasons"][0], "match 90 vs startup resume")
    qr = build_queue(jobs, [], cfg_s, today, limit=50, scores=sc, referral_companies=["Beta"])
    check("referral section first", [(i["group"], i["company"]) for i in qr], [("referral", "Beta"), ("other", "Acme")])
    many = {"https://jobs.ashbyhq.com/r%d/1" % n: job("https://jobs.ashbyhq.com/r%d/1" % n, "R%d" % n, referral=n < 6) for n in range(12)}
    msc = {u: {"score": 80 + n} for n, u in enumerate(many)}
    split = build_queue(many, [], dict(cfg, min_score=75), today, limit=6, scores=msc)
    check("half the slots per section", [i["group"] for i in split], ["referral"] * 3 + ["other"] * 3)
    check("best score first inside a section", [i["score"] for i in split[:3]], [85, 84, 83])
    few_ref = build_queue(many, [], dict(cfg, min_score=75), today, limit=10, scores=msc, referral_companies=())
    check("spare slots go to the other section", len(few_ref), 10)
    only = {u: j for u, j in many.items() if not j["referral"]}
    check("no referrals fills from others", len(build_queue(only, [], dict(cfg, min_score=75), today, limit=4, scores=msc)), 4)
    check("limit respected", len(build_queue(jobs, [], cfg, today, limit=2)), 2)
    m = build_queue(jobs, [], cfg, today, minutes=25, limit=50)
    check("session fits budget", sum(i["estMinutes"] for i in m) <= 25, True)
    check("session non-empty", len(m) > 0, True)
    check("tiny budget yields none", build_queue(jobs, [], cfg, today, minutes=1), [])
    check("empty input", build_queue({}, [], cfg, today), [])
    check("tier strong", sponsor_tier(120, cfg), "strong")
    check("tier few", sponsor_tier(2, cfg), "few")
    check("tier none", sponsor_tier(0, cfg), "none")
    check("tier unknown", sponsor_tier(None, cfg), None)
    check("bool is not a count", sponsor_tier(True, cfg), None)
    hj = {u: job(u, n, h1b=h) for u, n, h in [("https://jobs.ashbyhq.com/s1/1", "Spons", 300),
                                               ("https://jobs.ashbyhq.com/s2/1", "Unk", None),
                                               ("https://jobs.ashbyhq.com/s3/1", "Nosp", 0)]}
    hsc = {u: {"score": 80} for u in hj}
    hq = build_queue(hj, [], dict(cfg, min_score=75), today, limit=10, scores=hsc)
    check("H-1B bonus reorders equal match scores", [i["company"] for i in hq], ["Spons", "Unk", "Nosp"])
    check("H-1B bonus leaves shown score alone", {i["score"] for i in hq}, {80})
    check("fit no longer scores", score_job(job("https://jobs.ashbyhq.com/a/1", "Acme", fit=90), [], cfg, today)[0], fresh[0])

    refs = {"Acme Inc": {"referrer": "Pat"}, "Beta": {"referrer": None}}
    rq = build_queue(jobs, [], cfg, today, limit=50, referrals=refs)
    acme = [i for i in rq if i["company"] == "Acme"][0]
    check("referral company with referrer -> ask", (acme["action"], acme["referrer"]), ("ask", "Pat"))
    check("ask takes minutes of an ask", acme["estMinutes"], cfg["minutes_to_ask_referral"])
    check("no named referrer -> apply", [i["action"] for i in rq if i["company"] == "Beta"], ["apply"])
    rq2 = build_queue(jobs, [], cfg, today, limit=50, referrals=refs, asks={"Acme": "2026-09-17T10:00:00.000Z"})
    acme2 = [i for i in rq2 if i["company"] == "Acme"][0]
    check("after the ask -> apply", acme2["action"], "apply")
    check("ask age shown", acme2["reasons"][0], "referral asked 3d ago")
    check("render marks asks", "ASK Acme" in render([acme]), True)

    import tempfile
    td = tempfile.mkdtemp()
    with open(os.path.join(td, "check-active-cloud.jsonl"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"url": "https://a/1", "verdict": "expired", "checkedAt": "2026-10-02T00:00:00Z"}) + "\n")
        f.write(json.dumps({"url": "https://a/2", "verdict": "expired", "checkedAt": "2026-10-02T00:00:00Z"}) + "\n")
    with open(os.path.join(td, "check-active-log.jsonl"), "w", encoding="utf-8") as f:
        f.write(json.dumps({"url": "https://a/1", "verdict": "active", "checkedAt": "2026-10-05T00:00:00Z"}) + "\n")
        f.write(json.dumps({"url": "https://a/2", "verdict": "active", "checkedAt": "2026-09-01T00:00:00Z"}) + "\n")
    v = all_verdicts(td)
    check("newer manual check overrules cloud", v[normalize_url("https://a/1")], "active")
    check("newer cloud check overrules manual", v[normalize_url("https://a/2")], "expired")
    check("render empty", render([]), "Nothing eligible.")
    check("render has header", render(q[:1]).startswith("APPLY NEXT: 1 role(s)"), True)

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--minutes", type=int)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-sheet", action="store_true")
    ap.add_argument("--prepare", type=int, metavar="N", help="build apply packs for the top N")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    items = queue_for_today(a.minutes, a.limit, use_sheet=not a.no_sheet)
    print(json.dumps(items, indent=1, ensure_ascii=False) if a.json else render(items, a.minutes))
    if a.prepare:
        import apply_pack
        pruned = apply_pack.prune_packs(apply=True)
        if pruned:
            print("pruned %d old pack(s)" % len(pruned))
        for it in items[:a.prepare]:
            r = apply_pack.build_pack(it["url"], it)
            print("pack: %s -> %s%s" % (it["company"], r["dir"], "  (warnings: %s)" % "; ".join(r["warnings"]) if r["warnings"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
