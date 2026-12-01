#!/usr/bin/env python3
"""self_improve.py -- Phase 9 of the job scan: after a SUCCESSFUL run, update
scan-config.json from what the run observed and append a dated entry to
scan-learnings.md, so improvements compound without a human asking each time.

Design contract
---------------
* The scan owns a single external config, scan-config.json. Board lists, fetch
  modes, discovery queries, dedup cap and the expected self-test counts all live
  there. step 4 of the scan reads it; this script writes it.
* Auto-tuning is STRICT-ONLY. The tuner may make screening *stricter* on its own
  (park a dead board, switch a board to two-pass, add a company to the extra
  denylist, tighten dup_cap). Anything that would *weaken* a protected invariant
  is refused and written to scan-learnings.md as a recommendation for a human.
  Protected: work_auth_reject, ncg_gate, seniority_direction,
  greenhouse_first_published, lever_pagination, dedup_seen_append_only,
  mandatory_push. This asymmetry is deliberate: auto-loosening work-auth is
  exactly what put 25 unusable roles on the dashboard on 2026-08-03/08-16.
* Every write makes a .bak and prints a diff of what changed. --dry-run shows
  the changes without writing. --apply writes.

Inputs
------
--config      scan-config.json (read+write)
--freshness   board-freshness.log (read only; today's newest-posting per board)
--summary     run_summary.json written by the scan parent (read only)
--learnings   scan-learnings.md (append only)
--today       YYYY-MM-DD (defaults to system date)

run_summary.json shape (all keys optional, the tuner degrades gracefully):
{
  "date": "2026-08-19",
  "kept": 8, "referral": 6,
  "reject_counts": {"excluded":0,"dedup":389,"work-auth":25,"title":1070,
                    "ncg-gate":0,"location":17,"date":26,"seniority":0},
  "fetch_failures": ["greenhouse:databricks","greenhouse:scaleai"],
  "fetched_ok": ["greenhouse:arizeai", ...],
  "inconclusive": ["smartrecruiters:Sandisk"],
  "apollo_added": 5,
  "new_denylist_companies": [],      # STRICT-only: companies to add to denylist
  "requested_loosenings": []         # e.g. ["work_auth_reject"] -> refused+logged
}
"""
import argparse, json, os, re, shutil, sys
from datetime import datetime, timedelta

PROTECTED = {
    "work_auth_reject", "ncg_gate", "seniority_direction",
    "greenhouse_first_published", "lever_pagination",
    "dedup_seen_append_only", "mandatory_push",
}

# --- canonical seed data (mirrors scan step 4) ------------------------------
GH_SLUGS = [
    ("arizeai", "Arize AI"), ("gleanwork", "Glean"), ("hightouch", "Hightouch"),
    ("vercel", "Vercel"), ("humeai", "Hume AI"), ("airtable", "Airtable"),
    ("runpod", "RunPod"), ("databricks", "Databricks"),
    ("togetherai", "Together AI"), ("fireworksai", "Fireworks AI"),
    ("scaleai", "Scale AI"), ("banyaninfrastructure", "Banyan Infrastructure"),
    ("sixfold", "Sixfold"),
]
ASHBY_SLUGS = [
    ("eloquentai", "Eloquent AI"), ("Distyl", "Distyl"), ("hebbia-ai", "Hebbia"),
    ("gc-ai", "GC AI"), ("phonely", "Phonely"), ("updoc", "Updoc"),
    ("fieldguide", "Fieldguide"), ("pear-vc", "Pear VC"), ("whoop", "Whoop"),
    ("retell-ai", "Retell AI"),
]
LEVER_SLUGS = [("AIFund", "AI Fund"), ("zoox", "Zoox")]  # jobgether removed 2026-08-20: aggregator masks employer
SR_SLUGS = [("Sandisk", "SanDisk")]

# Generic title searches only -- NEVER a company name/slug in these.
# Rotated across the candidate's target titles (job-filters TITLE_POSITIVE) so
# every run does not repeat the identical query. See ../docs/task-prompts/daily-7pm.md
# Phase 2 for the full rule.
DEFAULT_DISCOVERY = [
    "site:jobs.ashbyhq.com AI engineer OR LLM engineer remote",
    "site:job-boards.greenhouse.io backend engineer OR full-stack engineer new grad",
    "site:jobs.lever.co founding engineer OR platform engineer remote United States",
    "site:workatastartup.com founding full-stack engineer OR AI engineer remote",
    "site:boards.greenhouse.io solutions engineer OR forward deployed engineer",
    "site:jobs.ashbyhq.com full-stack engineer OR backend engineer New York",
    "site:jobs.lever.co AI engineer OR ML engineer San Francisco",
    "site:job-boards.greenhouse.io new grad software engineer remote",
]
REFERRAL_COMPANIES = ["Google", "Meta", "Microsoft", "Amazon", "Whoop",
                      "SanDisk", "Cisco", "Oracle", "Uber", "Salesforce", "Commure", "Intuit"]


def _new_board(slug, name, fetch_mode="content"):
    return {"slug": slug, "name": name, "status": "active",
            "fetch_mode": fetch_mode, "consecutive_stale_runs": 0,
            "consecutive_fetch_failures": 0, "last_newest_posting": None,
            "notes": ""}


def default_config(today):
    return {
        "version": 1,
        "updated": today,
        "protected_invariants": sorted(PROTECTED),
        "policy": {
            "stale_days_threshold": 60,
            "stale_runs_to_park": 3,
            "fetch_failures_to_twopass": 2,
            "sr_fetch_failures_to_twopass": 1,  # TD-03: SR has sr_twopass.py; promote on first failure
            "fetch_failures_to_park": 3,
            "run_dir_retention_days": 7,  # TD-08: age-out jobscan/runs/<stamp>/
            "auto_tuning": "strict-only",
        },
        "tunables": {
            "afterDate_lookback_hours": 72,
            "dup_cap": None,
            "discovery_queries": list(DEFAULT_DISCOVERY),
            "selftest_expected": {"filters": 125, "parse_board": 47, "push": 33, "build_dashboard": 10, "sr_twopass": 13, "gh_twopass": 7, "self_improve": 27, "serve": 48, "migrate_state": 12, "applications": 33, "store": 33, "apply_queue": 43, "resume_match": 26, "score_matches": 10, "apply_pack": 32, "digest": 17, "removals": 16, "candidate": 11},
        },
        "referral_companies": list(REFERRAL_COMPANIES),
        "excluded_companies": ["excludedco"],
        "extra_denylist_companies": [],
        "boards": {
            "greenhouse": [_new_board(s, n) for s, n in GH_SLUGS],
            "ashby": [_new_board(s, n) for s, n in ASHBY_SLUGS],
            "lever": [_new_board(s, n) for s, n in LEVER_SLUGS],
            "smartrecruiters": [_new_board(s, n) for s, n in SR_SLUGS],
            "amazon": {"queries": ["software engineer", "machine learning engineer"],
                       "status": "active", "consecutive_fetch_failures": 0,
                       "notes": ""},
        },
    }


# --- freshness log ----------------------------------------------------------
def newest_by_board(freshness_path, today):
    """Return {"ats:board": "YYYY-MM-DD" or None} from today's freshness lines.
    Later lines win (Lever paginates and logs twice; the last is most complete).
    """
    out = {}
    if not freshness_path or not os.path.exists(freshness_path):
        return out
    for line in open(freshness_path, encoding="utf-8"):
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 4:
            continue
        date, board, _total, newest = parts[0], parts[1], parts[2], parts[3]
        if date != today:
            continue
        nd = newest[:10]
        try:
            datetime.strptime(nd, "%Y-%m-%d")
        except ValueError:
            nd = None
        out[board] = nd
    return out


def age_days(newest, today):
    if not newest:
        return None
    try:
        return (datetime.strptime(today, "%Y-%m-%d")
                - datetime.strptime(newest, "%Y-%m-%d")).days
    except ValueError:
        return None


# --- run-dir retention (TD-08) ----------------------------------------------
RUN_DIR_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:-\d{2})?$")


def cleanup_runs(runs_dir, today, keep_days=7, apply=False):
    """Delete jobscan/runs/<YYYY-MM-DD[-HH]>/ trees older than keep_days.

    Only dirs whose name is a bare date stamp are eligible. Anything else --
    notably the underscore-prefixed _legacy archive -- is left alone, so an
    operator can park things under runs/ without the tuner eating them.
    Returns (removed[], skipped[]); skipped carries dirs it could not delete
    (read-only mount, permissions) rather than raising.
    """
    removed, skipped = [], []
    if not runs_dir or not os.path.isdir(runs_dir):
        return removed, skipped
    try:
        cutoff = datetime.strptime(today, "%Y-%m-%d") - timedelta(days=keep_days)
    except ValueError:
        return removed, skipped

    for name in sorted(os.listdir(runs_dir)):
        if name.startswith("_") or name.startswith("."):
            continue
        p = os.path.join(runs_dir, name)
        if not os.path.isdir(p):
            continue
        m = RUN_DIR_RE.match(name)
        if not m:
            continue
        try:
            stamp = datetime.strptime(m.group(1), "%Y-%m-%d")
        except ValueError:
            continue
        if stamp >= cutoff:
            continue
        if not apply:
            removed.append(name)
            continue
        try:
            shutil.rmtree(p)
            removed.append(name)
        except OSError as ex:
            skipped.append(f"{name} ({ex.__class__.__name__})")
    return removed, skipped


# --- the update pass --------------------------------------------------------
def iter_list_boards(cfg):
    for ats in ("greenhouse", "ashby", "lever", "smartrecruiters", "workday"):
        for b in cfg["boards"].get(ats, []):
            yield ats, b


def update(cfg, summary, freshness, today):
    """Mutate cfg in place. Return (changes[], refusals[])."""
    changes, refusals = [], []
    pol = cfg["policy"]
    thr = pol["stale_days_threshold"]
    newest = newest_by_board(freshness, today)
    fetch_failures = set(summary.get("fetch_failures", []))
    fetched_ok = set(summary.get("fetched_ok", []))

    for ats, b in iter_list_boards(cfg):
        key = f"{ats}:{b['slug']}"
        # --- fetch health
        if key in fetch_failures:
            b["consecutive_fetch_failures"] += 1
            n = b["consecutive_fetch_failures"]
            # TD-03: SmartRecruiters uses sr_twopass.py; promote on first failure.
            _twopass_threshold = (
                pol.get("sr_fetch_failures_to_twopass", 1) if ats == "smartrecruiters"
                else pol["fetch_failures_to_twopass"]
            )
            if (ats in ("greenhouse", "smartrecruiters")
                    and b["fetch_mode"] != "twopass"
                    and n >= _twopass_threshold):
                b["fetch_mode"] = "twopass"
                b["notes"] = f"auto: switched to two-pass after {n} fetch failures"
                changes.append(f"{key}: fetch_mode -> twopass (after {n} failures)")
            elif n >= pol["fetch_failures_to_park"] and b["status"] == "active":
                b["status"] = "parked"
                b["notes"] = f"auto: parked after {n} consecutive fetch failures"
                changes.append(f"{key}: parked (after {n} fetch failures)")
        elif key in fetched_ok or key in newest:
            if b["consecutive_fetch_failures"]:
                changes.append(f"{key}: fetch recovered (failures reset {b['consecutive_fetch_failures']}->0)")
            b["consecutive_fetch_failures"] = 0

        # --- staleness (only meaningful when we actually saw the board today)
        if key in newest:
            nd = newest[key]
            b["last_newest_posting"] = nd
            a = age_days(nd, today)
            if a is not None and a > thr:
                b["consecutive_stale_runs"] += 1
                if (b["consecutive_stale_runs"] >= pol["stale_runs_to_park"]
                        and b["status"] == "active"):
                    b["status"] = "parked"
                    b["notes"] = (f"auto: parked, newest posting {nd} ({a}d) stale "
                                  f"for {b['consecutive_stale_runs']} runs")
                    changes.append(f"{key}: parked (stale {a}d x {b['consecutive_stale_runs']} runs)")
            elif a is not None:
                if b["consecutive_stale_runs"]:
                    changes.append(f"{key}: freshness recovered (stale {b['consecutive_stale_runs']}->0)")
                b["consecutive_stale_runs"] = 0

    # --- amazon fetch health
    amz = cfg["boards"].get("amazon", {})
    if "amazon:Amazon" in fetch_failures:
        amz["consecutive_fetch_failures"] = amz.get("consecutive_fetch_failures", 0) + 1
    elif any(k.startswith("amazon") for k in newest):
        amz["consecutive_fetch_failures"] = 0

    # --- STRICT-only filter tightening: extra denylist companies
    for co in summary.get("new_denylist_companies", []):
        co_l = co.strip()
        if co_l and co_l not in cfg["extra_denylist_companies"]:
            cfg["extra_denylist_companies"].append(co_l)
            changes.append(f"denylist += {co_l} (auto-tighten)")

    # --- refuse any requested loosening of a protected invariant
    for req in summary.get("requested_loosenings", []):
        refusals.append(req)

    if changes:
        cfg["updated"] = today
    return changes, refusals


# --- learnings ledger -------------------------------------------------------
def append_learnings(path, today, summary, changes, refusals):
    rc = summary.get("reject_counts", {})
    lines = [f"\n## {today}", ""]
    lines.append(f"- Kept {summary.get('kept', '?')} "
                 f"({summary.get('referral', '?')} referral); "
                 f"Apollo contacts added {summary.get('apollo_added', '?')}.")
    if rc:
        lines.append("- Rejects: " + ", ".join(f"{k} {v}" for k, v in rc.items()))
    if summary.get("fetch_failures"):
        lines.append("- Fetch failures: " + ", ".join(summary["fetch_failures"]))
    if summary.get("inconclusive"):
        lines.append("- Inconclusive: " + ", ".join(summary["inconclusive"]))
    if changes:
        lines.append("- Auto-changes applied:")
        lines += [f"    - {c}" for c in changes]
    else:
        lines.append("- Auto-changes applied: none")
    if refusals:
        lines.append("- REFUSED auto-loosening of protected invariants "
                     "(logged for human review): " + ", ".join(refusals))
    # sanity signature check
    if rc and rc.get("work-auth", 1) == 0 and rc.get("ncg-gate", 1) == 0 \
            and rc.get("seniority", 1) == 0:
        lines.append("- WARNING: work-auth, ncg-gate AND seniority all zero -- "
                     "possible empty-text filter failure; verify coverage next run.")
    with open(path, "a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def save_config(path, cfg):
    if os.path.exists(path):
        shutil.copyfile(path, path + ".bak")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)
        fh.write("\n")


# --- cli --------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description="Job-scan self-improvement (phase 9)")
    p.add_argument("--config")
    p.add_argument("--freshness")
    p.add_argument("--summary")
    p.add_argument("--learnings")
    p.add_argument("--today")
    p.add_argument("--seed", action="store_true",
                   help="write a fresh default config (refuses to clobber unless --force)")
    p.add_argument("--force", action="store_true")
    p.add_argument("--apply", action="store_true", help="write changes (default is dry-run)")
    p.add_argument("--runs-dir", help="jobscan/runs/ -- age out run dirs past retention (TD-08)")
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args()

    if args.selftest:
        return _selftest()

    if not args.config:
        print("--config is required (except with --selftest)", file=sys.stderr)
        return 2

    today = args.today or datetime.now().strftime("%Y-%m-%d")

    if args.seed:
        if os.path.exists(args.config) and not args.force:
            print("refusing to overwrite existing config without --force", file=sys.stderr)
            return 2
        cfg = default_config(today)
        # seed initial stale/failure counts from history if a freshness log exists
        save_config(args.config, cfg)
        print(f"seeded {args.config} with {sum(len(cfg['boards'][a]) for a in ('greenhouse','ashby','lever','smartrecruiters'))} list boards + amazon")
        return 0

    cfg = json.load(open(args.config, encoding="utf-8"))
    summary = json.load(open(args.summary, encoding="utf-8")) if args.summary else {}
    if not summary.get("date"):
        summary["date"] = today

    changes, refusals = update(cfg, summary, args.freshness, today)

    print(f"self_improve {today}: {len(changes)} change(s), {len(refusals)} refusal(s)")
    for c in changes:
        print("  CHANGE:", c)
    for r in refusals:
        print("  REFUSED (protected):", r)

    # TD-08: age out stale per-run scratch dirs
    if args.runs_dir:
        keep_days = cfg["policy"].get("run_dir_retention_days", 7)
        rm, skip = cleanup_runs(args.runs_dir, today, keep_days, apply=args.apply)
        if rm:
            verb = "removed" if args.apply else "would remove"
            print(f"  runs/: {verb} {len(rm)} dir(s) older than {keep_days}d: {', '.join(rm)}")
        if skip:
            print(f"  runs/: could not remove {len(skip)}: {', '.join(skip)}")
        if not rm and not skip:
            print(f"  runs/: nothing older than {keep_days}d")

    if args.apply:
        save_config(args.config, cfg)
        if args.learnings:
            append_learnings(args.learnings, today, summary, changes, refusals)
        print("applied. config + learnings updated (.bak written).")
    else:
        print("DRY RUN. nothing written. re-run with --apply to persist.")
    return 0


def _selftest():
    n = 0

    def check(name, got, want):
        nonlocal n
        n += 1
        if got != want:
            print(f"FAIL {name}: got {got!r} want {want!r}")
            sys.exit(1)

    today = "2026-08-19"
    cfg = default_config(today)
    # structure
    check("gh count", len(cfg["boards"]["greenhouse"]), 13)
    check("ashby count", len(cfg["boards"]["ashby"]), 10)
    check("lever count", len(cfg["boards"]["lever"]), 2)
    check("protected present", "work_auth_reject" in cfg["protected_invariants"], True)
    check("strict policy", cfg["policy"]["auto_tuning"], "strict-only")

    # staleness parking after 3 runs
    def board(cfg, ats, slug):
        return next(b for b in cfg["boards"][ats] if b["slug"] == slug)
    fresh = {"greenhouse:humeai": "2026-01-11"}
    summ = {"fetched_ok": ["greenhouse:humeai"], "reject_counts": {}}
    # simulate via monkeypatch of newest_by_board through a temp file is heavy;
    # call update with an inline freshness dict by writing a temp log.
    import tempfile
    def run(cfg, fresh_map, summary):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as fh:
            for k, v in fresh_map.items():
                fh.write(f"{today} | {k} | 1 | {v}\n")
            path = fh.name
        ch, rf = update(cfg, summary, path, today)
        os.unlink(path)
        return ch, rf

    run(cfg, fresh, summ)
    check("stale run 1", board(cfg, "greenhouse", "humeai")["consecutive_stale_runs"], 1)
    run(cfg, fresh, summ)
    check("stale run 2", board(cfg, "greenhouse", "humeai")["consecutive_stale_runs"], 2)
    run(cfg, fresh, summ)
    check("stale run 3 parks", board(cfg, "greenhouse", "humeai")["status"], "parked")

    # fresh board resets and stays active
    cfg2 = default_config(today)
    run(cfg2, {"greenhouse:vercel": "2026-08-18"}, {"fetched_ok": ["greenhouse:vercel"]})
    check("fresh stays active", board(cfg2, "greenhouse", "vercel")["status"], "active")
    check("fresh zero stale", board(cfg2, "greenhouse", "vercel")["consecutive_stale_runs"], 0)

    # greenhouse fetch failure -> twopass at 2, not before
    cfg3 = default_config(today)
    ff = {"fetch_failures": ["greenhouse:databricks"]}
    run(cfg3, {}, ff)
    check("fail1 no twopass", board(cfg3, "greenhouse", "databricks")["fetch_mode"], "content")
    run(cfg3, {}, ff)
    check("fail2 twopass", board(cfg3, "greenhouse", "databricks")["fetch_mode"], "twopass")

    # non-greenhouse repeated failure -> park at 3
    cfg4 = default_config(today)
    ff2 = {"fetch_failures": ["lever:zoox"]}
    for _ in range(3):
        run(cfg4, {}, ff2)
    check("lever parked at 3 fails", board(cfg4, "lever", "zoox")["status"], "parked")

    # TD-03: smartrecruiters -> twopass on FIRST failure (sr_fetch_failures_to_twopass=1)
    cfg_sr = default_config(today)
    run(cfg_sr, {}, {"fetch_failures": ["smartrecruiters:Sandisk"]})
    check("sr fail1 twopass", board(cfg_sr, "smartrecruiters", "Sandisk")["fetch_mode"], "twopass")
    # a second failure should not re-trigger (already twopass); should not park either
    run(cfg_sr, {}, {"fetch_failures": ["smartrecruiters:Sandisk"]})
    check("sr fail2 stays twopass not parked", board(cfg_sr, "smartrecruiters", "Sandisk")["status"], "active")

    # recovery resets fetch failures
    cfg5 = default_config(today)
    run(cfg5, {}, {"fetch_failures": ["greenhouse:scaleai"]})
    run(cfg5, {"greenhouse:scaleai": "2026-08-18"}, {"fetched_ok": ["greenhouse:scaleai"]})
    check("recovery resets", board(cfg5, "greenhouse", "scaleai")["consecutive_fetch_failures"], 0)

    # strict-only denylist add
    cfg6 = default_config(today)
    ch, rf = run(cfg6, {}, {"new_denylist_companies": ["SketchyDefensePrime"]})
    check("denylist added", "SketchyDefensePrime" in cfg6["extra_denylist_companies"], True)

    # TD-08: run-dir retention
    import tempfile as _tf
    rd = _tf.mkdtemp()
    for name in ("2026-08-01-06", "2026-08-18-06", "2026-08-19-06",
                 "_legacy", "notadate", "2026-08-10"):
        os.makedirs(os.path.join(rd, name), exist_ok=True)
        open(os.path.join(rd, name, "x.json"), "w").write("{}")
    rm, sk = cleanup_runs(rd, "2026-08-19", keep_days=7, apply=False)
    check("retention picks only stale dates", sorted(rm), ["2026-08-01-06", "2026-08-10"])
    check("retention dry-run deletes nothing", os.path.isdir(os.path.join(rd, "2026-08-01-06")), True)
    rm2, sk2 = cleanup_runs(rd, "2026-08-19", keep_days=7, apply=True)
    check("retention applied", sorted(rm2), ["2026-08-01-06", "2026-08-10"])
    check("stale dir gone", os.path.isdir(os.path.join(rd, "2026-08-01-06")), False)
    check("_legacy preserved", os.path.isdir(os.path.join(rd, "_legacy")), True)
    check("non-date dir preserved", os.path.isdir(os.path.join(rd, "notadate")), True)
    check("in-window dir preserved", os.path.isdir(os.path.join(rd, "2026-08-18-06")), True)
    check("missing runs dir is a no-op", cleanup_runs("/nonexistent/x", "2026-08-19"), ([], []))

    # protected loosening refused, never applied
    cfg7 = default_config(today)
    ch, rf = run(cfg7, {}, {"requested_loosenings": ["work_auth_reject"]})
    check("loosening refused", rf, ["work_auth_reject"])
    check("loosening not applied", cfg7["policy"]["auto_tuning"], "strict-only")

    print(f"SELFTEST PASSED (all {n} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
