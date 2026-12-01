"""Pytest coverage for the apply workflow: every module's built-in selftest, plus
randomized invariant tests for the ranking, event store and path-safety code.

The invariant tests use a fixed seed, so a failure reproduces.
"""
import datetime as dt
import importlib
import json
import os
import random
import string
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
JOBSCAN = os.path.dirname(HERE)

SELFTEST_MODULES = [
    "filters", "parse_board", "push", "gh_twopass", "sr_twopass", "self_improve", "discover_boards",
    "serve", "build_dashboard", "migrate_state", "check_live", "applications", "store",
    "apply_queue", "apply_pack", "digest", "removals", "candidate", "resume_match", "score_matches",
]


@pytest.mark.parametrize("name", SELFTEST_MODULES)
def test_module_selftest(name, capsys):
    mod = importlib.import_module(name)
    rc = mod._selftest()
    out = capsys.readouterr().out
    assert rc in (0, None), out


def test_golden_baseline_unchanged():
    r = subprocess.run([sys.executable, os.path.join(JOBSCAN, "golden", "verify.py")],
                       capture_output=True, text=True, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    assert r.returncode == 0, r.stdout + r.stderr


# ── ranking invariants ───────────────────────────────────────────────────────

TODAY = dt.date(2026, 9, 20)
HOSTS = ["jobs.ashbyhq.com/{c}/{i}", "jobs.lever.co/{c}/{i}", "job-boards.greenhouse.io/{c}/jobs/{i}",
         "careers.{c}.com/{i}", "{c}.wd5.myworkdayjobs.com/{i}"]
MATCHES = ["🔥 Strong", "✅ Good", "🟡 Partial", "Strong", "good", "", None]
STATUSES = [None, "pending", "pending", "pending", "applied", "interview", "rejected"]


def random_jobs(rng, n):
    jobs = {}
    for i in range(n):
        c = rng.choice(["acme", "beta", "gamma", "delta", "eps"])
        url = "https://" + rng.choice(HOSTS).format(c=c, i=i)
        posted = (TODAY - dt.timedelta(days=rng.randint(0, 120))).isoformat() if rng.random() > 0.15 else ""
        jobs[url] = {"url": url, "company": c.capitalize(), "title": rng.choice(["Software Engineer", "Founding Engineer", "", "AI Engineer II"]),
                     "match": rng.choice(MATCHES), "postedDate": posted, "status": rng.choice(STATUSES),
                     "referral": rng.random() < 0.2}
    return jobs


@pytest.fixture(scope="module")
def cfg():
    import apply_queue
    return apply_queue.load_config(os.path.join(JOBSCAN, "no-such-file.json"))


@pytest.mark.parametrize("seed", range(40))
def test_queue_invariants(seed, cfg):
    import apply_queue
    from filters import normalize_url
    rng = random.Random(seed)
    jobs = random_jobs(rng, rng.randint(0, 60))
    urls = list(jobs)
    blocked = set(rng.sample(urls, min(len(urls), rng.randint(0, 5))))
    expired = {normalize_url(u): "expired" for u in rng.sample(urls, min(len(urls), rng.randint(0, 5)))}
    resumes = [{"company": "Acme", "kind": "resume", "path": "Resume_Acme_X.pdf", "mtime": "2026-09-01"}] if rng.random() > 0.5 else []
    minutes = rng.choice([None, 10, 30, 90])
    q = apply_queue.build_queue(jobs, resumes, cfg, TODAY, blocked, expired, ("delta",), limit=100, minutes=minutes)

    assert q == apply_queue.build_queue(jobs, resumes, cfg, TODAY, blocked, expired, ("delta",), limit=100, minutes=minutes), "not deterministic"
    nb = {normalize_url(u) for u in blocked}
    per_company = {}
    for it in q:
        j = jobs[it["url"]]
        assert (j.get("status") or "pending") == "pending"
        assert normalize_url(it["url"]) not in nb and normalize_url(it["url"]) not in expired
        assert it["company"].lower() != "delta" and it["title"]
        assert it["ageDays"] is None or it["ageDays"] <= cfg["max_age_days"]
        per_company[it["company"]] = per_company.get(it["company"], 0) + 1
    assert all(n <= cfg["per_company_cap"] for n in per_company.values())
    if minutes is None:
        groups = [i["group"] for i in q]
        assert groups == sorted(groups, key=lambda g: g != "referral"), "referral section must come first"
        for g in ("referral", "other"):
            pr = [i["priority"] for i in q if i["group"] == g]
            assert pr == sorted(pr, reverse=True)
    else:
        assert sum(i["estMinutes"] for i in q) <= minutes


@pytest.mark.parametrize("seed", range(25))
def test_resume_ready_never_lowers_a_score(seed, cfg):
    import apply_queue
    rng = random.Random(1000 + seed)
    job = next(iter(random_jobs(rng, 1).values()))
    job["company"] = "Acme"
    without = apply_queue.score_job(job, [], cfg, TODAY)
    with_ = apply_queue.score_job(job, [{"company": "Acme", "kind": "resume", "path": "r.pdf"}], cfg, TODAY)
    assert with_[0] > without[0]
    assert with_[2] < without[2]


# ── candidate profile ────────────────────────────────────────────────────────

@pytest.mark.parametrize("profile", [{}, {"excluded_companies": []}, {"excluded_companies": ["  "]},
                                     {"excluded_companies": ["Foo", "ExcludedCo"]}])
def test_excludedco_can_never_be_removed(profile):
    import candidate
    ex = candidate.excluded_companies(profile)
    assert "excludedco" in ex
    assert len(ex) == len(set(ex))


def test_missing_profile_falls_back_to_example(tmp_path):
    import candidate
    assert candidate.load(str(tmp_path / "nope.json")) == candidate.load(candidate.EXAMPLE)


# ── event store ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("seed", range(20))
def test_state_diff_writes_exactly_the_changes(seed, tmp_path):
    import store
    rng = random.Random(2000 + seed)
    urls = ["https://a.co/%d" % i for i in range(rng.randint(1, 15))]
    old = {u: rng.choice(["pending", "applied", "interview"]) for u in urls}
    new = {u: (s if rng.random() > 0.4 else rng.choice(["pending", "applied", "offer"])) for u, s in old.items()}
    keys = lambda d: {store.PAGE_JOBS_KEY: json.dumps([{"url": u, "status": s} for u, s in d.items()])}  # noqa: E731
    conn = store.connect(str(tmp_path / "t.db"))
    try:
        expected = sum(1 for u in urls if old[u] != new[u])
        assert store.record_state_diff(conn, keys(old), keys(new), "2026-09-01T00:00:00.000Z") == expected
        assert store.record_state_diff(conn, keys(new), keys(new)) == 0
        cur = store.current_status(conn)
        for u in urls:
            if old[u] != new[u]:
                assert cur[store.normalize_url(u)][0] == new[u]
    finally:
        conn.close()


def test_backfill_is_idempotent(tmp_path):
    import store
    sheet = {"https://b.co/%d" % i: {"status": "applied", "updatedAt": "2026-08-26T01:00:00.%03dZ" % i} for i in range(12)}
    conn = store.connect(str(tmp_path / "t.db"))
    try:
        assert store.backfill(conn, sheet, []) == 12
        assert store.backfill(conn, sheet, []) == 0
        assert store.funnel(conn)["ever_applied"] == 12
    finally:
        conn.close()


# ── path safety ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("seed", range(30))
def test_slug_is_always_filesystem_safe(seed):
    import apply_pack
    rng = random.Random(3000 + seed)
    alphabet = string.printable + "éü日本/\\.."
    raw = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 80)))
    for n in (10, 24, 40):
        s = apply_pack.slug(raw, n)
        assert 1 <= len(s) <= n
        assert all(c.isalnum() or c == "-" for c in s) and s.isascii()
        assert not s.startswith("-") and not s.endswith("-") or s == "x"


def test_local_request_guard_rejects_arbitrary_hosts():
    import serve
    rng = random.Random(4000)
    for _ in range(200):
        host = "".join(rng.choice(string.ascii_lowercase + ".:") for _ in range(rng.randint(1, 20)))
        assert not serve.is_local_request(host, None, 8787) or host in ("127.0.0.1:8787", "localhost:8787")
