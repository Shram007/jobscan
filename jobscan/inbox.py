#!/usr/bin/env python3
"""Inbox -> pipeline suggestions: read application emails over IMAP, suggest status changes.

Reads recent mail from the accounts in ../inbox.json (gitignored; shape in
inbox.example.json) with Gmail IMAP and an app password. Each email that looks like an
application update (received, online assessment, interview, offer, rejection) is matched
to a role on the dashboard and becomes a SUGGESTION. Nothing changes until you accept it:
an accepted suggestion goes through the server's /api/job-action like any `jobs mark`.

  status order  pending < applied < oa < interview < offer; rejected ends a role.
  A suggestion is made only when it moves a role forward (or rejects it), never back,
  and never for a role already at offer or rejected.

Stdlib only (imaplib, email). Mail is opened read-only (BODY.PEEK), so nothing is marked
read. Only a 240-character snippet of each matched email is kept, in the gitignored
inbox-suggestions.json; decisions (accepted / dismissed) live in inbox-decisions.json so
an email is never suggested twice.

  python inbox.py fetch [--days 60] [--account EMAIL]   read mail, rebuild suggestions
  python inbox.py list                                  pending suggestions, numbered
  python inbox.py accept 2 5 | all                      apply them (needs the server)
  python inbox.py dismiss 3                             never suggest that email again
  python inbox.py --selftest
"""
import argparse
import email
import email.policy
import email.utils
import html
import imaplib
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import applications  # noqa: E402

CONFIG_PATH = os.path.join(ROOT, "inbox.json")
SUGGEST_PATH = os.path.join(ROOT, "inbox-suggestions.json")
DECIDED_PATH = os.path.join(ROOT, "inbox-decisions.json")
IMAP_HOST = "imap.gmail.com"
RANK = {"pending": 0, "applied": 1, "oa": 2, "interview": 3, "offer": 4, "rejected": 5}

# Checked in this order: a rejection often also says "interview" or "thank you for applying".
CUES = [
    ("offer", ["pleased to offer", "offer letter", "extend an offer", "offer of employment", "extend you an offer"]),
    ("rejected", ["unfortunately", "not to move forward", "not be moving forward", "won't be moving forward",
                  "will not be moving forward", "move forward with other candidates", "decided to move forward with other",
                  "pursue other candidates", "will not be proceeding", "not been selected", "were not selected",
                  "position has been filled", "no longer under consideration", "decided not to proceed",
                  "other applicants whose", "not a match at this time", "regret to inform"]),
    ("oa", ["online assessment", "coding assessment", "technical assessment", "hackerrank", "codesignal", "codility",
            "take-home", "take home assignment", "complete the assessment", "assessment invitation", "karat"]),
    ("interview", ["schedule an interview", "schedule a call", "schedule time", "phone screen", "interview invitation",
                   "invite you to interview", "invite you to an interview", "your availability", "next round",
                   "moving you forward", "next step in the process", "next steps in the process",
                   "would like to speak with you", "calendly.com", "goodtime.io", "interview with"]),
    ("applied", ["thank you for applying", "thanks for applying", "application received", "received your application",
                 "application has been received", "thank you for your application", "we have received your application",
                 "application submitted", "your application was sent to", "thanks for your application"]),
]
# Job-alert digests list many companies, so a company name in them says nothing.
NOISE_SENDERS = ("glassdoor.com", "indeed.com", "ziprecruiter.com", "jobalerts-noreply@linkedin.com",
                 "jobs-listings@linkedin.com", "jobs-noreply@linkedin.com", "substack.com", "wellfound.com",
                 "handshake", "simplify.jobs", "otta.com", "builtin.com", "dice.com", "monster.com")
# Mail from these domains names the company in the display name or subject, not the domain.
ATS_DOMAINS = ("greenhouse", "lever", "ashbyhq", "workday", "myworkday", "smartrecruiters", "icims", "gem", "workable",
               "jobvite", "successfactors", "taleo", "rippling", "bamboohr", "breezy", "eightfold", "avature",
               "oraclecloud", "linkedin", "gmail", "googlemail", "outlook", "mail", "email", "notifications", "hire",
               "recruiting", "careers", "talent", "jobs")
# Gmail search (X-GM-RAW). Measured 2026-10-25 on the main account over 60 days: the first
# version (these words minus Promotions/Social) matched 172 of 530 messages and missed updates
# Gmail filed under Promotions or that never said "application"; this one matched 423+. The
# classifier, company match and NOISE_SENDERS do the filtering. Override with "query" in
# inbox.json ({days} is replaced).
SEARCH = ("newer_than:{days}d {application applying applied interview assessment unfortunately candidacy candidate "
          "offer position opportunity recruiter recruiting hiring from:greenhouse-mail.io from:greenhouse.io "
          "from:lever.co from:ashbyhq.com from:myworkday.com from:smartrecruiters.com from:icims.com "
          "from:workablemail.com from:jobvite.com from:gem.com from:rippling.com}")


# ── pure helpers (selftested) ─────────────────────────────────────────────────

def html_to_text(s):
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s or "")
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"[ \t\r\f\v\xa0]+", " ", html.unescape(s)).strip()


def classify(subject, body):
    """(status, cue) for the first cue found in subject + body, or (None, None)."""
    text = " ".join(((subject or "") + " " + (body or "")[:4000]).lower().split())
    for status, cues in CUES:
        for c in cues:
            if c in text:
                return status, c
    return None, None


def sender_parts(from_header):
    """('Display Name', 'domain.com', 'addr@domain.com') from a From header."""
    name, addr = email.utils.parseaddr(from_header or "")
    addr = addr.lower()
    return name, addr.rsplit("@", 1)[-1] if "@" in addr else "", addr


def _grams(text):
    toks = re.findall(r"[a-z0-9]+", (text or "").lower())
    out = set(toks)
    for n in (2, 3):
        out.update("".join(toks[i:i + n]) for i in range(len(toks) - n + 1))
    return out


def domain_root(domain):
    parts = [p for p in (domain or "").lower().split(".") if p]
    roots = [p for p in parts[:-1] if p.split("-")[0] not in ATS_DOMAINS and len(p) > 2 and p not in ("us", "eu")]
    return roots[-1] if roots else ""


def match_company(rec, companies):
    """(company, where) for the board company the email is about, or (None, None).
    Strong: in the sender name, sender domain or subject. Weak: in the body, only for a
    company you have already applied to and with a name of 5+ letters."""
    strong = _grams(" ".join([rec.get("fromName", ""), domain_root(rec.get("domain", "")), rec.get("subject", "")]))
    hits = [c for c in companies if applications.norm(c) and applications.norm(c) in strong]
    if hits:
        return max(hits, key=lambda c: len(applications.norm(c))), "sender/subject"
    body = _grams((rec.get("body") or "")[:1500])
    hits = [c for c, applied in companies.items() if applied and len(applications.norm(c)) >= 5 and applications.norm(c) in body]
    if hits:
        return max(hits, key=lambda c: len(applications.norm(c))), "body"
    return None, None


def pick_role(company, rec, jobs):
    """(job, note): the role at `company` this email is most likely about."""
    cands = [j for j in jobs.values() if applications.same_company(j.get("company"), company)]
    if not cands:
        return None, ""
    words = set(re.findall(r"[a-z0-9]+", ((rec.get("subject") or "") + " " + (rec.get("body") or "")[:1500]).lower()))
    stop = {"software", "engineer", "engineering", "and", "the", "of", "i", "ii", "senior", "new", "grad"}

    def score(j):
        t = set(re.findall(r"[a-z0-9]+", (j.get("title") or "").lower())) - stop
        return (j.get("status") or "pending") != "pending", len(t & words), j.get("statusAt") or ""
    cands.sort(key=score, reverse=True)
    note = "" if len(cands) == 1 or score(cands[0])[:2] != score(cands[1])[:2] else "role guessed from %d at %s" % (len(cands), company)
    return cands[0], note


def wants(current, suggested):
    """Whether a suggestion would move the role forward (or reject it)."""
    current = current or "pending"
    if suggested not in RANK or current in ("offer", "rejected") or suggested == current:
        return False
    if suggested == "rejected":
        return True
    return RANK[suggested] > RANK.get(current, 0)


def is_noise(addr):
    return any(n in (addr or "") for n in NOISE_SENDERS)


def build_suggestions(recs, jobs, decided):
    """recs: parsed emails (see parse_message). Returns (suggestions newest first, stats)."""
    companies = {}
    for j in jobs.values():
        c = j.get("company")
        if c:
            companies[c] = companies.get(c, False) or (j.get("status") or "pending") != "pending"
    best, stats = {}, {"emails": len(recs), "classified": 0, "matched": 0, "noise": 0}
    for r in sorted(recs, key=lambda r: r.get("date") or ""):
        if is_noise(r.get("addr")):
            stats["noise"] += 1
            continue
        status, cue = classify(r.get("subject"), r.get("body"))
        if not status:
            continue
        stats["classified"] += 1
        company, where = match_company(r, companies)
        if not company:
            continue
        job, note = pick_role(company, r, jobs)
        if not job:
            continue
        stats["matched"] += 1
        if r["id"] in decided or not wants(job.get("status"), status):
            continue
        # one suggestion per role: the latest email wins (recs are walked oldest first)
        best[job["url"]] = {
            "id": r["id"], "account": r.get("account", ""), "date": r.get("date", ""), "from": r.get("fromName") or r.get("addr", ""),
            "subject": r.get("subject", ""), "snippet": " ".join((r.get("body") or "").split())[:240], "mailUrl": r.get("mailUrl", ""),
            "url": job["url"], "company": job.get("company", ""), "title": job.get("title", ""),
            "current": job.get("status") or "pending", "suggested": status, "cue": cue,
            "confidence": "high" if where == "sender/subject" and not note else "check",
            "why": "; ".join(x for x in ['"%s"' % cue, "company in %s" % where, note] if x)}
    out = sorted(best.values(), key=lambda s: s["date"], reverse=True)
    return out, stats


def gmail_url(account, msgid):
    return "https://mail.google.com/mail/?authuser=%s#all/%x" % (account, int(msgid)) if msgid else ""


def parse_message(raw, account="", msgid=""):
    """bytes of one RFC 822 message -> the dict build_suggestions needs."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    body = ""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is not None:
            body = part.get_content()
            if part.get_content_type() == "text/html":
                body = html_to_text(body)
    except (KeyError, LookupError, UnicodeDecodeError, AssertionError):
        body = ""
    name, domain, addr = sender_parts(str(msg.get("From", "")))
    try:
        date = email.utils.parsedate_to_datetime(str(msg.get("Date"))).strftime("%Y-%m-%d")
    except (TypeError, ValueError, IndexError):
        date = ""
    mid = str(msg.get("Message-ID") or "").strip() or "%s-%s" % (account, msgid)
    return {"id": "%s:%s" % (account, mid), "account": account, "date": date, "fromName": name, "domain": domain,
            "addr": addr, "subject": str(msg.get("Subject") or ""), "body": body[:6000], "mailUrl": gmail_url(account, msgid)}


# ── files ─────────────────────────────────────────────────────────────────────

def _read(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def load_config(path=CONFIG_PATH):
    cfg = _read(path, None)
    if not isinstance(cfg, dict):
        return None
    cfg["accounts"] = [a for a in cfg.get("accounts", []) if isinstance(a, dict) and a.get("email")]
    return cfg


def load_suggestions(path=SUGGEST_PATH, decided_path=DECIDED_PATH):
    """Pending suggestions (decided ones filtered out), newest first."""
    decided = _read(decided_path, {})
    return [s for s in (_read(path, {}).get("suggestions") or []) if s.get("id") not in decided]


def decide(ids, verdict, path=DECIDED_PATH):
    d = _read(path, {})
    for i in ids:
        d[i] = verdict
    _write(path, d)


# ── IMAP ──────────────────────────────────────────────────────────────────────

def fetch_account(acct, days, limit, imap=imaplib.IMAP4_SSL, query=SEARCH):
    """(parsed emails, how many the search matched) for one account, newest `limit`. Read-only."""
    pw = (acct.get("app_password") or "").replace(" ", "")
    if not pw:
        raise ValueError("no app_password for %s in inbox.json" % acct["email"])
    M = imap(IMAP_HOST)
    try:
        M.login(acct["email"], pw)
        M.select('"[Gmail]/All Mail"', readonly=True)
        typ, data = M.search(None, "X-GM-RAW", '"%s"' % query.replace("{days}", str(int(days))).replace('"', ""))
        found = (data[0] or b"").split() if typ == "OK" else []
        ids = found[-limit:]
        recs = []
        for i in range(0, len(ids), 25):
            typ, rows = M.fetch(b",".join(ids[i:i + 25]), "(X-GM-MSGID BODY.PEEK[])")
            for row in rows or []:
                if not isinstance(row, tuple):
                    continue
                m = re.search(rb"X-GM-MSGID (\d+)", row[0])
                recs.append(parse_message(row[1], acct["email"], m.group(1).decode() if m else ""))
        return recs, len(found)
    finally:
        try:
            M.logout()
        except Exception:  # noqa: BLE001 -- closing a dead connection is not an error
            pass


def fetch(days=None, account=None, cfg_path=CONFIG_PATH, out_path=SUGGEST_PATH, decided_path=DECIDED_PATH, imap=imaplib.IMAP4_SSL):
    """Read every configured account and rewrite the suggestion file. Returns (suggestions, stats, errors)."""
    cfg = load_config(cfg_path)
    if not cfg or not cfg["accounts"]:
        return [], {}, ["no accounts: copy inbox.example.json to inbox.json and add an app password"]
    days = days or int(cfg.get("days") or 60)
    limit = int(cfg.get("max_messages") or 800)
    query = cfg.get("query") or SEARCH
    recs, errors, found, capped = [], [], 0, 0
    for acct in cfg["accounts"]:
        if account and acct["email"].lower() != account.lower():
            continue
        try:
            got, n = fetch_account(acct, days, limit, imap, query)
            recs += got
            found += n
            capped += max(0, n - limit)
        except (imaplib.IMAP4.error, OSError, ValueError) as ex:
            errors.append("%s: %s" % (acct["email"], ex))
    jobs = applications.load_jobs(ROOT)
    sugg, stats = build_suggestions(recs, jobs, _read(decided_path, {}))
    stats["searched"], stats["capped"] = found, capped
    _write(out_path, {"days": days, "stats": stats, "suggestions": sugg})
    return sugg, stats, errors


def accept(s):
    """Apply one suggestion through the server. Returns (ok, message); raises jobs.ServerDown."""
    import jobs as jobs_cli
    r = jobs_cli.api("POST", "/api/job-action", {"url": s["url"], "kind": "status", "status": s["suggested"]}, timeout=8)
    if not r.get("ok"):
        return False, "not changed: %s" % r.get("error")
    decide([s["id"]], "accepted")
    return True, "%s | %s -> %s" % (s["company"], s["title"], s["suggested"])


def dismiss(s):
    decide([s["id"]], "dismissed")
    return True, "dismissed: %s | %s" % (s["company"], s["subject"][:60])


# ── CLI ───────────────────────────────────────────────────────────────────────

def fmt(n, s):
    return "%2d. %-9s %s | %s  (now %s, %s)\n    %s · %s · %s" % (
        n, s["suggested"].upper(), s["company"], s["title"][:60], s["current"], s["confidence"],
        s["date"], s["from"], s["subject"][:90])


def _pick(args, sugg):
    if args == ["all"]:
        return sugg
    out = []
    for a in args:
        if a.isdigit() and 1 <= int(a) <= len(sugg):
            out.append(sugg[int(a) - 1])
        else:
            print("no suggestion #%s (run `jobs inbox list`)" % a)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="jobs inbox", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("cmd", nargs="?", default="list", choices=["fetch", "list", "accept", "dismiss"])
    ap.add_argument("which", nargs="*")
    ap.add_argument("--days", type=int)
    ap.add_argument("--account")
    a = ap.parse_args(argv)
    if a.selftest:
        return _selftest()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    if a.cmd == "fetch":
        sugg, stats, errors = fetch(a.days, a.account)
        for e in errors:
            print("error: " + e)
        if stats:
            print("%d emails read · %d look like application updates · %d matched a role · %d job-alert digests skipped" % (
                stats["emails"], stats["classified"], stats["matched"], stats["noise"]))
            if stats.get("capped"):
                print("note: the search matched %d emails; %d older ones were not read (raise max_messages in inbox.json)" % (
                    stats["searched"], stats["capped"]))
    sugg = load_suggestions()
    if a.cmd in ("fetch", "list"):
        print("%d suggestion(s)%s" % (len(sugg), "" if sugg else " (run `jobs inbox fetch` to read mail)"))
        for n, s in enumerate(sugg, 1):
            print(fmt(n, s))
        return 0
    chosen = _pick(a.which, sugg)
    for s in chosen:
        if a.cmd == "dismiss":
            print(dismiss(s)[1])
            continue
        import jobs as jobs_cli
        try:
            print(accept(s)[1])
        except jobs_cli.ServerDown:
            return jobs_cli.need_server()
    return 0


# ── selftest ──────────────────────────────────────────────────────────────────

def _selftest():
    import tempfile
    fails, n = [], [0]

    def check(name, got, want):
        n[0] += 1
        if got != want:
            fails.append("  %s: got %r want %r" % (name, got, want))

    check("reject beats interview", classify("Your application", "Thank you for your interest. Unfortunately we will not interview")[0], "rejected")
    check("applied", classify("Thank you for applying to Acme", "")[0], "applied")
    check("oa", classify("Next step", "Please complete the HackerRank challenge")[0], "oa")
    check("interview", classify("Acme interview", "Please share your availability for a phone screen")[0], "interview")
    check("offer", classify("Offer", "We are pleased to offer you the role")[0], "offer")
    check("nothing", classify("Weekly digest", "Top stories")[0], None)
    check("html stripped", html_to_text("<p>Hi&nbsp;there</p><style>x{}</style><b>Bold</b>"), "Hi there\n Bold")
    check("sender parts", sender_parts('"Stripe Recruiting" <no-reply@us.greenhouse-mail.io>'), ("Stripe Recruiting", "us.greenhouse-mail.io", "no-reply@us.greenhouse-mail.io"))
    check("ats domain has no company", domain_root("us.greenhouse-mail.io"), "")
    check("company domain", domain_root("talent.stripe.com"), "stripe")
    check("noise sender", (is_noise("noreply@glassdoor.com"), is_noise("no-reply@ashbyhq.com")), (True, False))

    jobs = {"https://g/1": {"url": "https://g/1", "company": "Stripe", "title": "Software Engineer, Payments", "status": "applied"},
            "https://g/2": {"url": "https://g/2", "company": "Stripe", "title": "Software Engineer, Infrastructure", "status": "applied"},
            "https://g/3": {"url": "https://g/3", "company": "Clay Labs", "title": "Applied AI Engineer", "status": "pending"},
            "https://g/4": {"url": "https://g/4", "company": "Harvey", "title": "Software Engineer, New Grad", "status": "interview"},
            "https://g/5": {"url": "https://g/5", "company": "Ramp", "title": "Backend Engineer", "status": "rejected"}}
    companies = {"Stripe": True, "Clay Labs": False, "Harvey": True, "Ramp": True}
    check("company from display name", match_company({"fromName": "Stripe Recruiting", "domain": "greenhouse-mail.io", "subject": "x"}, companies), ("Stripe", "sender/subject"))
    check("multi-word company in subject", match_company({"fromName": "", "domain": "ashbyhq.com", "subject": "Thanks for applying to Clay Labs"}, companies)[0], "Clay Labs")
    check("no word-part matches", match_company({"fromName": "Trampoline Co", "domain": "", "subject": ""}, companies), (None, None))
    check("body match needs an applied role", match_company({"subject": "Update", "body": "about your Harvey application"}, companies), ("Harvey", "body"))
    check("body match ignores pending-only companies", match_company({"subject": "Update", "body": "Clay Labs role"}, companies)[0], None)
    role, note = pick_role("Stripe", {"subject": "Your application: Software Engineer, Infrastructure", "body": ""}, jobs)
    check("role by title words", (role["url"], note), ("https://g/2", ""))
    role, note = pick_role("Stripe", {"subject": "Your application", "body": ""}, jobs)
    check("ambiguous role is flagged", note.startswith("role guessed"), True)
    check("forward only", (wants("applied", "interview"), wants("interview", "applied"), wants("pending", "applied")), (True, False, True))
    check("rejection always, but never after an end state", (wants("interview", "rejected"), wants("rejected", "interview"), wants("offer", "rejected")), (True, False, False))

    recs = [{"id": "a:1", "date": "2026-10-01", "fromName": "Stripe", "domain": "greenhouse-mail.io", "addr": "no-reply@greenhouse-mail.io",
             "subject": "Software Engineer, Payments", "body": "Unfortunately we will not be moving forward"},
            {"id": "a:2", "date": "2026-10-02", "fromName": "Clay Labs", "domain": "ashbyhq.com", "addr": "no-reply@ashbyhq.com",
             "subject": "Thanks for applying to Clay Labs", "body": ""},
            {"id": "a:3", "date": "2026-10-03", "fromName": "Glassdoor", "domain": "glassdoor.com", "addr": "noreply@glassdoor.com",
             "subject": "Stripe is hiring: interview tips", "body": "schedule an interview"},
            {"id": "a:4", "date": "2026-10-04", "fromName": "Harvey", "domain": "harvey.ai", "addr": "jobs@harvey.ai",
             "subject": "Harvey application", "body": "Thank you for applying"},
            {"id": "a:5", "date": "2026-10-05", "fromName": "Ramp", "domain": "ramp.com", "addr": "x@ramp.com",
             "subject": "Ramp", "body": "invite you to interview"},
            {"id": "a:6", "date": "2026-10-06", "fromName": "Unknown Co", "domain": "unknownco.com", "addr": "x@unknownco.com",
             "subject": "Interview with Unknown Co", "body": ""}]
    sugg, stats = build_suggestions(recs, jobs, {})
    check("suggestions: reject Stripe Payments, Clay Labs applied", sorted((s["company"], s["suggested"], s["url"]) for s in sugg),
          [("Clay Labs", "applied", "https://g/3"), ("Stripe", "rejected", "https://g/1")])
    check("stats", (stats["emails"], stats["noise"], stats["matched"]), (6, 1, 4))
    check("high confidence from sender", [s["confidence"] for s in sugg if s["company"] == "Stripe"], ["high"])
    check("decided emails are not suggested again", len(build_suggestions(recs, jobs, {"a:1": "dismissed"})[0]), 1)
    later = recs + [{"id": "a:7", "date": "2026-10-09", "fromName": "Clay Labs", "domain": "ashbyhq.com", "addr": "no-reply@ashbyhq.com",
                     "subject": "Clay Labs: next steps", "body": "Please complete the CodeSignal assessment"}]
    clay = [s for s in build_suggestions(later, jobs, {})[0] if s["company"] == "Clay Labs"]
    check("latest email per role wins", [s["suggested"] for s in clay], ["oa"])

    raw = (b"From: Stripe Recruiting <no-reply@us.greenhouse-mail.io>\r\nSubject: Your application\r\n"
           b"Date: Mon, 12 Oct 2026 10:00:00 +0000\r\nMessage-ID: <abc@x>\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
           b"<p>Unfortunately&nbsp;we</p>")
    p = parse_message(raw, "redacted@example.com", "1880072134662519071")
    check("parse message", (p["id"], p["date"], p["fromName"], "Unfortunately we" in p["body"]), ("redacted@example.com:<abc@x>", "2026-10-12", "Stripe Recruiting", True))
    check("gmail link", p["mailUrl"].endswith("#all/1a175ba53aab791f"), True)

    searched = []

    class FakeIMAP:
        def __init__(self, host):
            self.calls = []

        def login(self, user, pw):
            if pw != "abcdabcdabcdabcd":
                raise imaplib.IMAP4.error("bad credentials")

        def select(self, box, readonly=False):
            assert readonly, "mailbox must be opened read-only"

        def search(self, charset, *crit):
            searched.append(crit[-1])
            return "OK", [b"1 2"]

        def fetch(self, ids, what):
            assert "PEEK" in what, "fetch must not mark mail read"
            return "OK", [(b"1 (X-GM-MSGID 1880072134662519071 BODY[] {10}", raw), b")"]

        def logout(self):
            pass
    td = tempfile.mkdtemp()
    cfg = os.path.join(td, "inbox.json")
    _write(cfg, {"accounts": [{"email": "redacted@example.com", "app_password": "abcd abcd abcd abcd"}, {"email": "redacted@example.com", "app_password": "wrong"}]})
    sugg, stats, errors = fetch(cfg_path=cfg, out_path=os.path.join(td, "s.json"), decided_path=os.path.join(td, "d.json"), imap=FakeIMAP)
    check("fetch reads the good account, reports the bad one", (stats.get("emails"), len(errors), "redacted@example.com" in errors[0]), (1, 1, True))
    check("password never in errors", any("wrong" in e for e in errors), False)
    check("default search: days filled in, quoted once, no category exclusions",
          (searched[0].startswith('"newer_than:60d {'), searched[0].count('"'), "category:" in searched[0]), (True, 2, False))
    check("nothing capped under the limit", stats.get("capped"), 0)
    _write(cfg, {"days": 30, "max_messages": 1, "query": "newer_than:{days}d from:x.com",
                 "accounts": [{"email": "redacted@example.com", "app_password": "abcdabcdabcdabcd"}]})
    searched.clear()
    _s, stats, _e = fetch(cfg_path=cfg, out_path=os.path.join(td, "s4.json"), decided_path=os.path.join(td, "d4.json"), imap=FakeIMAP)
    check("query override from inbox.json", searched, ['"newer_than:30d from:x.com"'])
    check("cap reported", (stats["searched"], stats["capped"]), (2, 1))
    check("no config", fetch(cfg_path=os.path.join(td, "none.json"), out_path=os.path.join(td, "s2.json"))[2][0].startswith("no accounts"), True)
    sp, dp = os.path.join(td, "s3.json"), os.path.join(td, "d3.json")
    _write(sp, {"suggestions": [{"id": "x:1"}, {"id": "x:2"}]})
    decide(["x:1"], "dismissed", dp)
    check("decided filtered from load", [s["id"] for s in load_suggestions(sp, dp)], ["x:2"])
    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        print("\n".join(fails))
        return 1
    print("SELFTEST PASSED (all %d checks)" % n[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
