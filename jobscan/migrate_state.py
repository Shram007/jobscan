#!/usr/bin/env python3
"""
Seed / top up dashboard-state.json, the on-disk replacement for browser
localStorage.

Run once when moving off the published artifacts, and again any time a browser
export turns up. It is additive and idempotent: it never drops a key it did not
put there, and re-running with the same inputs changes nothing.

Sources, in increasing order of authority:

  not-a-fit.json          the 137 URLs the scan already knows are rejected.
                          Becomes jobdash_removed_urls_v1 + jobdash_removed_jobs_v1
                          so deleted jobs stay deleted on the new origin.
  --sync                  the Apps Script sheet. Authoritative for status marks
                          across devices; the page also re-pulls this on every
                          load, so this is a convenience, not a requirement.
  --export FILE           a job-dashboard-export.json produced by the old
                          dashboard's "Export local state" button. This is the
                          ONLY way to recover status marks that were made in a
                          browser where sync was never turned on.

The job list itself is deliberately NOT seeded. The page merges SEED_JOBS into
allJobs on every load, so an empty allJobs self-heals from
job-dashboard-data.json with the correct shape.

Usage:
  python migrate_state.py --selftest
  python migrate_state.py --dry-run
  python migrate_state.py --sync
  python migrate_state.py --sync --export ../job-dashboard-export.json
"""

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import serve  # noqa: E402  -- shares the paths and the atomic state writer

STORAGE_KEY = "jobdash_job_dashboard_v3"
CONN_KEY = "jobdash_connections_v2"
REMOVED_KEY = "jobdash_removed_urls_v1"
REMOVED_JOBS_KEY = "jobdash_removed_jobs_v1"
GROUP_STATE_KEY = "jobdash_group_state_v1"
RESUME_KEY = "jobdash_resumes_v1"

NOT_A_FIT = os.path.join(serve.BASE, "not-a-fit.json")


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def removed_from_not_a_fit(existing_jobs, catalog):
    """Turn the scan's URL blocklist into the full removed-job objects the
    'Not a Fit' tab renders, keeping anything already recorded."""
    by_url = {j.get("url"): j for j in existing_jobs if isinstance(j, dict) and j.get("url")}
    for url in load_json(NOT_A_FIT, []):
        if not isinstance(url, str) or url in by_url:
            continue
        src = catalog.get(url, {})
        by_url[url] = {
            "url": url,
            "title": src.get("title", "(removed)"),
            "company": src.get("company", ""),
            "location": src.get("location", ""),
            "reason": "not-a-fit",
            "removedAt": None,
        }
    return list(by_url.values())


def fetch_sync_statuses():
    cfg = serve.read_sync_config()
    if not (cfg["endpoint"] and cfg["token"]):
        return {}, "sync not configured"
    url = "%s?token=%s" % (cfg["endpoint"], urllib.parse.quote(cfg["token"]))
    try:
        with urllib.request.urlopen(url, timeout=25) as r:
            d = json.loads(r.read().decode("utf-8"))
        if not d.get("ok"):
            return {}, "sheet rejected the token"
        return d.get("statuses") or {}, None
    except Exception as e:  # noqa: BLE001
        return {}, str(e)


def apply_statuses(jobs, statuses):
    """Overlay sheet statuses onto seeded job objects. Only touches jobs that
    are already present; the page fills the rest in from SEED_JOBS."""
    n = 0
    for j in jobs:
        r = statuses.get(j.get("url"))
        if not r:
            continue
        before = (j.get("status"), j.get("notes"), j.get("team"))
        j["status"] = r.get("status", "pending")
        j["notes"] = r.get("notes", "") or ""
        j["team"] = r.get("team", "") or ""
        if before != (j["status"], j["notes"], j["team"]):
            n += 1
    return n


def merge_export(keys, export):
    """Fold a browser export back in. Export keys are already parsed objects,
    the state store holds JSON strings, hence the re-encode."""
    mapping = {
        "allJobs": STORAGE_KEY,
        "connections": CONN_KEY,
        "removedUrls": REMOVED_KEY,
        "removedJobs": REMOVED_JOBS_KEY,
        "groupState": GROUP_STATE_KEY,
        "resumes": RESUME_KEY,
    }
    touched = []
    for name, key in mapping.items():
        val = export.get(name)
        if val in (None, [], {}):
            continue
        if name == "allJobs" and key in keys:
            # Union by URL, preferring whichever side carries a real status.
            cur = load_json_str(keys[key], [])
            by_url = {j.get("url"): j for j in cur if isinstance(j, dict)}
            for j in val:
                if not isinstance(j, dict) or not j.get("url"):
                    continue
                old = by_url.get(j["url"])
                if old is None or (j.get("status", "pending") != "pending"
                                   and old.get("status", "pending") == "pending"):
                    by_url[j["url"]] = j
            val = list(by_url.values())
        elif name in ("removedJobs",) and key in keys:
            cur = load_json_str(keys[key], [])
            seen = {j.get("url") for j in cur if isinstance(j, dict)}
            val = cur + [j for j in val if isinstance(j, dict) and j.get("url") not in seen]
        elif name in ("removedUrls",) and key in keys:
            cur = load_json_str(keys[key], [])
            val = sorted(set(cur) | set(v for v in val if isinstance(v, str)))
        keys[key] = json.dumps(val, ensure_ascii=False)
        touched.append(name)
    return touched


def load_json_str(s, default):
    try:
        v = json.loads(s)
        return v if isinstance(v, type(default)) else default
    except (TypeError, ValueError):
        return default


def run(args):
    state = serve.load_state()
    keys = dict(state["keys"])
    report = []

    catalog = {j.get("url"): j for j in load_json(serve.DATA, []) if isinstance(j, dict)}

    for path in args.export or []:
        exp = load_json(path, None)
        if exp is None:
            report.append("export %s: unreadable, skipped" % path)
            continue
        touched = merge_export(keys, exp)
        report.append("export %s: merged %s" % (os.path.basename(path),
                                                ", ".join(touched) or "nothing"))

    removed = removed_from_not_a_fit(load_json_str(keys.get(REMOVED_JOBS_KEY, "[]"), []), catalog)
    keys[REMOVED_JOBS_KEY] = json.dumps(removed, ensure_ascii=False)
    keys[REMOVED_KEY] = json.dumps([j["url"] for j in removed], ensure_ascii=False)
    report.append("removed jobs: %d" % len(removed))

    if args.sync:
        statuses, err = fetch_sync_statuses()
        if err:
            report.append("sync: FAILED (%s)" % err)
        else:
            jobs = load_json_str(keys.get(STORAGE_KEY, "[]"), [])
            n = apply_statuses(jobs, statuses)
            if jobs:
                keys[STORAGE_KEY] = json.dumps(jobs, ensure_ascii=False)
            report.append("sync: %d rows in sheet, %d applied to seeded jobs "
                          "(the page re-pulls the rest on load)" % (len(statuses), n))

    for line in report:
        print("  " + line)
    if args.dry_run:
        print("\ndry run, nothing written")
        return 0
    doc = serve.save_state(keys)
    print("\nwrote %s (%d keys)" % (serve.STATE, len(doc["keys"])))
    return 0


def _selftest():
    fails = []
    ran = [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    # 1-2. not-a-fit URLs become full objects, enriched from the job catalog
    catalog = {"https://a.co/1": {"title": "SWE", "company": "Acme", "location": "Remote"}}
    orig = serve.BASE
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        global NOT_A_FIT
        real = NOT_A_FIT
        NOT_A_FIT = os.path.join(td, "naf.json")
        json.dump(["https://a.co/1", "https://a.co/2"], open(NOT_A_FIT, "w"))
        out = removed_from_not_a_fit([], catalog)
        check("removed count", len(out), 2)
        check("catalog enrichment", [o for o in out if o["url"] == "https://a.co/1"][0]["company"], "Acme")
        check("unknown url stubbed", [o for o in out if o["url"] == "https://a.co/2"][0]["title"], "(removed)")

        # 3. existing entries are preserved, not rebuilt
        prior = [{"url": "https://a.co/1", "title": "kept", "company": "x",
                  "location": "", "reason": "manual", "removedAt": "t"}]
        out2 = removed_from_not_a_fit(prior, catalog)
        check("existing preserved", [o for o in out2 if o["url"] == "https://a.co/1"][0]["title"], "kept")
        check("idempotent count", len(out2), 2)
        NOT_A_FIT = real
    assert orig == serve.BASE

    # 4-5. sheet statuses overlay onto matching jobs only
    jobs = [{"url": "u1", "status": "pending", "notes": "", "team": ""},
            {"url": "u2", "status": "pending", "notes": "", "team": ""}]
    n = apply_statuses(jobs, {"u1": {"status": "applied", "notes": "sent", "team": "infra"}})
    check("statuses applied", n, 1)
    check("status value", jobs[0]["status"], "applied")
    check("unmatched untouched", jobs[1]["status"], "pending")

    # 6-8. export merge unions rather than clobbers
    keys = {STORAGE_KEY: json.dumps([{"url": "u1", "status": "applied"}]),
            REMOVED_KEY: json.dumps(["x"])}
    merge_export(keys, {"allJobs": [{"url": "u1", "status": "pending"},
                                    {"url": "u2", "status": "interview"}],
                        "removedUrls": ["y"]})
    merged = json.loads(keys[STORAGE_KEY])
    check("export union size", len(merged), 2)
    check("real status wins over pending",
          [j for j in merged if j["url"] == "u1"][0]["status"], "applied")
    check("removed urls unioned", sorted(json.loads(keys[REMOVED_KEY])), ["x", "y"])

    # 9. malformed stored JSON degrades instead of raising
    check("bad json degrades", load_json_str("{oops", []), [])

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    p = argparse.ArgumentParser(description="Seed dashboard-state.json")
    p.add_argument("--sync", action="store_true", help="pull status marks from the Apps Script sheet")
    p.add_argument("--export", action="append", help="a job-dashboard-export.json to fold in")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args()
    return _selftest() if a.selftest else run(a)


if __name__ == "__main__":
    sys.exit(main())
