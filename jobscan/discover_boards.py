#!/usr/bin/env python3
"""
discover_boards.py - broad ATS board discovery + auto-promotion.

Turns the daily scan from a fixed company list into a self-growing one. The
agent runs title-exclusion discovery searches (e.g.
`Software Engineer -Senior -Lead -Staff site:job-boards.greenhouse.io`) across
Greenhouse / Ashby / Lever / workatastartup, collects the result URLs, and feeds
them here. This script:

  --extract : pull the company slug out of each URL, drop anything already
              tracked (active OR parked), excluded, denylisted, or on the
              built-in discovery skiplist, and emit the unique NEW candidates.
  --promote : append confirmed candidates to scan-config.json as active boards
              so every future scan fetches them by API. A company only has to be
              discovered once.

Verification (does a candidate board actually post roles the candidate could take?) is
NOT done here -- it reuses the tested pipeline: the agent curls the candidate's
board API, runs parse_board.py + filters.py with a wide afterDate and no seen
file, and only the slugs that yield >=1 screen-passing posting are handed to
--promote. That keeps ITAR/citizenship-only boards (SpaceX) and senior-only or
no-sponsorship boards from ever being promoted, because none of their postings
survive the work-auth / seniority screen.

Stdlib only. Safe in the bash sandbox. `--selftest` covers slug extraction for
every URL form, dedup against a config, the skiplist, and promote idempotency.
"""
import argparse
import copy
import json
import re
import sys

# Built-in discovery skiplist: known dead ends we never want promoted no matter
# how often they surface. Kept minimal; the work-auth/seniority screen is the
# real gate. Lowercased slugs.
#   spacex     : ITAR / US-person / clearance on every posting
#   jobgether  : removed 2026-08-20, aggregator masks the real employer
#   betterhelp : postings demand existing US work authorization (no sponsorship)
DISCOVERY_SKIP = {
    "greenhouse": {"spacex", "betterhelpcom", "betterhelp"},
    "ashby": set(),
    "lever": {"jobgether"},
    "workatastartup": set(),
}

# URL -> (ats, slug) patterns. Ashby slugs are case-sensitive so we preserve the
# raw capture; greenhouse/lever slugs are lowercased.
_PATTERNS = [
    ("greenhouse", re.compile(r"https?://boards-api\.greenhouse\.io/v1/boards/([A-Za-z0-9_-]+)")),
    ("greenhouse", re.compile(r"https?://(?:job-)?boards\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_-]+)")),
    ("ashby", re.compile(r"https?://api\.ashbyhq\.com/posting-api/job-board/([A-Za-z0-9_-]+)")),
    ("ashby", re.compile(r"https?://jobs\.ashbyhq\.com/([A-Za-z0-9_-]+)")),
    ("lever", re.compile(r"https?://api\.lever\.co/v0/postings/([A-Za-z0-9_-]+)")),
    ("lever", re.compile(r"https?://jobs\.lever\.co/([A-Za-z0-9_-]+)")),
    ("workatastartup", re.compile(r"https?://(?:www\.)?workatastartup\.com/companies/([A-Za-z0-9_-]+)")),
]

# Path segments that are never a company slug.
_NOISE = {"jobs", "job", "embed", "careers", "v0", "v1", "boards", "posting-api",
          "postings", "companies", "search", "o", "j"}


def extract(url):
    """Return (ats, slug) for a single URL, or None. Slug case-normalized per ATS."""
    u = url.strip()
    for ats, pat in _PATTERNS:
        m = pat.search(u)
        if not m:
            continue
        slug = m.group(1)
        if not slug or slug.lower() in _NOISE:
            return None
        # Greenhouse slugs are lowercase-canonical; workatastartup too. Ashby AND
        # Lever are case-SENSITIVE (jobs.lever.co/Flex != flex), so preserve case.
        if ats in ("greenhouse", "workatastartup"):
            slug = slug.lower()
        return (ats, slug)
    return None


def _tracked_index(cfg):
    """lower(slug) sets per ATS for everything already in the config (active or parked)."""
    idx = {}
    for ats, boards in cfg.get("boards", {}).items():
        if not isinstance(boards, list):  # amazon block
            continue
        idx[ats] = {b["slug"].lower() for b in boards}
    return idx


def _blocked(cfg):
    """lower() company tokens that must never be promoted.

    excluded + extra denylist + referral companies. Referral targets (Whoop,
    Uber, Google, ...) are handled as their own daily/weekly step, so a
    discovery hit on one must NOT turn it into an auto-tracked API board.
    """
    b = set(x.lower() for x in cfg.get("excluded_companies", []))
    b |= set(x.lower() for x in cfg.get("extra_denylist_companies", []))
    b |= set(x.lower() for x in cfg.get("referral_companies", []))
    return b


def extract_candidates(urls, cfg):
    """Unique NEW (ats, slug, sample_url), skipping tracked/skiplist/denylisted."""
    tracked = _tracked_index(cfg)
    blocked = _blocked(cfg)
    seen = set()
    out = []
    for url in urls:
        res = extract(url)
        if not res:
            continue
        ats, slug = res
        low = slug.lower()
        if ats not in ("greenhouse", "ashby", "lever"):
            continue  # workatastartup has no direct board API: report-only, not promotable
        if low in DISCOVERY_SKIP.get(ats, set()):
            continue
        if low in tracked.get(ats, set()):
            continue
        if low in blocked:
            continue
        key = (ats, low)
        if key in seen:
            continue
        seen.add(key)
        out.append({"ats": ats, "slug": slug, "sample_url": url.strip()})
    return out


def _slug_to_name(slug):
    return re.sub(r"[-_]+", " ", slug).strip().title()


def promote(cfg, confirmed, today, source="discovery"):
    """Append confirmed [{ats,slug,name?}] to cfg as active boards. Returns change list."""
    changes = []
    idx = _tracked_index(cfg)
    for c in confirmed:
        ats, slug = c["ats"], c["slug"]
        if ats not in ("greenhouse", "ashby", "lever"):
            continue
        if slug.lower() in idx.get(ats, set()):
            continue  # idempotent: already tracked
        name = c.get("name") or _slug_to_name(slug)
        board = {"slug": slug, "name": name, "status": "active",
                 "fetch_mode": "content", "consecutive_stale_runs": 0,
                 "consecutive_fetch_failures": 0, "last_newest_posting": None,
                 "notes": f"auto: promoted from {source} {today}"}
        cfg["boards"].setdefault(ats, []).append(board)
        idx.setdefault(ats, set()).add(slug.lower())
        changes.append(f"{ats}:{slug} promoted (active, from {source})")
    if changes:
        cfg["updated"] = today
    return changes


# --------------------------------------------------------------------------
def _read_urls(path):
    """Accept a plain URL-per-line file OR an Exa JSON array of {url|URL}."""
    raw = open(path, encoding="utf-8").read().strip()
    if not raw:
        return []
    if raw[0] in "[{":
        data = json.loads(raw)
        if isinstance(data, dict):
            data = data.get("results", data.get("data", []))
        urls = []
        for r in data:
            if isinstance(r, str):
                urls.append(r)
            elif isinstance(r, dict):
                urls.append(r.get("url") or r.get("URL") or "")
        return [u for u in urls if u]
    return [ln for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def main():
    p = argparse.ArgumentParser(description="Broad ATS board discovery + auto-promotion")
    p.add_argument("--extract", action="store_true")
    p.add_argument("--promote", action="store_true")
    p.add_argument("--in", dest="infile")
    p.add_argument("--config")
    p.add_argument("--out")
    p.add_argument("--today")
    p.add_argument("--apply", action="store_true", help="write config (default dry-run)")
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args()

    if a.selftest:
        return _selftest()

    if a.extract:
        cfg = json.load(open(a.config, encoding="utf-8"))
        urls = _read_urls(a.infile)
        cands = extract_candidates(urls, cfg)
        if a.out:
            json.dump(cands, open(a.out, "w", encoding="utf-8"), indent=1)
        print(f"discovery: {len(urls)} urls -> {len(cands)} new candidate board(s)")
        for c in cands:
            print(f"  {c['ats']}:{c['slug']}")
        return 0

    if a.promote:
        cfg = json.load(open(a.config, encoding="utf-8"))
        confirmed = json.load(open(a.infile, encoding="utf-8"))
        changes = promote(cfg, confirmed, a.today or cfg.get("updated"))
        for ch in changes:
            print("  " + ch)
        if not changes:
            print("  (no new boards to promote)")
        if a.apply and changes:
            import shutil
            shutil.copy(a.config, a.config + ".bak")
            json.dump(cfg, open(a.config, "w", encoding="utf-8"), indent=2)
            print(f"applied. wrote {a.config} (.bak saved)")
        elif changes:
            print("DRY RUN. re-run with --apply to persist.")
        return 0

    p.print_help()
    return 2


# --------------------------------------------------------------------------
def _selftest():
    checks = []

    def ck(name, got, want):
        ok = got == want
        checks.append(ok)
        if not ok:
            print(f"FAIL {name}: got {got!r} want {want!r}")

    # --- slug extraction, every URL form ---
    ck("gh boards", extract("https://boards.greenhouse.io/spacex/jobs/8726545002?gh_jid=8726545002"), ("greenhouse", "spacex"))
    ck("gh job-boards", extract("https://job-boards.greenhouse.io/samsara/jobs/8036387"), ("greenhouse", "samsara"))
    ck("gh api", extract("https://boards-api.greenhouse.io/v1/boards/databricks/jobs?content=true"), ("greenhouse", "databricks"))
    ck("gh mixedcase lowered", extract("https://job-boards.greenhouse.io/HexTechnologies/jobs/1"), ("greenhouse", "hextechnologies"))
    ck("ashby jobs", extract("https://jobs.ashbyhq.com/pear-vc/68c48b6d"), ("ashby", "pear-vc"))
    ck("ashby api", extract("https://api.ashbyhq.com/posting-api/job-board/Distyl"), ("ashby", "Distyl"))
    ck("ashby case kept", extract("https://jobs.ashbyhq.com/Distyl/abc")[1], "Distyl")
    ck("lever jobs", extract("https://jobs.lever.co/zoox/998ca0ca"), ("lever", "zoox"))
    ck("lever case kept", extract("https://jobs.lever.co/Flex/94e2c098"), ("lever", "Flex"))
    ck("lever api case kept", extract("https://api.lever.co/v0/postings/AIFund?mode=json"), ("lever", "AIFund"))
    ck("workatastartup", extract("https://www.workatastartup.com/companies/acme"), ("workatastartup", "acme"))
    ck("no match", extract("https://example.com/foo"), None)
    ck("noise seg", extract("https://jobs.lever.co/search"), None)

    # --- candidate dedup against a config ---
    cfg = {
        "excluded_companies": ["excludedco"],
        "extra_denylist_companies": ["palantir"],
        "referral_companies": ["Whoop", "Uber"],
        "boards": {
            "greenhouse": [{"slug": "databricks", "status": "active"},
                           {"slug": "humeai", "status": "parked"}],
            "ashby": [{"slug": "Distyl", "status": "active"}],
            "lever": [{"slug": "zoox", "status": "active"}],
            "amazon": {"queries": []},
        },
    }
    urls = [
        "https://job-boards.greenhouse.io/samsara/jobs/1",   # NEW
        "https://boards-api.greenhouse.io/v1/boards/databricks/jobs",  # tracked active -> drop
        "https://job-boards.greenhouse.io/humeai/jobs/2",    # tracked parked -> drop
        "https://boards.greenhouse.io/spacex/jobs/3",        # skiplist -> drop
        "https://job-boards.greenhouse.io/palantir/jobs/4",  # denylist -> drop
        "https://jobs.ashbyhq.com/distyl/5",                 # tracked (case-insensitive) -> drop
        "https://jobs.ashbyhq.com/newco/6",                  # NEW
        "https://jobs.lever.co/jobgether/7",                 # lever skiplist -> drop
        "https://jobs.lever.co/whoop/8",                     # referral company -> drop
        "https://www.workatastartup.com/companies/yc1",      # not promotable -> drop
        "https://job-boards.greenhouse.io/samsara/jobs/9",   # dup of first -> collapse
    ]
    cands = extract_candidates(urls, cfg)
    got = sorted((c["ats"], c["slug"]) for c in cands)
    ck("candidates set", got, [("ashby", "newco"), ("greenhouse", "samsara")])
    ck("candidate count", len(cands), 2)
    ck("referral skipped", any(c["slug"] == "whoop" for c in cands), False)

    # --- promotion + idempotency ---
    cfg2 = copy.deepcopy(cfg)
    ch = promote(cfg2, [{"ats": "greenhouse", "slug": "samsara"},
                        {"ats": "ashby", "slug": "newco", "name": "New Co"}], "2026-09-03")
    ck("promoted 2", len(ch), 2)
    samsara = next(b for b in cfg2["boards"]["greenhouse"] if b["slug"] == "samsara")
    ck("promoted active", samsara["status"], "active")
    ck("promoted content", samsara["fetch_mode"], "content")
    ck("promoted name derived", samsara["name"], "Samsara")
    ck("promoted name explicit", next(b for b in cfg2["boards"]["ashby"] if b["slug"] == "newco")["name"], "New Co")
    ch2 = promote(cfg2, [{"ats": "greenhouse", "slug": "samsara"}], "2026-09-03")
    ck("promote idempotent", ch2, [])
    ck("no dup added", sum(1 for b in cfg2["boards"]["greenhouse"] if b["slug"] == "samsara"), 1)

    total = len(checks)
    passed = sum(checks)
    if passed == total:
        print(f"SELFTEST PASSED (all {total} checks)")
        return 0
    print(f"SELFTEST FAILED ({total - passed} of {total})")
    return 1


if __name__ == "__main__":
    sys.exit(main())
