#!/usr/bin/env python3
"""Re-check a failing board before it gets parked: did the company just move?

self_improve.py parks a board after 3 consecutive fetch failures. Often the board is
not dead: the slug changed case (Lever and Ashby slugs are case-sensitive), or the
company moved ATS (Whoop went Lever -> Ashby). This probes the run's failing boards
under their slug variants and on the other two list-API ATSes, and reports what
answers. Only boards that failed THIS run are probed.

  original slug answers now     transient failure; nothing to change
  exactly one alternative works --apply moves the board there (status active,
                                failures reset, a note saying where it came from)
  several or none work          reported only, for a human

Moving a board is not a loosening: the same filters screen whatever it fetches. A
target that is excluded, denylisted, a referral company or already tracked is
never used.

  python board_probe.py --summary ../run_summary.json --config ../scan-config.json [--apply]
  python board_probe.py --selftest
"""
import argparse
import datetime as dt
import json
import os
import shutil
import sys
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

ATS = ("greenhouse", "ashby", "lever")
ENDPOINT = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/%s/jobs",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/%s",
    "lever": "https://api.lever.co/v0/postings/%s?mode=json&limit=5",
}


def job_count(ats, slug, get):
    """Jobs the board API lists under this slug; 0 on 404, empty or unreadable."""
    try:
        r = get(ENDPOINT[ats] % urllib.parse.quote(slug))
    except Exception:  # noqa: BLE001
        return 0
    if getattr(r, "code", 0) != 200:
        return 0
    try:
        d = json.loads(r.body)
    except ValueError:
        return 0
    jobs = d if isinstance(d, list) else d.get("jobs", []) if isinstance(d, dict) else []
    return len(jobs)


def variants(ats, slug):
    """(ats, slug) pairs to try, original first, no duplicates."""
    forms = [slug, slug.lower(), slug[:1].upper() + slug[1:], slug.capitalize()]
    out = []
    for a in (ats,) + tuple(x for x in ATS if x != ats):
        for s in forms:
            if (a, s) not in out:
                out.append((a, s))
    return out


def probe(ats, slug, get):
    """{"original": n, "alternatives": [(ats, slug, n), ...]} with n > 0 only."""
    tried = {}
    for a, s in variants(ats, slug):
        key = (a, s.lower()) if a == "greenhouse" else (a, s)  # greenhouse slugs are case-insensitive
        if key not in tried:
            tried[key] = (a, s, job_count(a, s, get))
    orig_key = (ats, slug.lower()) if ats == "greenhouse" else (ats, slug)
    original = tried.pop(orig_key)[2]
    alts, seen = [], set()
    for a, s, n in tried.values():
        # Ashby answers the same board under any casing; one entry per board is enough.
        if n > 0 and (a, s.lower(), n) not in seen:
            seen.add((a, s.lower(), n))
            alts.append((a, s, n))
    return {"original": original, "alternatives": alts}


def _find(cfg, ats, slug):
    for b in cfg.get("boards", {}).get(ats, []) or []:
        if isinstance(b, dict) and b.get("slug") == slug:
            return b
    return None


def apply_move(cfg, ats, slug, new_ats, new_slug, today):
    """Move one board entry. Returns a change line, or None when refused."""
    import discover_boards
    b = _find(cfg, ats, slug)
    if b is None:
        return None
    blocked = discover_boards._blocked(cfg)
    if any(tok and tok in new_slug.lower() for tok in blocked):
        return None
    cfg["boards"][ats].remove(b)
    if new_slug.lower() in discover_boards._tracked_index(cfg).get(new_ats, set()):
        cfg["boards"][ats].append(b)  # another entry already tracks the target; leave this one as it was
        return None
    b.update({"slug": new_slug, "status": "active", "consecutive_fetch_failures": 0,
              "notes": "auto: moved from %s:%s by board_probe %s" % (ats, slug, today)})
    if new_ats != ats:
        b["fetch_mode"] = "content"
    cfg["boards"].setdefault(new_ats, []).append(b)
    cfg["updated"] = today
    return "%s:%s -> %s:%s (board moved)" % (ats, slug, new_ats, new_slug)


def run(summary, cfg, get, apply=False, today=None):
    today = today or dt.date.today().isoformat()
    report, changes = [], []
    for key in summary.get("fetch_failures", []) or []:
        ats, _, slug = key.partition(":")
        if ats not in ATS or not slug:
            continue
        r = probe(ats, slug, get)
        if r["original"]:
            report.append("%s: answers now (%d jobs), transient failure" % (key, r["original"]))
        elif len(r["alternatives"]) == 1:
            a, s, n = r["alternatives"][0]
            line = "%s: dead; %s:%s lists %d jobs" % (key, a, s, n)
            if apply:
                ch = apply_move(cfg, ats, slug, a, s, today)
                line += " -> moved" if ch else " -> not moved (target tracked or blocked)"
                if ch:
                    changes.append(ch)
            report.append(line)
        elif r["alternatives"]:
            report.append("%s: dead; several candidates, left for a human: %s" % (
                key, ", ".join("%s:%s (%d)" % t for t in r["alternatives"])))
        else:
            report.append("%s: dead; no alternative found" % key)
    return report, changes


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    class R:
        def __init__(self, code, body):
            self.code, self.body = code, body

    live = {"https://api.ashbyhq.com/posting-api/job-board/Mistral": '{"jobs":[1,2,3]}',
            "https://api.lever.co/v0/postings/acme?mode=json&limit=5": "[1]",
            "https://boards-api.greenhouse.io/v1/boards/acme/jobs": '{"jobs":[1]}',
            "https://boards-api.greenhouse.io/v1/boards/flaky/jobs": '{"jobs":[1,2]}'}

    def get(url):
        return R(200, live[url]) if url in live else R(404, "")

    check("variants original first", variants("ashby", "mistral")[0], ("ashby", "mistral"))
    check("variants include case and other ATS", ("ashby", "Mistral") in variants("ashby", "mistral")
          and ("lever", "mistral") in variants("ashby", "mistral"), True)
    check("count from ashby", job_count("ashby", "Mistral", get), 3)
    check("404 is zero", job_count("ashby", "nobody", get), 0)
    p = probe("ashby", "mistral", get)
    check("case move found", (p["original"], p["alternatives"]), (0, [("ashby", "Mistral", 3)]))
    check("several candidates", len(probe("ashby", "acme", get)["alternatives"]), 2)
    live["https://api.ashbyhq.com/posting-api/job-board/hightouch"] = '{"jobs":[1]}'
    live["https://api.ashbyhq.com/posting-api/job-board/Hightouch"] = '{"jobs":[1]}'
    check("same board under two casings counted once", probe("greenhouse", "hightouch", get)["alternatives"],
          [("ashby", "hightouch", 1)])

    cfg = {"boards": {"ashby": [{"slug": "mistral", "status": "active", "consecutive_fetch_failures": 2,
                                 "fetch_mode": "content"}],
                      "greenhouse": [{"slug": "flaky", "status": "active", "consecutive_fetch_failures": 1}],
                      "lever": [{"slug": "gone", "status": "active"}]},
           "excluded_companies": ["ExcludedCo"], "extra_denylist_companies": [], "referral_companies": []}
    summ = {"fetch_failures": ["ashby:mistral", "greenhouse:flaky", "lever:gone", "amazon:Amazon"]}
    rep, ch = run(summ, cfg, get, apply=True, today="2026-10-15")
    check("move applied", ch, ["ashby:mistral -> ashby:Mistral (board moved)"])
    moved = _find(cfg, "ashby", "Mistral")
    check("moved board reset", (moved["consecutive_fetch_failures"], moved["status"]), (0, "active"))
    check("transient left alone", any("greenhouse:flaky: answers now" in r for r in rep), True)
    check("dead reported", any(r == "lever:gone: dead; no alternative found" for r in rep), True)
    check("non-list ATS skipped", any("amazon" in r for r in rep), False)
    cfg2 = {"boards": {"ashby": [{"slug": "x"}]}, "excluded_companies": ["excludedco"],
            "extra_denylist_companies": [], "referral_companies": []}
    check("blocked target refused", apply_move(cfg2, "ashby", "x", "ashby", "excludedco", "d"), None)
    _, ch2 = run({"fetch_failures": ["ashby:mistral"]}, json.loads(json.dumps(cfg)), get, apply=False)
    check("report-only without --apply", ch2, [])

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--summary", default=os.path.join(ROOT, "run_summary.json"))
    ap.add_argument("--config", default=os.path.join(ROOT, "scan-config.json"))
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    import candidate
    import check_live
    with open(a.summary, encoding="utf-8") as f:
        summary = json.load(f)
    with open(a.config, encoding="utf-8") as f:
        cfg = json.load(f)
    rep, ch = run(summary, cfg, lambda u: check_live.http_get(u, max_bytes=30000000), a.apply,
                  candidate.local_today().isoformat())
    for line in rep:
        print(line)
    if ch and a.apply:
        shutil.copyfile(a.config, a.config + ".bak")
        with open(a.config, "w", encoding="utf-8", newline="\n") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print("applied: " + "; ".join(ch))
    return 0


if __name__ == "__main__":
    sys.exit(main())
