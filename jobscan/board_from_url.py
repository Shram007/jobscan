#!/usr/bin/env python3
"""board_from_url.py -- turn a list of careers links into scan boards.

The job seeker searches for companies they care about and pastes one careers
link per line (a company name before the link is fine). This script says, for
each link, which applicant tracking system (ATS) runs it and what to do:

  greenhouse / ashby / lever / smartrecruiters / workday
      scanned by this repo. With --apply the board is added to scan-config.json
      as an active board (a .bak is written first).
  taleo, icims, oracle, successfactors, ...
      not scanned yet. docs/ADD-A-BOARD.md says how to build a fetcher for it
      (most have a JSON feed behind the page), or fall back to the weekly
      browser check.
  unknown
      usually a company's own careers page that hides the ATS. Open one job
      on it and paste that job's link instead: the ATS shows in its address.

  python3 board_from_url.py --in my-companies.txt
  python3 board_from_url.py --in my-companies.txt --config ../scan-config.json --apply
  python3 board_from_url.py --selftest
"""
import argparse, json, os, re, shutil, sys, urllib.parse
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import discover_boards   # noqa: E402  greenhouse / ashby / lever URL patterns
import workday_twopass   # noqa: E402  workday URL parsing

SUPPORTED = ("greenhouse", "ashby", "lever", "smartrecruiters", "workday")

# Hosted ATS this repo does not scan yet: (name, host test).
KNOWN_OTHER = [
    ("taleo", lambda h, p: h.endswith("taleo.net")),
    ("icims", lambda h, p: h.endswith("icims.com")),
    ("oracle", lambda h, p: h.endswith("oraclecloud.com") or "/hcmUI/CandidateExperience" in p),
    ("successfactors", lambda h, p: "successfactors" in h or h.endswith("jobs.sap.com")),
    ("jobvite", lambda h, p: h.endswith("jobvite.com")),
    ("workable", lambda h, p: h.endswith("workable.com")),
    ("bamboohr", lambda h, p: h.endswith("bamboohr.com")),
    ("eightfold", lambda h, p: h.endswith("eightfold.ai")),
    ("adp", lambda h, p: h.endswith("adp.com")),
    ("ukg", lambda h, p: h.endswith("ultipro.com") or h.endswith("ukg.net")),
    ("dayforce", lambda h, p: h.endswith("dayforcehcm.com")),
    ("paylocity", lambda h, p: h.endswith("paylocity.com")),
    ("rippling", lambda h, p: h.endswith("rippling.com")),
    ("recruitee", lambda h, p: h.endswith("recruitee.com")),
    ("jazzhr", lambda h, p: h.endswith("applytojob.com")),
    ("brassring", lambda h, p: h.endswith("brassring.com")),
    ("phenom", lambda h, p: h.endswith("phenompeople.com")),
    ("aggregator", lambda h, p: any(h.endswith(x) for x in (
        "linkedin.com", "indeed.com", "glassdoor.com", "ziprecruiter.com", "simplyhired.com"))),
]

_URL = re.compile(r"https?://[^\s,<>\"']+")


def classify(line):
    """One input line -> dict(ats, slug, name, url, supported, note)."""
    line = (line or "").strip()
    m = _URL.search(line)
    if not m:
        return None
    url = m.group(0).rstrip(").;")
    name = re.sub(r"\s+", " ", line[:m.start()] + " " + line[m.end():]).strip(" ,-:|")
    out = {"url": url, "name": name, "ats": "unknown", "slug": "", "supported": False, "note": ""}
    wd = workday_twopass.parse_board_url(url)
    if wd:
        out.update(ats="workday", slug=wd["slug"], board_url=wd["board_url"], supported=True)
        return out
    try:
        u = urllib.parse.urlparse(url)
    except ValueError:
        return out
    host, path = (u.hostname or "").lower(), u.path
    parts = [x for x in path.split("/") if x]
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com") and parts:
        out.update(ats="smartrecruiters", slug=parts[0], supported=True)
        return out
    if host == "api.smartrecruiters.com" and len(parts) >= 3 and parts[1] == "companies":
        out.update(ats="smartrecruiters", slug=parts[2], supported=True)
        return out
    gal = discover_boards.extract(url)
    if gal and gal[0] in ("greenhouse", "ashby", "lever"):
        out.update(ats=gal[0], slug=gal[1], supported=True)
        return out
    for ats, test in KNOWN_OTHER:
        if test(host, path):
            out["ats"] = ats
            out["note"] = ("job site, not an employer board: search it by hand or skip"
                           if ats == "aggregator" else "not scanned yet: see docs/ADD-A-BOARD.md")
            return out
    out["note"] = "open one job on this page and paste that job's link instead"
    return out


def _name(c):
    return c["name"] or discover_boards._slug_to_name(c["slug"].split("/")[0])


def _tracked(cfg, ats, slug):
    return any(str(b.get("slug", "")).lower() == slug.lower()
               for b in (cfg.get("boards", {}).get(ats) or []) if isinstance(b, dict))


def board_entry(c, today):
    b = {"slug": c["slug"], "name": _name(c), "status": "active",
         "fetch_mode": "twopass" if c["ats"] == "workday" else "content",
         "consecutive_stale_runs": 0, "consecutive_fetch_failures": 0,
         "last_newest_posting": None, "notes": "added from the seeker's list %s" % today}
    if c["ats"] == "workday":
        b = dict([("slug", b["slug"]), ("name", b["name"]), ("url", c["board_url"])]
                 + [(k, v) for k, v in b.items() if k not in ("slug", "name")])
    return b


def apply(cfg, classified, today):
    """Add every supported, untracked board. Returns the change lines."""
    changes = []
    for c in classified:
        if not c or not c["supported"]:
            continue
        if _tracked(cfg, c["ats"], c["slug"]):
            continue
        cfg.setdefault("boards", {}).setdefault(c["ats"], []).append(board_entry(c, today))
        changes.append("%s:%s added (%s)" % (c["ats"], c["slug"], _name(c)))
    if changes:
        cfg["updated"] = today
    return changes


def report(classified):
    lines = []
    for c in classified:
        if not c:
            continue
        tag = "SCANNED" if c["supported"] else "NOT YET"
        what = "%s:%s" % (c["ats"], c["slug"]) if c["slug"] else c["ats"]
        lines.append("%-7s  %-34s  %s%s" % (tag, what, c["name"] or c["url"],
                                          ("  (" + c["note"] + ")") if c["note"] else ""))
    return lines


def main():
    p = argparse.ArgumentParser(description="Classify careers links into scan boards")
    p.add_argument("--in", dest="infile", help="one careers link per line")
    p.add_argument("--config", default=os.path.join(HERE, "..", "scan-config.json"))
    p.add_argument("--apply", action="store_true", help="add supported boards to the config")
    p.add_argument("--today", default=date.today().isoformat())
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args()
    if a.selftest:
        return _selftest()
    if not a.infile:
        p.error("--in is required")
    with open(a.infile, encoding="utf-8") as fh:
        classified = [classify(ln) for ln in fh if ln.strip() and not ln.strip().startswith("#")]
    for ln in report(classified):
        print(ln)
    if a.apply:
        with open(a.config, encoding="utf-8") as fh:
            cfg = json.load(fh)
        changes = apply(cfg, classified, a.today)
        if changes:
            shutil.copyfile(a.config, a.config + ".bak")
            with open(a.config, "w", encoding="utf-8") as fh:
                json.dump(cfg, fh, indent=2, ensure_ascii=False)
                fh.write("\n")
        print("\n".join(changes) if changes else "nothing new to add")
    return 0


def _selftest():
    n = 0

    def check(name, got, want):
        nonlocal n
        n += 1
        if got != want:
            print("FAIL %s: got %r want %r" % (name, got, want))
            sys.exit(1)

    c = classify("Acme Health, https://acme.wd5.myworkdayjobs.com/en-US/Acme_Careers/job/X/Data-Analyst_R1")
    check("workday ats", (c["ats"], c["slug"], c["supported"]), ("workday", "acme/Acme_Careers", True))
    check("workday name", c["name"], "Acme Health")
    check("workday board url", c["board_url"], "https://acme.wd5.myworkdayjobs.com/Acme_Careers")
    check("greenhouse", classify("https://job-boards.greenhouse.io/datadog/jobs/123")["slug"], "datadog")
    check("ashby case", classify("https://jobs.ashbyhq.com/Ramp/abc")["slug"], "Ramp")
    check("lever", classify("https://jobs.lever.co/plaid/11111111-2222")["ats"], "lever")
    check("smartrecruiters", classify("https://jobs.smartrecruiters.com/Visa/7440000")["slug"], "Visa")
    check("taleo", classify("https://bigbank.taleo.net/careersection/2/jobdetail.ftl?job=1")["ats"], "taleo")
    check("icims not supported", classify("https://careers-acme.icims.com/jobs/123/job")["supported"], False)
    check("oracle", classify("https://abcd.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/1")["ats"], "oracle")
    check("aggregator", classify("https://www.linkedin.com/jobs/view/1")["ats"], "aggregator")
    check("unknown", classify("https://careers.example.com/jobs")["ats"], "unknown")
    check("no url", classify("just a name"), None)
    check("name trimmed", classify("  Big Bank -  https://jobs.lever.co/bigbank/1\n")["name"], "Big Bank")
    cfg = {"boards": {"greenhouse": [{"slug": "datadog"}]}}
    rows = [classify(x) for x in ("https://job-boards.greenhouse.io/datadog/jobs/1",
                                  "Acme, https://acme.wd5.myworkdayjobs.com/Acme_Careers",
                                  "https://bigbank.taleo.net/careersection/2/x")]
    ch = apply(cfg, rows, "2026-12-01")
    check("apply only new supported", ch, ["workday:acme/Acme_Careers added (Acme)"])
    wd = cfg["boards"]["workday"][0]
    check("workday entry url", wd["url"], "https://acme.wd5.myworkdayjobs.com/Acme_Careers")
    check("workday entry mode", (wd["status"], wd["fetch_mode"]), ("active", "twopass"))
    check("apply idempotent", apply(cfg, rows, "2026-12-01"), [])
    check("report tags", [ln.split()[0] for ln in report(rows)], ["SCANNED", "SCANNED", "NOT"])
    print("SELFTEST PASSED (all %d checks)" % n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
