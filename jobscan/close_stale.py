#!/usr/bin/env python3
"""Cloud Check-active pass: find board postings that have closed, without the dashboard.

The dashboard's "Check active" button does this on demand. This runs the same
check_live.py adapters from the cloud scan, over every pending role on the board
that is not already blocked, and appends the verdicts to ../check-active-cloud.jsonl.
That file is committed to git (append-only, merge=union), so the PC gets it with
sync-data.bat. Then:

  - apply_queue.py stops offering roles whose latest verdict is expired, and
  - the dashboard closes them on its next load (reason "inactive", same as the
    button), unless you have touched the role or a later manual check found it open.

A posting is only ever called expired on positive evidence (see check_live.py);
sites it cannot read stay "unknown" and are not written at all.

To keep the file small, a URL gets a new line only when its verdict differs from
the last one recorded for it.

  python close_stale.py [--data ../job-dashboard-data.json] [--max-age-days 60] [--dry-run]
  python close_stale.py --selftest
"""
import argparse
import datetime as dt
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from filters import normalize_url  # noqa: E402

LOG = os.path.join(ROOT, "check-active-cloud.jsonl")
DATA = os.path.join(ROOT, "job-dashboard-data.json")
NOT_A_FIT = os.path.join(ROOT, "not-a-fit.json")
KEEP = ("verdict", "ats", "method", "code", "note", "listedCount")


def last_verdicts(path=LOG):
    out = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and e.get("url") and e.get("verdict"):
                    out[normalize_url(e["url"])] = e["verdict"]
    except OSError:
        pass
    return out


def candidates(entries, blocked, today, max_age_days):
    """Pending, unblocked roles posted within max_age_days (undated ones included)."""
    out = []
    for e in entries:
        u = e.get("url")
        if not u or (e.get("status") or "pending") != "pending" or normalize_url(u) in blocked:
            continue
        d = (e.get("postedDate") or e.get("discoveredDate") or "")[:10]
        if re.match(r"^\d{4}-\d{2}-\d{2}$", d) and (today - dt.date.fromisoformat(d)).days > max_age_days:
            continue
        out.append(e)
    return out


def run(data=DATA, log=LOG, not_a_fit=NOT_A_FIT, max_age_days=60, dry_run=False, today=None, check=None, now=None):
    if check is None:
        import check_live
        check = lambda urls: check_live.check_many(urls, workers=8)  # noqa: E731
    today = today or dt.date.today()
    import push
    entries = push.load_data(data)
    blocked = push.load_not_a_fit(not_a_fit)
    todo = candidates(entries, blocked, today, max_age_days)
    results = check([e["url"] for e in todo]) if todo else []
    prev = last_verdicts(log)
    stamp = now or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tally, new_lines = {}, []
    for e, r in zip(todo, results):
        v = r.get("verdict")
        tally[v] = tally.get(v, 0) + 1
        if v not in ("active", "expired") or prev.get(normalize_url(e["url"])) == v:
            continue
        line = {"url": e["url"], "checkedAt": stamp, "title": e.get("title", ""), "company": e.get("company", ""),
                "src": "cloud"}
        line.update({k: r.get(k) for k in KEEP if r.get(k) is not None})
        new_lines.append(line)
    if new_lines and not dry_run:
        with open(log, "a", encoding="utf-8", newline="\n") as f:
            for line in new_lines:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return {"checked": len(todo), "tally": tally, "written": len(new_lines),
            "newly_expired": [x["url"] for x in new_lines if x["verdict"] == "expired"]}


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    import tempfile
    td = tempfile.mkdtemp()
    data, log, naf = (os.path.join(td, n) for n in ("data.json", "log.jsonl", "naf.json"))
    rows = [{"url": "https://a.co/open", "title": "SWE", "company": "A", "postedDate": "2026-10-01"},
            {"url": "https://a.co/gone", "title": "SWE", "company": "A", "postedDate": "2026-10-01"},
            {"url": "https://a.co/unknown", "title": "SWE", "company": "A"},
            {"url": "https://a.co/old", "title": "SWE", "company": "A", "postedDate": "2026-05-01"},
            {"url": "https://a.co/applied", "title": "SWE", "company": "A", "status": "applied"},
            {"url": "https://a.co/blocked", "title": "SWE", "company": "A"}]
    with open(data, "w", encoding="utf-8") as f:
        json.dump(rows, f)
    with open(naf, "w", encoding="utf-8") as f:
        json.dump(["https://a.co/blocked/apply"], f)
    asked = []

    def fake(urls):
        asked.extend(urls)
        return [{"verdict": "expired" if "gone" in u else "active" if "open" in u else "unknown", "ats": "x", "url": u}
                for u in urls]
    t = dt.date(2026, 10, 15)
    r = run(data, log, naf, today=t, check=fake, now="2026-10-15T23:00:00Z")
    check("only pending, unblocked, recent roles checked", sorted(asked),
          ["https://a.co/gone", "https://a.co/open", "https://a.co/unknown"])
    check("unknown never written", (r["written"], r["newly_expired"]), (2, ["https://a.co/gone"]))
    with open(log, encoding="utf-8") as f:
        lines = [json.loads(x) for x in f]
    check("line carries evidence", (lines[0]["verdict"], lines[0]["src"], lines[0]["checkedAt"]),
          ("active", "cloud", "2026-10-15T23:00:00Z"))
    r2 = run(data, log, naf, today=t, check=fake)
    check("unchanged verdicts not rewritten", r2["written"], 0)
    r3 = run(data, log, naf, today=t, check=lambda urls: [{"verdict": "expired"} for _ in urls], dry_run=True)
    check("dry run writes nothing", (r3["written"], len(open(log, encoding="utf-8").readlines())), (2, 2))
    check("last verdict read back", last_verdicts(log)[normalize_url("https://a.co/gone")], "expired")

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default=DATA)
    ap.add_argument("--log", default=LOG)
    ap.add_argument("--not-a-fit", default=NOT_A_FIT)
    ap.add_argument("--max-age-days", type=int, default=60)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    import candidate
    r = run(a.data, a.log, a.not_a_fit, a.max_age_days, a.dry_run, candidate.local_today())
    print(json.dumps({k: r[k] for k in ("checked", "tally", "written")}))
    for u in r["newly_expired"]:
        print("closed: %s" % u)
    return 0


if __name__ == "__main__":
    sys.exit(main())
