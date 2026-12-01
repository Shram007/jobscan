#!/usr/bin/env python3
"""Daily digest: what to apply to, what is new, what needs a follow-up.

Written to ../digest/YYYY-MM-DD.md so you read one page instead of opening the
dashboard. Sections:

  Apply next       top of the ranked queue (apply_queue.py), with time estimates
  New since N days Strong/Good roles that appeared recently and are still pending
  Follow-ups due   applied N+ days ago with no status change (applications.py)
  Funnel           counts by current status from the event store (store.py)

Bulk-stamped dates (many roles marked at once) are shown as a lower bound, not as a
real apply date.

  python digest.py [--no-sheet] [--notify] [--queue 5] [--new-days 2] [--followup-days 10]
  python digest.py --selftest

--notify shows a Windows tray balloon with the headline numbers. --no-sheet skips the
status-sheet fetch (use it where the local server is not reachable, e.g. the cloud scan).
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import apply_queue  # noqa: E402
import applications  # noqa: E402
import candidate  # noqa: E402
import removals  # noqa: E402
import store  # noqa: E402

ROOT = os.path.dirname(HERE)
DIGEST_DIR = os.path.join(ROOT, "digest")


def new_roles(jobs, today, days, cfg, blocked=frozenset(), limit=8):
    """Pending Strong/Good roles first seen (or posted) in the last `days` days."""
    from filters import normalize_url
    blocked = {normalize_url(u) for u in blocked}
    cutoff = today - dt.timedelta(days=days)
    out = []
    for url, j in jobs.items():
        if (j.get("status") or "pending") != "pending" or normalize_url(url) in blocked:
            continue
        seen = max((d for d in (apply_queue._job_date({"postedDate": j.get("postedDate")}),
                                apply_queue._job_date({"discoveredDate": j.get("discoveredDate")})) if d), default=None)
        g = apply_queue._grade(j.get("match"))
        if seen and seen >= cutoff and g in ("strong", "good"):
            out.append({"company": j.get("company", ""), "title": j.get("title", ""), "grade": g,
                        "url": url, "seen": seen.isoformat()})
    out.sort(key=lambda x: (x["grade"] != "strong", -dt.date.fromisoformat(x["seen"]).toordinal(), x["company"]))
    return out[:limit], len(out)


def referral_followups(jobs, asks, today, days=5):
    """Companies where a referral was asked `days`+ days ago and no role there has been
    applied to since. [{company, ageDays}], oldest first. Pure."""
    out = []
    for company, ts in (asks or {}).items():
        try:
            age = (today - dt.date.fromisoformat(ts[:10])).days
        except ValueError:
            continue
        if age < days:
            continue
        applied = any(applications.same_company(j.get("company"), company) and j.get("status") not in (None, "", "pending")
                      for j in jobs.values())
        if not applied:
            out.append({"company": company, "ageDays": age})
    return sorted(out, key=lambda r: -r["ageDays"])


def render_digest(today, queue_items, new_items, new_total, new_days, followups, followup_days, funnel, bulk_note, removed=None,
                  referral_due=None):
    L = ["# Job digest, %s" % today.isoformat(), ""]
    total_min = sum(i["estMinutes"] for i in queue_items)
    L.append("## Apply next (%d roles, about %d min)" % (len(queue_items), total_min))
    if not queue_items:
        L.append("Nothing eligible.")
    group = None
    for n, i in enumerate(queue_items, 1):
        if i.get("group") and i["group"] != group:
            group = i["group"]
            L.append("**%s**" % ("Referral companies" if group == "referral" else "Other companies"))
        sc = "" if i.get("score") is None else " | match %s%d" % ("~" if i.get("scoreEst") else "", i["score"])
        L.append("%d. %s**%s** | %s | ~%dm | %s%s%s" % (n, "ASK %s for a referral: " % i["referrer"] if i.get("action") == "ask" else "",
                                                    i["company"], i["title"], i["estMinutes"], i["ats"], sc,
                                                    "" if i["resumes"] else " | needs resume"))
        L.append("   %s" % i["url"])
    L += ["", "## New in the last %d day(s): %d Strong/Good pending" % (new_days, new_total)]
    for r in new_items:
        L.append("- [%s] %s | %s (%s) %s" % (r["grade"], r["company"], r["title"], r["seen"], r["url"]))
    L += ["", "## Follow-ups due (applied %d+ days ago, no status change): %d" % (followup_days, len(followups))]
    for r in followups[:12]:
        L.append("- %s | %s | at least %d days | %s" % (r["company"], r["title"], r["ageDays"], r["url"]))
    if len(followups) > 12:
        L.append("- ... and %d more (python jobscan/applications.py)" % (len(followups) - 12))
    if referral_due:
        L += ["", "## Referral asks with no application yet: %d" % len(referral_due)]
        for r in referral_due[:12]:
            L.append("- %s | asked %d days ago: nudge your referrer, or apply without it" % (r["company"], r["ageDays"]))
    if bulk_note:
        L.append("")
        L.append("_%d of these were marked in one bulk edit, so their ages are lower bounds._" % bulk_note)
    cur = funnel.get("current", {})
    L += ["", "## Funnel", "- ever applied: %d" % funnel.get("ever_applied", 0)]
    for status in ("applied", "oa", "interview", "offer", "rejected"):
        if cur.get(status):
            L.append("- %s: %d" % (status, cur[status]))
    if removed:
        L.append("- removed from the board: %d closed postings, %d not a fit (your decision)" % (removed["closed"], removed["not_a_fit"]))
    if not any(cur.get(s) for s in ("oa", "interview", "offer", "rejected")):
        L.append("- no responses recorded yet (interview, offer or rejection). Set a role's status when you hear back so this fills in.")
    return "\n".join(L) + "\n"


def removed_counts(root=ROOT):
    """Closed vs not-a-fit counts from the page state, legacy entries reclassified by evidence."""
    keys = (applications._read_json(os.path.join(root, "dashboard-state.json")) or {}).get("keys", {})
    try:
        items = json.loads(keys.get(store.REMOVED_KEY, "[]"))
    except ValueError:
        return None
    items, _ = removals.reclassify_legacy(items, apply_queue.latest_verdicts(os.path.join(root, "check-active-log.jsonl")))
    return removals.counts(items)


def notify(title, text):
    """Windows tray balloon via PowerShell, no modules needed. Best effort."""
    ps = ("Add-Type -AssemblyName System.Windows.Forms;"
          "$n=New-Object System.Windows.Forms.NotifyIcon;$n.Icon=[System.Drawing.SystemIcons]::Information;"
          "$n.Visible=$true;$n.ShowBalloonTip(10000,$args[0],$args[1],'Info');Start-Sleep -Seconds 11;$n.Dispose()")
    try:
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps, title, text],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def build(use_sheet=True, queue_n=5, new_days=2, followup_days=10, today=None):
    today = today or candidate.local_today()
    ctx = apply_queue.load_context(use_sheet=use_sheet)
    cfg = apply_queue.load_config()
    q = apply_queue.build_queue(ctx["jobs"], ctx["resumes"], cfg, today, ctx["blocked"], ctx["verdicts"],
                                ctx["excluded"], queue_n, scores=ctx["scores"],
                                referral_companies=ctx["referralCompanies"],
                                referrals=ctx["referrals"], asks=ctx["asks"])
    new_items, new_total = new_roles(ctx["jobs"], today, new_days, cfg, ctx["blocked"])
    rep = applications.build_report(ctx["jobs"], ctx["resumes"], today, followup_days)
    conn = store.connect()
    try:
        fun = store.funnel(conn)
    finally:
        conn.close()
    bulk = sum(1 for r in rep["followup"] if r["dateSource"] == "sheet-bulk")
    ref_due = referral_followups(ctx["jobs"], ctx["asks"], today)
    md = render_digest(today, q, new_items, new_total, new_days, rep["followup"], followup_days, fun, bulk, removed_counts(),
                       ref_due)
    return md, {"queue": len(q), "new": new_total, "followups": len(rep["followup"])}


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    today = dt.date(2026, 9, 20)
    cfg = apply_queue.load_config(os.path.join(HERE, "no-such-file.json"))

    def job(url, company, match, posted=None, disc=None, status=None):
        return {"url": url, "company": company, "title": "SWE", "match": match, "postedDate": posted or "",
                "discoveredDate": disc or "", "status": status or "pending"}

    jobs = {
        "https://a.co/1": job("https://a.co/1", "New Strong", "🔥 Strong", "2026-09-19"),
        "https://a.co/2": job("https://a.co/2", "New Good", "✅ Good", None, "2026-09-20"),
        "https://a.co/3": job("https://a.co/3", "New Partial", "🟡 Partial", "2026-09-20"),
        "https://a.co/4": job("https://a.co/4", "Old Strong", "🔥 Strong", "2026-09-01"),
        "https://a.co/5": job("https://a.co/5", "Applied", "🔥 Strong", "2026-09-20", status="applied"),
        "https://a.co/6": job("https://a.co/6", "Blocked", "🔥 Strong", "2026-09-20"),
    }
    items, total = new_roles(jobs, today, 2, cfg, blocked={"https://a.co/6/apply"})
    check("new: strong and good only, recent, pending, not blocked", [i["company"] for i in items], ["New Strong", "New Good"])
    check("new: total", total, 2)
    check("new: strong sorts first", items[0]["grade"], "strong")
    check("new: limit", len(new_roles(jobs, today, 2, cfg, limit=1)[0]), 1)
    check("new: undated job ignored", new_roles({"u": job("u", "X", "🔥 Strong")}, today, 2, cfg)[1], 0)

    q = [{"company": "Clera", "title": "Eng", "estMinutes": 8, "ats": "ashby", "resumes": ["r.pdf"], "url": "https://x/1"},
         {"company": "Beta", "title": "Dev", "estMinutes": 35, "ats": "other", "resumes": [], "url": "https://x/2"}]
    fu = [{"company": "Old Co", "title": "SWE", "ageDays": 25, "url": "https://x/3"}]
    md = render_digest(today, q, items, total, 2, fu, 10, {"current": {"applied": 3}, "ever_applied": 4}, 1)
    check("digest header", md.startswith("# Job digest, 2026-09-20"), True)
    check("digest queue total minutes", "about 43 min" in md, True)
    check("digest flags missing resume", "needs resume" in md, True)
    check("digest follow-up line", "Old Co | SWE | at least 25 days" in md, True)
    rj = {"u1": {"company": "Acme", "status": "pending"}, "u2": {"company": "Beta Inc", "status": "applied"}}
    due = referral_followups(rj, {"Acme": "2026-09-01T00:00:00Z", "Beta": "2026-09-01T00:00:00Z",
                                  "Gamma": "2026-09-19T00:00:00Z"}, dt.date(2026, 9, 20))
    check("referral follow-up: old ask, nothing applied", due, [{"company": "Acme", "ageDays": 19}])
    md_r = render_digest(dt.date(2026, 9, 20), [], [], 0, 2, [], 10, {}, 0, None, due)
    check("referral follow-up rendered", "Acme | asked 19 days ago" in md_r, True)
    check("digest bulk note", "marked in one bulk edit" in md, True)
    check("digest funnel", "ever applied: 4" in md, True)
    check("digest separates closed from not a fit", "3 closed postings, 1 not a fit (your decision)" in render_digest(
        today, [], [], 0, 2, [], 10, {}, 0, {"closed": 3, "not_a_fit": 1}), True)
    check("digest omits removal line when unknown", "removed from the board" in render_digest(today, [], [], 0, 2, [], 10, {}, 0), False)
    check("digest hints when no responses", "no responses recorded yet" in md, True)
    md2 = render_digest(today, [], [], 0, 2, [], 10, {"current": {"interview": 1}, "ever_applied": 5}, 0)
    check("digest empty queue", "Nothing eligible." in md2, True)
    check("digest no hint once a response exists", "no responses recorded yet" in md2, False)
    check("digest truncates long follow-up list", "and 3 more" in render_digest(
        today, [], [], 0, 2, [dict(fu[0], company="C%d" % i) for i in range(15)], 10, {}, 0), True)

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-sheet", action="store_true")
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--queue", type=int, default=5)
    ap.add_argument("--new-days", type=int, default=2)
    ap.add_argument("--followup-days", type=int, default=10)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    md, n = build(not a.no_sheet, a.queue, a.new_days, a.followup_days)
    os.makedirs(DIGEST_DIR, exist_ok=True)
    path = os.path.join(DIGEST_DIR, candidate.local_today().isoformat() + ".md")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(md)
    print(md)
    print("wrote " + path)
    if a.notify:
        notify("Job digest", "%d to apply next, %d new Strong/Good, %d follow-ups due" % (n["queue"], n["new"], n["followups"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
