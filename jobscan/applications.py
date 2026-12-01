#!/usr/bin/env python3
"""Application tracker: read-only report joining dashboard status to tailored resumes.

Sources (nothing is written except an optional --csv):
  ../dashboard-state.json      status / notes / statusAt per job (page working copy)
  ../job-dashboard-data.json   fallback status for jobs the page has not loaded
  http://127.0.0.1:8787/api/sync   the cross-device status sheet, read through the
                                   local server (it injects the token; this script
                                   never sees it). Skipped with a warning if the
                                   server is down or with --no-sheet.
  ../tailored/                 generated resumes and cover letters, matched by company

Answers: what did I apply to, with which resume, and what needs follow-up?

Precedence: the sheet wins over the page, matching the page's own load-time overlay.
Dates: `statusAt` (stamped by the page on each status change) beats the sheet's
`updatedAt`. Many rows sharing one sheet date is a bulk mark, not a real apply
date, so those show as "~date (bulk)". A bulk date is a lower bound, so follow-up
ages computed from it are still valid ("at least N days").

Usage:
  python applications.py [--followup-days 10] [--csv out.csv] [--no-sheet]
  python applications.py --selftest
"""
import argparse
import collections
import csv
import datetime as dt
import json
import os
import re
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import candidate  # noqa: E402
from filters import normalize_url  # noqa: E402

ROOT = os.path.join(HERE, "..")
SHEET_URL = "http://127.0.0.1:8787/api/sync"
ACTIVE = {"applied", "oa", "interview", "offer"}
BULK_MIN = 8  # this many sheet rows on one date = a bulk mark, not a real apply date
FILE_RE = re.compile(r"^%s_(?P<co>[^_]+)_(?P<role>.+)\.pdf$" % re.escape(candidate.file_prefix()), re.I)
SLUG_RE = re.compile(r"(?:ashbyhq\.com|lever\.co|greenhouse\.io|smartrecruiters\.com)/([^/]+)")


def norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def same_company(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return False
    if a == b:
        return True
    short, long_ = sorted((a, b), key=len)
    return len(short) >= 4 and long_.startswith(short)


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def load_jobs(root):
    """Return {url: job}. Page state wins over the data file; the data file only
    fills in jobs the page has not loaded."""
    jobs = {}
    for j in _read_json(os.path.join(root, "job-dashboard-data.json")) or []:
        if j.get("url"):
            jobs[j["url"]] = dict(j)
    keys = (_read_json(os.path.join(root, "dashboard-state.json")) or {}).get("keys", {})
    try:
        for j in json.loads(keys.get("jobdash_job_dashboard_v3", "[]")):
            if j.get("url"):
                data = jobs.get(j["url"], {})
                merged = {**data, **j}
                # Ranking fields the scan owns: the data file is newer than a page copy
                # saved before the scan scored the role (fit.py regrades match too).
                for k in SCAN_OWNED:
                    if k in data:
                        merged[k] = data[k]
                jobs[j["url"]] = merged
    except (ValueError, TypeError):
        pass
    return jobs


SCAN_OWNED = ("fit", "fitNote", "h1b", "match")


def load_url_hints(root):
    """{normalized url: {company, title}} for jobs no longer on the dashboard, from
    the removed-jobs list and the saved-resume index. Used only to name sheet rows."""
    hints = {}
    keys = (_read_json(os.path.join(root, "dashboard-state.json")) or {}).get("keys", {})
    for name in ("jobdash_removed_jobs_v1", "jobdash_resumes_v1"):
        try:
            data = json.loads(keys.get(name, "null"))
        except (ValueError, TypeError):
            continue
        items = data.items() if isinstance(data, dict) else ((j.get("url"), j) for j in data or [])
        for url, j in items:
            if url and isinstance(j, dict) and j.get("company"):
                hints.setdefault(normalize_url(url), {"company": j["company"], "title": j.get("title", "")})
    return hints


def fetch_sheet(url=SHEET_URL, timeout=20):
    """Return {url: {status, notes, updatedAt}} or None if unreachable."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8"))
        return d["statuses"] if d.get("ok") else None
    except Exception:
        return None


def merge_sheet(jobs, sheet, hints=None):
    """Overlay sheet statuses onto jobs. Returns (jobs, stats). Does not mutate input.

    Sheet non-pending status wins. A job with no statusAt takes the sheet's
    updatedAt with dateSource='sheet', or 'sheet-bulk' when BULK_MIN+ sheet rows
    share that date. Sheet URLs absent from `jobs` become new rows, named from
    `hints` or the URL slug.
    """
    hints = hints or {}
    out = {u: dict(j) for u, j in jobs.items()}
    by_norm = {normalize_url(u): u for u in out}
    live = {u: v for u, v in sheet.items() if (v or {}).get("status") not in (None, "", "pending")}
    date_count = collections.Counter((v.get("updatedAt") or "")[:10] for v in live.values())
    stats = {"sheet_rows": len(live), "upgraded": 0, "conflicts": 0, "sheet_only": 0}
    for url, v in live.items():
        day = (v.get("updatedAt") or "")[:10]
        src = "sheet-bulk" if day and date_count[day] >= BULK_MIN else "sheet"
        key = by_norm.get(normalize_url(url))
        if key is None:
            h = hints.get(normalize_url(url), {})
            m = SLUG_RE.search(url)
            out[url] = {"url": url, "company": h.get("company") or (m.group(1) if m else url.split("/")[2] if "//" in url else url),
                        "title": h.get("title") or "(no longer on dashboard)", "status": v["status"],
                        "notes": v.get("notes", ""), "statusAt": v.get("updatedAt", ""), "dateSource": src, "sheetOnly": True}
            stats["sheet_only"] += 1
            continue
        j = out[key]
        if j.get("status") in (None, "", "pending"):
            stats["upgraded"] += 1
        elif j["status"] != v["status"]:
            stats["conflicts"] += 1
        j["status"] = v["status"]
        if v.get("notes") and not j.get("notes"):
            j["notes"] = v["notes"]
        if not j.get("statusAt") and v.get("updatedAt"):
            j["statusAt"], j["dateSource"] = v["updatedAt"], src
    return out, stats


def merge_store(jobs, events):
    """Fill missing statusAt from the event store. Only when the stored event agrees
    with the job's current status, so a stale event never dates a newer status.
    Does not mutate input. events: store.current_events() output."""
    out = {u: dict(j) for u, j in jobs.items()}
    for url, j in out.items():
        if j.get("statusAt") or j.get("status") not in ACTIVE:
            continue
        ev = events.get(normalize_url(url))
        if ev and ev["status"] == j["status"]:
            j["statusAt"] = ev["ts"]
            j["dateSource"] = "sheet-bulk" if ev["bulk"] else "store"
    return out


def load_store_events(root):
    """Latest status event per URL from ../applications.db, or {} when there is none.
    Never creates the DB: this module is read-only."""
    path = os.path.join(root, "applications.db")
    if not os.path.exists(path):
        return {}
    try:
        import store
        conn = store.connect(path)
        try:
            return store.current_events(conn)
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 -- a broken DB must not break the report
        return {}


def scan_resumes(tailored_dir):
    """Return [{company, role, kind, path, mtime}] for each PDF (docx twins ignored)."""
    out = []
    for dp, _, files in os.walk(tailored_dir):
        for fn in files:
            m = FILE_RE.match(fn)
            if not m or "preview" in fn.lower():
                continue
            role = m.group("role")
            p = os.path.join(dp, fn)
            out.append({"company": m.group("co"), "role": role,
                        "kind": "cover" if "coverletter" in role.lower() else "resume",
                        "path": os.path.relpath(p, tailored_dir).replace(os.sep, "/"),
                        "mtime": dt.date.fromtimestamp(os.path.getmtime(p)).isoformat(),
                        "mtimeTs": os.path.getmtime(p)})
    return out


def build_report(jobs, resumes, today, followup_days=10):
    tracked = [j for j in jobs.values() if j.get("status") in ACTIVE]
    rows = []
    for j in sorted(tracked, key=lambda x: (x.get("statusAt") or "9", x.get("company", ""))):
        mine = [r for r in resumes if same_company(r["company"], j.get("company"))]
        at = (j.get("statusAt") or "")[:10]
        rows.append({"company": j.get("company", ""), "title": j.get("title", ""),
                     "status": j["status"], "statusAt": at or "unknown",
                     "dateSource": j.get("dateSource", "page" if at else ""),
                     "ageDays": (today - dt.date.fromisoformat(at)).days if at else None,
                     "resumes": [r["path"] for r in mine if r["kind"] == "resume"],
                     "covers": [r["path"] for r in mine if r["kind"] == "cover"],
                     "url": j.get("url", ""), "notes": j.get("notes", "")})
    applied_cos = [j.get("company") for j in tracked]
    orphan = [r for r in resumes if r["kind"] == "resume"
              and not any(same_company(r["company"], c) for c in applied_cos)]
    groups = collections.defaultdict(list)
    for r in rows:
        groups[(norm(r["company"]), norm(r["title"]))].append(r)
    return {"rows": rows,
            "no_resume": [r for r in rows if not r["resumes"]],
            "followup": [r for r in rows if r["status"] == "applied"
                         and r["ageDays"] is not None and r["ageDays"] >= followup_days],
            "tailored_not_applied": sorted({(r["company"], r["path"], r["mtime"]) for r in orphan}),
            "possible_dupes": [v for v in groups.values() if len(v) > 1]}


def _when(r):
    if r["statusAt"] == "unknown":
        return "date unknown"
    return "~%s (bulk)" % r["statusAt"] if r["dateSource"] == "sheet-bulk" else r["statusAt"]


def render(rep, followup_days, notes=()):
    L = list(notes)
    rows = rep["rows"]
    L.append("APPLICATIONS: %d tracked" % len(rows))
    for r in rows:
        res = ", ".join(r["resumes"]) or "NO TAILORED RESUME"
        L.append("  [%-9s] %-22s | %s | %s | %s" % (r["status"], _when(r), r["company"], r["title"][:46], res))
    L.append("")
    L.append("FOLLOW-UP DUE (applied at least %d days ago, no status change): %d" % (followup_days, len(rep["followup"])))
    for r in rep["followup"]:
        L.append("  %s | %s | >=%s days | %s" % (r["company"], r["title"][:46], r["ageDays"], r["url"]))
    L.append("")
    L.append("APPLIED WITHOUT A TAILORED RESUME (master resume sent, or filename not matched): %d" % len(rep["no_resume"]))
    for r in rep["no_resume"]:
        L.append("  %s | %s" % (r["company"], r["title"][:60]))
    L.append("")
    L.append("POSSIBLE DUPLICATES (same company + title, several rows): %d" % len(rep["possible_dupes"]))
    for g in rep["possible_dupes"]:
        L.append("  %s | %s | x%d" % (g[0]["company"], g[0]["title"][:50], len(g)))
    L.append("")
    L.append("TAILORED BUT NOT MARKED APPLIED (resume exists, no active role at that company): %d" % len(rep["tailored_not_applied"]))
    for co, p, mt in rep["tailored_not_applied"]:
        L.append("  %s | %s | tailored %s" % (co, p, mt))
    return "\n".join(L)


def write_csv(rep, path):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["company", "title", "status", "statusAt", "dateSource", "ageDays", "resumes", "covers", "url", "notes"])
        for r in rep["rows"]:
            w.writerow([r["company"], r["title"], r["status"], r["statusAt"], r["dateSource"], r["ageDays"],
                        "; ".join(r["resumes"]), "; ".join(r["covers"]), r["url"], r["notes"]])


def _selftest():
    fails, ran = [], [0]
    _P = candidate.file_prefix()

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    check("norm", norm("Scale AI"), "scaleai")
    check("exact company", same_company("ScaleAI", "Scale AI"), True)
    check("prefix company", same_company("Purestorage", "Pure Storage Inc"), True)
    check("short prefix rejected", same_company("Go", "Google"), False)
    check("subsidiary prefix", same_company("Amazon", "Amazon Web Services"), True)
    check("unrelated", same_company("Clera", "Cisco"), False)
    check("file regex", bool(FILE_RE.match(_P + "_Cisco_FS-BE.pdf")), True)
    check("file regex ignores docx", bool(FILE_RE.match(_P + "_Cisco_FS-BE.docx")), False)

    import tempfile
    td = tempfile.mkdtemp()
    with open(os.path.join(td, "job-dashboard-data.json"), "w", encoding="utf-8") as f:
        json.dump([{"url": "https://s.co/1", "title": "SWE", "match": "🔥 Strong", "fit": 80}], f)
    with open(os.path.join(td, "dashboard-state.json"), "w", encoding="utf-8") as f:
        json.dump({"keys": {"jobdash_job_dashboard_v3": json.dumps([{"url": "https://s.co/1", "match": "✅ Good",
                                                                    "status": "applied", "notes": "n"}])}}, f)
    lj = load_jobs(td)["https://s.co/1"]
    check("load_jobs: page status wins, scan ranking fields win",
          (lj["status"], lj["notes"], lj["match"], lj["fit"]), ("applied", "n", "🔥 Strong", 80))

    today = dt.date(2026, 9, 30)
    jobs = {
        "https://x.co/1": {"url": "https://x.co/1", "company": "Clera", "title": "Founding Engineer", "status": "applied", "statusAt": "2026-09-10T12:00:00Z"},
        "https://x.co/2": {"url": "https://x.co/2", "company": "Cisco", "title": "SWE", "status": "applied"},
        "https://x.co/3": {"url": "https://x.co/3", "company": "Acme", "title": "SWE", "status": "pending"},
        "https://x.co/4": {"url": "https://x.co/4", "company": "Recent", "title": "SWE", "status": "applied", "statusAt": "2026-09-29T00:00:00Z"},
    }
    resumes = [
        {"company": "Clera", "role": "FND", "kind": "resume", "path": _P + "_Clera_FND.pdf", "mtime": "m"},
        {"company": "Acme", "role": "SWE", "kind": "resume", "path": _P + "_Acme_SWE.pdf", "mtime": "m"},
    ]
    rep = build_report(jobs, resumes, today, 10)
    check("tracked count", len(rep["rows"]), 3)
    check("resume matched", [r["resumes"] for r in rep["rows"] if r["company"] == "Clera"], [[_P + "_Clera_FND.pdf"]])
    check("no resume flagged", sorted(r["company"] for r in rep["no_resume"]), ["Cisco", "Recent"])
    check("followup only aged", [r["company"] for r in rep["followup"]], ["Clera"])
    check("unknown date never overdue", "Cisco" in [r["company"] for r in rep["followup"]], False)
    check("orphan resume", rep["tailored_not_applied"], [("Acme", _P + "_Acme_SWE.pdf", "m")])

    # --- sheet merge ---
    sheet = {
        "https://x.co/2/apply": {"status": "applied", "updatedAt": "2026-09-01T00:00:00Z"},   # dedups to x.co/2, backfills date
        "https://x.co/3": {"status": "interview", "updatedAt": "2026-09-05T00:00:00Z"},      # upgrades a pending job
        "https://x.co/1": {"status": "offer", "updatedAt": "2026-09-20T00:00:00Z"},          # conflicts with page, keeps page date
        "https://jobs.ashbyhq.com/gone/abc": {"status": "applied", "updatedAt": "2026-09-02T00:00:00Z"},  # sheet-only
        "https://x.co/pend": {"status": "pending", "updatedAt": "2026-09-02T00:00:00Z"},     # ignored
    }
    merged, st = merge_sheet(jobs, sheet, {normalize_url("https://jobs.ashbyhq.com/gone/abc"): {"company": "Gone Inc", "title": "Eng"}})
    check("input not mutated", jobs["https://x.co/3"]["status"], "pending")
    check("upgraded", st["upgraded"], 1)
    check("conflicts", st["conflicts"], 1)
    check("sheet only", st["sheet_only"], 1)
    check("sheet wins status", merged["https://x.co/1"]["status"], "offer")
    check("page date kept", merged["https://x.co/1"]["statusAt"], "2026-09-10T12:00:00Z")
    check("date backfilled", merged["https://x.co/2"]["statusAt"], "2026-09-01T00:00:00Z")
    check("apply-suffix deduped", len([u for u in merged if "x.co/2" in u]), 1)
    check("sheet-only named from hint", merged["https://jobs.ashbyhq.com/gone/abc"]["company"], "Gone Inc")
    check("pending sheet row ignored", "https://x.co/pend" in merged, False)
    m3, _ = merge_sheet({}, {"https://jobs.lever.co/acme/%d" % i: {"status": "applied", "updatedAt": "2026-08-26T01:00:00Z"} for i in range(BULK_MIN)})
    check("bulk date detected", {j["dateSource"] for j in m3.values()}, {"sheet-bulk"})
    check("slug used when no hint", next(iter(m3.values()))["company"], "acme")
    m4, _ = merge_sheet({}, {"https://jobs.lever.co/acme/1": {"status": "applied", "updatedAt": "2026-08-26T01:00:00Z"}})
    check("single date not bulk", next(iter(m4.values()))["dateSource"], "sheet")
    check("unreachable sheet returns None", fetch_sheet("http://127.0.0.1:9/api/sync", timeout=1), None)
    dup = build_report({"a": {"url": "a", "company": "Scale AI", "title": "SWE", "status": "applied"},
                        "b": {"url": "b", "company": "scaleai", "title": "SWE", "status": "applied"}}, [], today)
    check("possible dupes found", len(dup["possible_dupes"]), 1)

    ev = {normalize_url("https://x.co/2"): {"status": "applied", "ts": "2026-08-26T01:00:00.000Z", "bulk": True},
          normalize_url("https://x.co/4"): {"status": "interview", "ts": "2026-09-01T00:00:00.000Z", "bulk": False}}
    ms = merge_store(jobs, ev)
    check("store fills missing date", (ms["https://x.co/2"]["statusAt"], ms["https://x.co/2"]["dateSource"]), ("2026-08-26T01:00:00.000Z", "sheet-bulk"))
    check("store never overrides an existing date", ms["https://x.co/1"]["statusAt"], "2026-09-10T12:00:00Z")
    check("stale store event ignored when status differs", "statusAt" in ms["https://x.co/4"] and ms["https://x.co/4"]["statusAt"] != "2026-09-29T00:00:00Z", False)
    check("merge_store does not mutate input", "statusAt" in jobs["https://x.co/2"], False)

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--followup-days", type=int, default=10)
    ap.add_argument("--csv")
    ap.add_argument("--no-sheet", action="store_true", help="skip the status sheet (page + data file only)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    jobs, notes = load_jobs(ROOT), []
    if not a.no_sheet:
        sheet = fetch_sheet()
        if sheet is None:
            notes += ["WARNING: status sheet unreachable (is the dashboard server running?). Page + data file only.", ""]
        else:
            jobs, st = merge_sheet(jobs, sheet, load_url_hints(ROOT))
            notes += ["Sheet merged: %(sheet_rows)d active rows, %(upgraded)d upgraded pending->active, "
                      "%(conflicts)d status conflicts (sheet won), %(sheet_only)d only in the sheet." % st, ""]
    jobs = merge_store(jobs, load_store_events(ROOT))
    rep = build_report(jobs, scan_resumes(os.path.join(ROOT, "tailored")), candidate.local_today(), a.followup_days)
    print(render(rep, a.followup_days, notes))
    if a.csv:
        write_csv(rep, a.csv)
        print("\nwrote " + a.csv)
    return 0


if __name__ == "__main__":
    sys.exit(main())
