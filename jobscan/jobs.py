#!/usr/bin/env python3
"""`jobs`: the job dashboard from a terminal.

Talks to the same local server the dashboard page uses (serve.py, 127.0.0.1:8787),
so a role marked here shows on the page within a few seconds, and the page's marks
show here. When the server is not running, the read-only commands (next, show,
status) read the files directly; anything that changes state asks you to start it
(start-dashboard.bat or `python jobscan/serve.py`).

  jobs next [--minutes 30] [--limit 10]   ranked Apply Next list (numbers stick for the commands below)
  jobs show 3 [--jd]                      fit, missing skills, H-1B record, resume, link (--jd prints the description)
  jobs apply 3                            open the posting, build the apply pack, then ask "submitted?"
  jobs mark 3 applied|oa|interview|offer|rejected|pending|closed|notfit
  jobs ask 3                              referral draft to the clipboard + log the ask
  jobs tailor 3 [--local] [--cover-letter]  cloud tailoring by default (credit), --local uses plan usage
  jobs open 3                             open the role's tailored resume PDF
  jobs status                             tailoring runs, estimated spend, follow-ups due
  jobs sync                               pull the cloud's results, push Not a Fit marks
  jobs inbox [fetch|list|accept N|dismiss N]  status changes suggested from application emails
  jobs tui                                interactive terminal dashboard: browse, tailor (t), apply (a), ask referrer (l), view PDF (v), mark (m); needs pip install textual

A role can be named by its number from the last `jobs next`, by URL, or by a word
from its company or title ("jobs show stripe").
"""
import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import applications  # noqa: E402
from filters import normalize_url  # noqa: E402

PORT = int(os.environ.get("JOBDASH_PORT") or 8787)
LAST = os.path.join(ROOT, ".jobs-last.json")
REMOVE_REASON = {"closed": "inactive", "notfit": "manual", "not-a-fit": "manual"}
STATUSES = ("pending", "applied", "oa", "interview", "offer", "rejected")


class ServerDown(Exception):
    pass


def api(method, path, body=None, port=PORT, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request("http://127.0.0.1:%d%s" % (port, path), data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8") or "{}")
        except ValueError:
            return {"ok": False, "error": "HTTP %d" % e.code}
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        raise ServerDown(str(e)) from e


def need_server():
    print("The dashboard server is not running. Start it with start-dashboard.bat (or: python jobscan/serve.py).")
    return 3


# ── naming a role ─────────────────────────────────────────────────────────────

def save_last(items, path=LAST):
    with open(path, "w", encoding="utf-8") as f:
        json.dump([{"url": i["url"], "company": i.get("company", ""), "title": i.get("title", "")} for i in items], f)


def load_last(path=LAST):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def resolve(ref, jobs, last):
    """Return (job, None) or (None, message). jobs: {url: job}."""
    by_norm = {normalize_url(u): j for u, j in jobs.items()}
    ref = (ref or "").strip()
    if ref.isdigit():
        n = int(ref)
        if not 1 <= n <= len(last):
            return None, "no role #%d in the last list (run `jobs next` first)" % n
        j = by_norm.get(normalize_url(last[n - 1]["url"]))
        return (j, None) if j else (None, "role #%d is no longer on the board" % n)
    if ref.startswith("http"):
        j = by_norm.get(normalize_url(ref))
        return (j, None) if j else (None, "not a job on the dashboard: %s" % ref)
    word = ref.lower()
    hits = [j for j in jobs.values() if (j.get("status") or "pending") == "pending"
            and (word in (j.get("company") or "").lower() or word in (j.get("title") or "").lower())]
    if len(hits) == 1:
        return hits[0], None
    if not hits:
        return None, "no pending role matches %r" % ref
    lines = ["%d pending roles match %r; use a URL or a number from `jobs next`:" % (len(hits), ref)]
    lines += ["  %s | %s | %s" % (j.get("company"), j.get("title"), j.get("url")) for j in hits[:10]]
    return None, "\n".join(lines)


def _jobs():
    return applications.load_jobs(ROOT)


def _role(args):
    job, why = resolve(args.ref, _jobs(), load_last())
    if why:
        print(why)
    return job


# ── commands ──────────────────────────────────────────────────────────────────

def fmt_item(n, i):
    bits = []
    if i.get("action") == "ask":
        bits.append("ASK %s first" % (i.get("referrer") or "referrer"))
    if isinstance(i.get("fit"), int):
        bits.append("fit %d" % i["fit"])
    if isinstance(i.get("h1b"), int):
        bits.append("H-1B %d" % i["h1b"] if i["h1b"] else "no H-1B record")
    bits.append("~%dm" % i.get("estMinutes", 0))
    bits.append("resume ready" if i.get("resumes") else "needs resume")
    return "%2d. %s | %s\n    %s\n    %s" % (n, i.get("company", ""), i.get("title", ""), " · ".join(bits), i["url"])


def cmd_next(a):
    q = "/api/queue?limit=%d%s" % (a.limit, "&minutes=%d" % a.minutes if a.minutes else "")
    try:
        r = api("GET", q)
        items = r.get("items", []) if r.get("ok") else []
        if not r.get("ok"):
            print("queue failed: %s" % r.get("error"))
            return 1
    except ServerDown:
        import apply_queue
        items = apply_queue.queue_for_today(a.minutes, a.limit, use_sheet=False)
        print("(server not running: read from files)")
    save_last(items)
    if not items:
        print("Nothing eligible right now.")
        return 0
    print("APPLY NEXT: %d role(s), ~%d min" % (len(items), sum(i.get("estMinutes", 0) for i in items)))
    for n, i in enumerate(items, 1):
        print(fmt_item(n, i))
    return 0


def cmd_show(a):
    j = _role(a)
    if not j:
        return 2
    resumes = [r for r in applications.scan_resumes(os.path.join(ROOT, "tailored"))
               if applications.same_company(r["company"], j.get("company"))]
    print("%s | %s" % (j.get("company"), j.get("title")))
    print("  %s" % j.get("url"))
    print("  status %s · match %s · posted %s · %s" % (j.get("status") or "pending", j.get("match", "?"),
                                                    j.get("postedDate") or "undated", j.get("location") or "no location"))
    if isinstance(j.get("fit"), int):
        print("  fit %d%s" % (j["fit"], " (%s)" % j["fitNote"] if j.get("fitNote") else ""))
    if isinstance(j.get("h1b"), int):
        print("  H-1B: %s" % ("%d engineering filings (latest year)" % j["h1b"] if j["h1b"] else "no filings found"))
    for r in resumes:
        print("  %s: tailored/%s (%s)" % (r["kind"], r["path"], r["mtime"]))
    if a.jd:
        import apply_pack
        text, src, warns = apply_pack.fetch_jd(j["url"])
        print("\n--- description (%s, %d chars) ---\n%s" % (src, len(text), text[:4000] or "; ".join(warns)))
    return 0


def _action(url, **fields):
    r = api("POST", "/api/job-action", dict(url=url, **fields))
    if not r.get("ok"):
        print("not changed: %s" % r.get("error"))
        return 1
    return 0


def mark_action(word):
    """'applied' -> {kind: status, ...}; 'closed' / 'notfit' -> {kind: remove, ...}; else None."""
    w = (word or "").lower()
    if w in REMOVE_REASON:
        return {"kind": "remove", "reason": REMOVE_REASON[w]}
    if w in STATUSES:
        return {"kind": "status", "status": w}
    return None


def cmd_mark(a):
    act = mark_action(a.status)
    if not act:
        print("status must be one of: %s, closed, notfit" % ", ".join(STATUSES))
        return 2
    j = _role(a)
    if not j:
        return 2
    what = a.status.lower()
    try:
        code = _action(j["url"], **act)
    except ServerDown:
        return need_server()
    if not code:
        print("%s | %s -> %s" % (j.get("company"), j.get("title"), what))
    return code


def build_pack(job):
    """Build the apply pack and open the posting. Returns (ok, message); raises ServerDown."""
    r = api("POST", "/api/apply-pack", {"url": job["url"], "open": True}, timeout=120)
    webbrowser.open(job["url"])
    if r.get("ok"):
        return True, "pack: %s · %s resume%s" % (r.get("dir"), r.get("resume_kind"),
                                                " · warnings: " + "; ".join(r["warnings"]) if r.get("warnings") else "")
    return False, "pack not built (%s); the posting is open." % r.get("error")


def cmd_apply(a, ask=input):
    j = _role(a)
    if not j:
        return 2
    try:
        _ok, msg = build_pack(j)
    except ServerDown:
        return need_server()
    print(msg)
    if ask("Submitted %s | %s? [y/N] " % (j.get("company"), j.get("title"))).strip().lower().startswith("y"):
        if not _action(j["url"], kind="status", status="applied"):
            print("marked applied.")
    return 0


def referral_draft(job, referrer, profile):
    first = (referrer or "").split(" ")[0] or "there"
    return ("Subject: Referral request: %s at %s\n\nHi %s,\n\nCould you please refer me to the following position?\n%s\n\n"
            "Please use %s for the referral.\n\nBest regards,\n%s\n") % (
        job.get("title"), job.get("company"), first, job.get("url"),
        profile.get("outreach_email") or profile.get("email") or "", profile.get("name") or "")


def to_clipboard(text):
    for cmd in (["clip"], ["pbcopy"], ["xclip", "-selection", "clipboard"]):
        try:
            subprocess.run(cmd, input=text, text=True, check=True, capture_output=True, timeout=10)
            return True
        except (OSError, subprocess.SubprocessError):
            continue
    return False


def ask_referral(job):
    """Referral draft to the clipboard plus an ask event. Returns (code, text, message).
    code 0 = done, 2 = no named referrer. Raises ServerDown (the draft is still copied)."""
    import apply_queue
    import candidate
    referrer = apply_queue.referrer_for(job.get("company"), candidate.load_referrals())
    if not referrer:
        return 2, "", "No named referrer for %s in referrals.json." % job.get("company")
    text = referral_draft(job, referrer, candidate.load())
    copied = to_clipboard(text)
    r = api("POST", "/api/referral-ask", {"url": job["url"], "company": job.get("company", "")})
    note = "draft %s; %s" % ("copied to the clipboard" if copied else "not copied (see terminal)",
                            "ask logged" if r.get("ok") else "ask not logged: %s" % r.get("error"))
    return 0, text, "%s: %s" % (referrer, note)


def cmd_ask(a):
    j = _role(a)
    if not j:
        return 2
    try:
        code, text, msg = ask_referral(j)
    except ServerDown:
        return need_server()
    if code:
        print(msg)
        return code
    print(text)
    print(msg)
    return 0


def start_tailor(job, mode="cloud", cover_letter=False):
    """Start a tailoring run. Returns (ok, message); raises ServerDown."""
    r = api("POST", "/api/tailor", {"url": job["url"], "mode": mode, "coverLetter": cover_letter})
    if not r.get("ok"):
        return False, "not started: %s" % r.get("error")
    run = r["run"]
    return True, "tailoring %s | %s (%s%s). `jobs status` shows progress; the PDF arrives in tailored/%s." % (
        run["company"], run["title"], run["mode"], ", with cover letter" if run["coverLetter"] else "",
        " after the cloud pushes it (jobs sync)" if run["mode"] == "cloud" else "")


def cmd_tailor(a):
    j = _role(a)
    if not j:
        return 2
    try:
        ok, msg = start_tailor(j, "local" if a.local else "cloud", a.cover_letter)
    except ServerDown:
        return need_server()
    print(msg)
    return 0 if ok else 1


def open_resume(job):
    """Open the newest tailored resume PDF for the job's company. Returns (code, message);
    code 2 = none yet. Without the server it returns the path instead of opening."""
    mine = sorted((r for r in applications.scan_resumes(os.path.join(ROOT, "tailored"))
                   if r["kind"] == "resume" and applications.same_company(r["company"], job.get("company"))),
                  key=lambda r: r["mtime"], reverse=True)
    if not mine:
        return 2, "No tailored resume for %s yet (jobs tailor)." % job.get("company")
    try:
        r = api("POST", "/api/open", {"path": mine[0]["path"]})
        return 0, ("opened " if r.get("opened") else "") + (r.get("path") or r.get("error", ""))
    except ServerDown:
        return 0, os.path.join(ROOT, "tailored", mine[0]["path"])


def cmd_open(a):
    j = _role(a)
    if not j:
        return 2
    code, msg = open_resume(j)
    print(msg)
    return code


def cmd_status(a):
    try:
        r = api("GET", "/api/tailor-jobs")
    except ServerDown:
        import tailor
        r = dict(tailor.status(do_sync=False), ok=True)
        print("(server not running: read from files)")
    s = r.get("spend") or {}
    print("Cloud tailoring: %d today (cap %d) · est. $%.2f of $%.2f budget used" % (
        s.get("cloudToday", 0), s.get("dailyCap", 0), s.get("estSpent", 0), s.get("budget", 0)))
    runs = [x for x in r.get("jobs", []) if x.get("status") != "done"][-10:]
    done = [x for x in r.get("jobs", []) if x.get("status") == "done"][-5:]
    for x in runs:
        print("  %-8s %s | %s (%s, %s)%s" % (x["status"], x["company"], x["title"], x["mode"], x["startedAt"][:16],
                                           "  " + x["sessionUrl"] if x.get("sessionUrl") else ""))
    for x in done:
        print("  done     %s | %s -> %s" % (x["company"], x["title"], ", ".join(x.get("files") or [])))
    import candidate
    rep = applications.build_report(_jobs(), [], candidate.local_today(), 10)
    if rep["followup"]:
        print("Follow-ups due (applied 10+ days ago, no change): %d" % len(rep["followup"]))
        for f in rep["followup"][:8]:
            print("  %s | %s | %s days" % (f["company"], f["title"], f["ageDays"]))
    return 0


def cmd_inbox(a):
    import inbox
    return inbox.main(a.rest)


def cmd_tui(a):
    import tui
    return tui.run()


def cmd_sync(a):
    import sync
    r = sync.sync(ROOT)
    for n in r["notes"]:
        print("sync: " + n)
    print("sync: up to date with origin/main." if r["ok"] else "sync: not synced. Run \"git status\" in the project folder.")
    return 0 if r["ok"] else 1


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    jobs = {"https://jobs.ashbyhq.com/acme/1": {"url": "https://jobs.ashbyhq.com/acme/1", "company": "Acme", "title": "SWE", "status": "pending"},
            "https://jobs.lever.co/beta/2": {"url": "https://jobs.lever.co/beta/2", "company": "Beta", "title": "Backend Engineer", "status": "pending"},
            "https://jobs.lever.co/beta/3": {"url": "https://jobs.lever.co/beta/3", "company": "Beta", "title": "ML Engineer", "status": "applied"},
            "https://x.co/4": {"url": "https://x.co/4", "company": "Gamma", "title": "Engineer", "status": "pending"},
            "https://x.co/5": {"url": "https://x.co/5", "company": "Gamma Labs", "title": "Engineer II", "status": "pending"}}
    last = [{"url": "https://jobs.lever.co/beta/2"}, {"url": "https://gone.example/9"}]
    check("number from last list", resolve("1", jobs, last)[0]["company"], "Beta")
    check("number out of range", "no role #5" in resolve("5", jobs, last)[1], True)
    check("number for a removed role", "no longer on the board" in resolve("2", jobs, last)[1], True)
    check("url (apply-suffix normalised)", resolve("https://jobs.ashbyhq.com/acme/1/apply", jobs, last)[0]["title"], "SWE")
    check("unknown url", "not a job" in resolve("https://nope.example/1", jobs, last)[1], True)
    check("word: single pending match (applied ignored)", resolve("beta", jobs, last)[0]["title"], "Backend Engineer")
    check("word: ambiguous lists choices", resolve("gamma", jobs, last)[1].startswith("2 pending roles match"), True)
    check("word: no match", resolve("zeta", jobs, last)[1], "no pending role matches 'zeta'")

    item = {"company": "Acme", "title": "SWE", "url": "u", "action": "ask", "referrer": "Pat", "fit": 82, "h1b": 0,
            "estMinutes": 3, "resumes": []}
    line = fmt_item(1, item)
    check("list line shows ask, fit, H-1B", ("ASK Pat first" in line, "fit 82" in line, "no H-1B record" in line), (True, True, True))
    d = referral_draft({"title": "SWE", "company": "Acme", "url": "https://a"}, "Pat Lee", {"name": "Sam", "email": "s@x"})
    check("referral draft matches the page's", ("Hi Pat," in d, "Please use s@x" in d, d.startswith("Subject: Referral request: SWE at Acme")),
          (True, True, True))

    import tempfile
    p = os.path.join(tempfile.mkdtemp(), "last.json")
    save_last([{"url": "u1", "company": "A", "title": "T", "extra": 1}], p)
    check("last list round trip", load_last(p), [{"url": "u1", "company": "A", "title": "T"}])
    check("missing last list", load_last(p + "x"), [])
    try:
        api("GET", "/api/queue", port=1, timeout=2)
        check("server down raises", False, True)
    except ServerDown:
        check("server down raises", True, True)

    check("mark: status", mark_action("Applied"), {"kind": "status", "status": "applied"})
    check("mark: closed is a removal", mark_action("closed"), {"kind": "remove", "reason": "inactive"})
    check("mark: notfit is a removal", mark_action("notfit"), {"kind": "remove", "reason": "manual"})
    check("mark: junk refused", mark_action("maybe"), None)

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="jobs", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--selftest", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("next")
    p.add_argument("--minutes", type=int)
    p.add_argument("--limit", type=int, default=10)
    p = sub.add_parser("show")
    p.add_argument("ref")
    p.add_argument("--jd", action="store_true")
    for name in ("apply", "ask", "open"):
        sub.add_parser(name).add_argument("ref")
    p = sub.add_parser("mark")
    p.add_argument("ref")
    p.add_argument("status")
    p = sub.add_parser("tailor")
    p.add_argument("ref")
    p.add_argument("--local", action="store_true")
    p.add_argument("--cover-letter", action="store_true")
    sub.add_parser("status")
    sub.add_parser("sync")
    sub.add_parser("tui")
    p = sub.add_parser("inbox")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    if a.selftest:
        return _selftest()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    handlers = {"next": cmd_next, "show": cmd_show, "apply": cmd_apply, "mark": cmd_mark, "ask": cmd_ask,
                "tailor": cmd_tailor, "open": cmd_open, "status": cmd_status, "sync": cmd_sync, "tui": cmd_tui, "inbox": cmd_inbox}
    if not a.cmd:
        ap.print_help()
        return 2
    return handlers[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
