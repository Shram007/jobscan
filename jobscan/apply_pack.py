#!/usr/bin/env python3
"""Apply pack: everything needed to submit one application, in one folder.

  packs/<date>_<company>_<title>/
    job.json            the role and why it ranked where it did
    jd.txt              the job description, fetched from the ATS API (postings vanish)
    <resume>.pdf        best existing tailored resume for the company, else your master
    tailor-request.md   only when no tailored resume exists: one paste for the tailor-resume skill

The job description is also stored in the event DB (first capture wins) so it survives
the posting being taken down, which is when you need it for interview prep.

Contact info and common-question answers live in profile.json and do not get a per-pack
copy: it is identical every time, so open profile.json directly rather than one of 60
identical answers.md files. A blank field there (candidate.missing_answers()) shows up
as a pack warning instead, so it is still surfaced right when it matters.

  python apply_pack.py <job url>
  python apply_pack.py --selftest
"""
import argparse
import datetime as dt
import html as htmllib
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import applications  # noqa: E402
import candidate  # noqa: E402
import check_live  # noqa: E402
import store  # noqa: E402

ROOT = os.path.dirname(HERE)
JD_CAP = 60000


# ── text helpers ─────────────────────────────────────────────────────────────

def html_to_text(s):
    s = htmllib.unescape(s or "")
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", s)
    s = re.sub(r"(?i)<li[^>]*>", "- ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = htmllib.unescape(s)
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r" ?\n ?", "\n", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def slug(s, n=40):
    """Filesystem-safe ASCII slug. Cannot contain a path separator or dots-only."""
    out = re.sub(r"[^A-Za-z0-9]+", "-", str(s or "")).strip("-")[:n].strip("-")
    return out or "x"


def _json(resp):
    try:
        return json.loads(resp.body)
    except (ValueError, TypeError):
        return None


# ── job description fetch ────────────────────────────────────────────────────

def _jsonld_description(body):
    for m in re.finditer(r'(?is)<script[^>]+application/ld\+json[^>]*>(.*?)</script>', body or ""):
        try:
            d = json.loads(m.group(1))
        except ValueError:
            continue
        for item in d if isinstance(d, list) else [d]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting" and item.get("description"):
                return html_to_text(item["description"])
    return ""


def fetch_jd(url, transport=None):
    """Return (text, source, warnings). Never raises."""
    get = transport or check_live.http_get
    warnings = []
    c = check_live.classify(url)
    q = urllib.parse.quote
    text, source = "", "page"
    try:
        if c and c[0] == "greenhouse":
            r = get("https://boards-api.greenhouse.io/v1/boards/%s/jobs/%s" % (q(c[1][0]), q(c[1][1])), max_bytes=2000000)
            d = _json(r) if r.code == 200 else None
            if d:
                text, source = html_to_text(d.get("content", "")), "greenhouse-api"
        elif c and c[0] == "lever":
            r = get("https://api.lever.co/v0/postings/%s/%s" % (q(c[1][0]), q(c[1][1])), max_bytes=2000000)
            d = _json(r) if r.code == 200 else None
            if d:
                parts = [d.get("descriptionPlain", "")]
                for lst in d.get("lists", []) or []:
                    parts.append(str(lst.get("text", "")) + "\n" + html_to_text(lst.get("content", "")))
                parts.append(d.get("additionalPlain", ""))
                text, source = "\n\n".join(p for p in parts if p), "lever-api"
        elif c and c[0] == "smartrecruiters":
            r = get("https://api.smartrecruiters.com/v1/companies/%s/postings/%s" % (q(c[1][0]), q(c[1][1])), max_bytes=2000000)
            d = _json(r) if r.code == 200 else None
            if d:
                secs = ((d.get("jobAd") or {}).get("sections") or {})
                text = "\n\n".join(html_to_text((secs.get(k) or {}).get("text", "")) for k in
                                   ("companyDescription", "jobDescription", "qualifications", "additionalInformation")).strip()
                source = "smartrecruiters-api"
        elif c and c[0] == "workable":
            r = get("https://apply.workable.com/api/v2/accounts/%s/jobs/%s" % (q(c[1][0]), q(c[1][1])), max_bytes=2000000)
            d = _json(r) if r.code == 200 else None
            if d:
                text = "\n\n".join(html_to_text(d.get(k, "")) for k in ("description", "requirements", "benefits")).strip()
                source = "workable-api"
        elif c and c[0] == "ashby":
            r = get(url, max_bytes=3000000)
            text = _jsonld_description(r.body) if r.code == 200 else ""
            source = "ashby-page-jsonld"
            if not text:
                r = get("https://api.ashbyhq.com/posting-api/job-board/%s" % q(c[1][0]), max_bytes=12000000)
                d = _json(r) if r.code == 200 else None
                for job in (d or {}).get("jobs", []):
                    if c[1][1] in str(job.get("id", "")) or c[1][1] in str(job.get("jobUrl", "")):
                        text, source = job.get("descriptionPlain") or html_to_text(job.get("descriptionHtml", "")), "ashby-api"
                        break
        if not text:
            r = get(url, max_bytes=1500000)
            if r.code == 200:
                text = _jsonld_description(r.body)
                source = "page-jsonld"
                if not text:
                    text = html_to_text(r.body)
                    source = "page-text"
                    warnings.append("no structured job data; page text used, may include navigation noise or be empty for JS-rendered sites")
    except Exception as e:  # noqa: BLE001 -- a pack without a JD is still useful
        warnings.append("job description fetch failed: %s" % e)
    text = text[:JD_CAP]
    if len(text) < 200:
        warnings.append("job description empty or very short; open the posting and paste it into jd.txt")
    return text, source, warnings


# ── resume selection ─────────────────────────────────────────────────────────

def _bigtech_companies(root):
    try:
        with open(os.path.join(root, "scan-config.json"), encoding="utf-8") as f:
            return [c.lower() for c in json.load(f).get("referral_companies", [])]
    except (OSError, ValueError):
        return []


def pick_resume(company, resumes, prof, root=ROOT):
    """(path relative to root, kind) where kind is 'tailored' or 'master-<variant>'."""
    mine = sorted((r for r in resumes if r["kind"] == "resume" and applications.same_company(r["company"], company)),
                  key=lambda r: r["mtime"], reverse=True)
    if mine:
        return "tailored/" + mine[0]["path"], "tailored"
    big = any(applications.norm(company) == applications.norm(c) or applications.same_company(company, c)
              for c in _bigtech_companies(root))
    variant = "bigtech" if big else "startup"
    return (prof.get("resumes") or {}).get(variant, ""), "master-" + variant


# ── tailor request ───────────────────────────────────────────────────────────

def tailor_request_md(job, variant, jd_path, facts_file="profile/facts.md"):
    return """# Tailor a resume for this role

Paste this to Claude with the `tailor-resume` skill loaded.

- Company: %s
- Role: %s
- Base resume: %s (from profile/)
- Job description: %s
- Output: `tailored/%s_%s_<ROLE-CODE>.pdf`, following the existing naming in `tailored/`

Rules: use only facts from `%s`. Never invent a number, a course or a date.
Do not put visa or work-authorization status on the resume.
""" % (job.get("company", ""), job.get("title", ""), variant, jd_path, candidate.file_prefix(), slug(job.get("company", ""), 30), facts_file)


# ── build ────────────────────────────────────────────────────────────────────

def build_pack(url, meta=None, root=ROOT, transport=None, conn=None, prof=None, resumes=None, today=None):
    """Create the pack folder. Returns {dir, resume, resume_kind, jd_chars, files, warnings}."""
    prof = prof if prof is not None else candidate.load()
    meta = dict(meta or applications.load_jobs(root).get(url) or {"url": url})
    meta.setdefault("url", url)
    resumes = resumes if resumes is not None else applications.scan_resumes(os.path.join(root, "tailored"))
    day = today or candidate.local_today(prof).isoformat()
    d = os.path.join(root, "packs", "%s_%s_%s" % (day, slug(meta.get("company"), 24), slug(meta.get("title"), 36)))
    os.makedirs(d, exist_ok=True)
    warnings, files = [], []

    jd, source, w = fetch_jd(url, transport)
    if not jd.strip():
        # The match scorer may already hold this description (jd-cache/), e.g. when the
        # live page is JS-only or the posting is offline demo data.
        try:
            import score_matches
            rec = score_matches.read_cached_jd(url, os.path.join(root, "jd-cache")) or {}
        except Exception:  # noqa: BLE001
            rec = {}
        if (rec.get("text") or "").strip():
            jd, source, w = rec["text"], "jd-cache (%s)" % rec.get("source", "?"), []
    warnings += w
    with open(os.path.join(d, "jd.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write("%s\n%s\nSource: %s (%s)\n\n%s\n" % (meta.get("title", ""), url, source, day, jd))
    files.append("jd.txt")

    own = conn is None
    conn = conn or store.connect(os.path.join(root, "applications.db"))
    try:
        if jd:
            store.save_snapshot(conn, url, "jd", jd)
        rel, kind = pick_resume(meta.get("company", ""), resumes, prof, root)
        src = os.path.join(root, rel) if rel else ""
        if src and os.path.isfile(src):
            shutil.copyfile(src, os.path.join(d, os.path.basename(src)))
            files.append(os.path.basename(src))
        else:
            warnings.append("resume not found: %s" % (rel or "no master resume configured in profile.json"))
        if kind != "tailored":
            with open(os.path.join(d, "tailor-request.md"), "w", encoding="utf-8", newline="\n") as f:
                f.write(tailor_request_md(meta, kind.replace("master-", ""), "jd.txt", prof.get("facts_file") or "profile/facts.md"))
            files.append("tailor-request.md")
            warnings.append("no tailored resume for this company; %s, tailor-request.md ready" % ("master resume copied" if src and os.path.isfile(src) else "master resume NOT copied"))
        missing = candidate.missing_answers(prof)
        if missing:
            warnings.append("profile.json blank: %s (fill in before applying)" % ", ".join(missing))
        with open(os.path.join(d, "job.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(meta, f, indent=2, ensure_ascii=False)
        files.append("job.json")
        store.record(conn, url, "pack", {"dir": os.path.relpath(d, root).replace(os.sep, "/"), "resume": rel})
    finally:
        if own:
            conn.close()
    return {"dir": d, "resume": rel, "resume_kind": kind, "jd_chars": len(jd), "files": files, "warnings": warnings}


def prune_packs(root=ROOT, keep_days=14, today=None, apply=False):
    """Remove pack folders whose date prefix is older than keep_days. Only directories
    named YYYY-MM-DD_* are eligible, so anything else in packs/ is left alone.
    Returns the list of names removed (or that would be, without apply)."""
    base = os.path.join(root, "packs")
    if not os.path.isdir(base):
        return []
    cutoff = (today or candidate.local_today()) - dt.timedelta(days=keep_days)
    gone = []
    for name in sorted(os.listdir(base)):
        m = re.match(r"^(\d{4}-\d{2}-\d{2})_", name)
        path = os.path.join(base, name)
        if not m or not os.path.isdir(path):
            continue
        try:
            day = dt.date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if day < cutoff:
            gone.append(name)
            if apply:
                shutil.rmtree(path, ignore_errors=True)
    return gone


def _selftest():
    fails, ran = [], [0]
    _P = candidate.file_prefix()

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    R = check_live.Resp
    check("html_to_text tags+entities", html_to_text("<p>Build &amp; ship</p><ul><li>Python</li><li>SQL</li></ul>"), "Build & ship\n- Python\n- SQL")
    check("html_to_text drops script", html_to_text("a<script>evil()</script>b"), "a b")
    check("slug strips separators", slug("../../etc/passwd"), "etc-passwd")
    check("slug empty fallback", slug("///"), "x")
    check("slug capped", len(slug("a" * 200, 24)), 24)

    long = "Responsibilities. " * 30
    gh = json.dumps({"content": "&lt;p&gt;" + long + "&lt;/p&gt;"})
    lv = json.dumps({"descriptionPlain": long, "lists": [{"text": "Reqs", "content": "<li>Python</li>"}], "additionalPlain": "Perks"})
    ld = '<html><script type="application/ld+json">' + json.dumps({"@type": "JobPosting", "description": "<p>" + long + "</p>"}) + "</script></html>"
    calls = []

    def fake(url, **kw):
        calls.append(url)
        if "boards-api.greenhouse.io" in url:
            return R(200, url, gh)
        if "api.lever.co" in url:
            return R(200, url, lv)
        if "jobs.ashbyhq.com" in url:
            return R(200, url, ld)
        if "down.example" in url:
            return R(-1, url, "", None, "URLError")
        return R(200, url, "<html><body><nav>menu</nav>" + long + "</body></html>")

    t, src, w = fetch_jd("https://job-boards.greenhouse.io/acme/jobs/123", fake)
    check("greenhouse jd", (src, "Responsibilities" in t, w), ("greenhouse-api", True, []))
    t, src, w = fetch_jd("https://jobs.lever.co/acme/0123456789abcdef0123456789abcdef", fake)
    check("lever jd incl lists", (src, "- Python" in t, "Perks" in t), ("lever-api", True, True))
    t, src, w = fetch_jd("https://jobs.ashbyhq.com/acme/0a1b2c3d-1111-2222-3333-444455556666", fake)
    check("ashby via json-ld", (src, "Responsibilities" in t), ("ashby-page-jsonld", True))
    t, src, w = fetch_jd("https://careers.example.com/job/1", fake)
    check("generic page fallback warns", (src, len(w) >= 1), ("page-text", True))
    t, src, w = fetch_jd("https://down.example/job/1", fake)
    check("network failure degrades to warning", (t, any("empty or very short" in x for x in w)), ("", True))

    def boom(url, **kw):
        raise RuntimeError("kaboom")
    t, _, w = fetch_jd("https://job-boards.greenhouse.io/acme/jobs/123", boom)
    check("exception never escapes", any("failed" in x for x in w), True)

    resumes = [{"company": "Acme", "kind": "resume", "path": _P + "_Acme_OLD.pdf", "mtime": "2026-08-01"},
               {"company": "Acme", "kind": "resume", "path": _P + "_Acme_NEW.pdf", "mtime": "2026-09-01"},
               {"company": "Acme", "kind": "cover", "path": _P + "_Acme_CoverLetter.pdf", "mtime": "2026-09-09"}]
    prof = {"name": "Test Person", "email": "t@example.com", "phone": "1", "location": "X", "links": {"github": "g", "portfolio": ""},
            "work_authorization": {"requires_sponsorship": True, "detail": ""},
            "resumes": {"startup": "profile/startup.pdf", "bigtech": "profile/bigtech.pdf"},
            "answers": {"salary_expectation": "", "notice_period": "2 weeks"}}
    check("newest tailored wins", pick_resume("Acme", resumes, prof)[0], "tailored/" + _P + "_Acme_NEW.pdf")
    check("cover letter never picked", "CoverLetter" in pick_resume("Acme", resumes, prof)[0], False)
    check("master fallback startup", pick_resume("Nobody", resumes, prof), ("profile/startup.pdf", "master-startup"))
    check("tailor request names the profile facts file", "profile/my-facts.md" in tailor_request_md({"company": "A", "title": "T"}, "startup", "jd.txt", "profile/my-facts.md"), True)
    check("tailor request has a default facts file", "profile/facts.md" in tailor_request_md({"company": "A", "title": "T"}, "startup", "jd.txt"), True)

    with tempfile.TemporaryDirectory() as td:
        os.makedirs(os.path.join(td, "profile"))
        os.makedirs(os.path.join(td, "tailored"))
        for p in ("profile/startup.pdf", "tailored/" + _P + "_Acme_NEW.pdf"):
            with open(os.path.join(td, p), "wb") as f:
                f.write(b"%PDF-fake")
        conn = store.connect(os.path.join(td, "t.db"))
        job = {"url": "https://job-boards.greenhouse.io/acme/jobs/123", "company": "Acme", "title": "Founding Engineer"}
        r = build_pack(job["url"], job, td, fake, conn, prof, resumes, "2026-09-20")
        names = sorted(os.listdir(r["dir"]))
        check("pack files", names, [_P + "_Acme_NEW.pdf", "jd.txt", "job.json"])
        check("tailored resume: no tailor request", "tailor-request.md" in names, False)
        check("blank profile answer surfaced as a warning, not a file",
              any("profile.json blank: salary_expectation" in x for x in r["warnings"]), True)
        prof_complete = dict(prof, answers={"salary_expectation": "$100k", "notice_period": "2 weeks"})
        r_complete = build_pack(job["url"], job, td, fake, conn, prof_complete, resumes, "2026-09-20")
        check("no warning once every answer is filled", any("profile.json blank" in x for x in r_complete["warnings"]), False)
        check("jd snapshot stored", "Responsibilities" in (store.get_snapshot(conn, job["url"]) or {}).get("body", ""), True)
        check("pack event recorded", store.history(conn, job["url"])[0]["type"], "pack")
        job2 = {"url": "https://careers.example.com/job/2", "company": "Nobody", "title": "Eng"}
        r2 = build_pack(job2["url"], job2, td, fake, conn, prof, resumes, "2026-09-20")
        check("no tailored: request written", "tailor-request.md" in os.listdir(r2["dir"]), True)
        check("master copied", "startup.pdf" in os.listdir(r2["dir"]), True)
        check("warns about master", any("no tailored resume" in x for x in r2["warnings"]), True)
        job3 = {"url": "https://down.example/job/3", "company": "../../evil", "title": "../x"}
        r3 = build_pack(job3["url"], job3, td, fake, conn, prof, resumes, "2026-09-20")
        check("path traversal contained", os.path.commonpath([os.path.abspath(r3["dir"]), os.path.join(td, "packs")]), os.path.join(td, "packs"))
        r4 = build_pack(job["url"], job, td, fake, conn, prof, resumes, "2026-09-20")
        check("rebuild is idempotent", sorted(os.listdir(r4["dir"])), names)
        os.makedirs(os.path.join(td, "packs", "2026-08-01_Old_Role"))
        os.makedirs(os.path.join(td, "packs", "keep-me-manual-folder"))
        today_ = dt.date(2026, 9, 20)
        check("prune dry-run lists old only", prune_packs(td, 14, today_), ["2026-08-01_Old_Role"])
        check("prune dry-run deletes nothing", os.path.isdir(os.path.join(td, "packs", "2026-08-01_Old_Role")), True)
        prune_packs(td, 14, today_, apply=True)
        check("prune removes old pack", os.path.isdir(os.path.join(td, "packs", "2026-08-01_Old_Role")), False)
        check("prune leaves non-dated folders", os.path.isdir(os.path.join(td, "packs", "keep-me-manual-folder")), True)
        check("prune leaves recent packs", any(n.startswith("2026-09-20_") for n in os.listdir(os.path.join(td, "packs"))), True)
        conn.close()

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url", nargs="?")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    if not a.url:
        ap.error("url required")
    r = build_pack(a.url)
    print("pack: %s\nresume: %s (%s)\njd: %d chars\nfiles: %s" % (r["dir"], r["resume"], r["resume_kind"], r["jd_chars"], ", ".join(r["files"])))
    for w in r["warnings"]:
        print("WARNING: " + w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
