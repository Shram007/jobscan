#!/usr/bin/env python3
"""sr_twopass.py -- two-pass SmartRecruiters fetch.

The SmartRecruiters LIST endpoint
  /v1/companies/<slug>/postings?...   (used in pass 1)
carries id, name, location, releasedDate and experienceLevel for every posting
but NOT the job ad body. With no body text, work_auth_reject, the ncg gate and
the text-based seniority (YOE) check are all no-ops -- which is why SanDisk used
to reach filters.py with 100% empty text and fire the text-starvation warning.

The per-posting DETAIL endpoint
  /v1/companies/<slug>/postings/<id>   (fetched in pass 2)
carries jobAd.sections.{companyDescription, jobDescription, qualifications,
additionalInformation}.text -- the full ad. Each detail response is small
(~4-8K), so the character cap that kills a single-shot content fetch is a
non-issue here.

Flow (mirrors gh_twopass.py):

  PASS 1  fetch the list once, then:
    python3 sr_twopass.py --list --in list.json --slug Sandisk --after 2026-08-24 --out ids.json
          -> prints only the /postings/<id> detail URLs whose releasedDate is
             inside the window.

  PASS 2  the scan fetches each detail URL (a few small responses), saves them,
          then:
    python3 sr_twopass.py --wrap --in "jobdir/*.json" --out board.json
          -> bundles those single-posting detail objects into
             {"content":[...], "totalFound":N}, which
             parse_board.py --ats smartrecruiters parses exactly like a list
             payload -- except now every item carries jobAd.sections, so text
             stages run on full content.

  python3 sr_twopass.py --selftest
"""
import argparse, glob, json, os, sys

API = "https://api.smartrecruiters.com/v1/companies/{slug}/postings/{id}"


def _loads(raw):
    raw = raw.strip()
    if not raw:
        return {}
    return json.loads(raw)


def list_in_window(raw, slug, after):
    """Return [{id, released, url}] for postings releasedDate >= after (YYYY-MM-DD)."""
    data = _loads(raw)
    if isinstance(data, list):
        items = data
    else:
        items = data.get("content") or []
    out = []
    for j in items:
        if not isinstance(j, dict):
            continue
        released = (j.get("releasedDate") or "")[:10]
        jid = j.get("id")
        if jid and released and released >= after:
            out.append({
                "id": jid,
                "released": released,
                "url": API.format(slug=slug, id=jid),
            })
    return out


def wrap_jobs(paths):
    """Bundle per-posting detail objects into {"content":[...], "totalFound":N}."""
    content = []
    for p in paths:
        try:
            obj = _loads(open(p, encoding="utf-8").read())
        except (json.JSONDecodeError, OSError):
            continue
        if isinstance(obj, dict) and isinstance(obj.get("content"), list):
            content.extend(obj["content"])
        elif isinstance(obj, dict) and obj.get("id"):
            content.append(obj)
    return {"content": content, "totalFound": len(content)}


def main():
    p = argparse.ArgumentParser(description="Two-pass SmartRecruiters fetch helper")
    p.add_argument("--list", action="store_true", dest="list_mode")
    p.add_argument("--wrap", action="store_true")
    p.add_argument("--in", dest="infile")
    p.add_argument("--slug")
    p.add_argument("--after")
    p.add_argument("--out")
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args()

    if args.selftest:
        return _selftest()

    if args.list_mode:
        if not (args.infile and args.slug and args.after):
            print("--list needs --in, --slug, --after", file=sys.stderr)
            return 2
        raw = open(args.infile, encoding="utf-8").read()
        rows = list_in_window(raw, args.slug, args.after)
        payload = json.dumps(rows, indent=2)
        if args.out:
            open(args.out, "w", encoding="utf-8").write(payload + "\n")
        print(f"{len(rows)} in-window posting(s) for {args.slug} since {args.after}")
        for r in rows:
            print("  ", r["url"])
        return 0

    if args.wrap:
        if not args.infile:
            print("--wrap needs --in (glob)", file=sys.stderr)
            return 2
        paths = sorted(glob.glob(args.infile))
        bundle = wrap_jobs(paths)
        payload = json.dumps(bundle)
        if args.out:
            open(args.out, "w", encoding="utf-8").write(payload)
        print(f"wrapped {bundle['totalFound']} posting(s) from {len(paths)} file(s)")
        return 0

    print("nothing to do: pass --list, --wrap or --selftest", file=sys.stderr)
    return 2


def _selftest():
    n = 0

    def check(name, got, want):
        nonlocal n
        n += 1
        if got != want:
            print(f"FAIL {name}: got {got!r} want {want!r}")
            sys.exit(1)

    # --- list windowing ---
    lst = json.dumps({"content": [
        {"id": "10", "releasedDate": "2026-08-26T10:00:00.000Z", "name": "A"},
        {"id": "11", "releasedDate": "2026-08-20T10:00:00.000Z", "name": "B"},
        {"id": "12", "releasedDate": "2026-08-24T00:00:00.000Z", "name": "C"},
        {"id": "13", "name": "no-date"},
    ], "totalFound": 4})
    rows = list_in_window(lst, "Sandisk", "2026-08-24")
    check("in-window count", len(rows), 2)
    check("in-window ids", sorted(r["id"] for r in rows), ["10", "12"])
    check("detail url built", rows[0]["url"],
          "https://api.smartrecruiters.com/v1/companies/Sandisk/postings/10")
    check("empty list ok", list_in_window("", "x", "2026-08-24"), [])
    check("bare-array list ok",
          len(list_in_window(json.dumps(
              [{"id": "9", "releasedDate": "2026-08-25T00:00:00Z"}]), "x", "2026-08-24")), 1)

    # --- wrap: detail objects + one already-wrapped + one junk ---
    import tempfile
    d = tempfile.mkdtemp()
    open(os.path.join(d, "a.json"), "w").write(json.dumps({
        "id": "10", "name": "Software Engineer",
        "location": {"fullLocation": "Milpitas, CA, United States", "country": "us"},
        "releasedDate": "2026-08-26T10:00:00.000Z",
        "jobAd": {"sections": {
            "jobDescription": {"text": "<p>We do sponsor visas. Minimum qualifications: 2 years.</p>"}}}}))
    open(os.path.join(d, "b.json"), "w").write(json.dumps({
        "content": [{"id": "12", "name": "Data Scientist",
                     "location": {"fullLocation": "Folsom, CA", "country": "us"},
                     "jobAd": {"sections": {"jobDescription": {"text": "<p>x</p>"}}}}]}))
    open(os.path.join(d, "bad.json"), "w").write("not json{")
    bundle = wrap_jobs(sorted(glob.glob(os.path.join(d, "*.json"))))
    check("wrap total", bundle["totalFound"], 2)
    check("wrap ids", sorted(j["id"] for j in bundle["content"]), ["10", "12"])

    # --- end-to-end: wrapped board flows through parse_smartrecruiters with text ---
    import parse_board
    jobs, total, mode = parse_board.parse_smartrecruiters(
        json.dumps(bundle), "SanDisk", referral=True)
    check("parse mode json", mode, "json")
    check("parse count", len(jobs), 2)
    se = [j for j in jobs if j["title"] == "Software Engineer"][0]
    check("text lifted from jobAd", "sponsor visas" in se["text"], True)
    check("text has qualifications", "Minimum qualifications" in se["text"], True)
    check("referral set", se["referral"], True)
    check("url uses jobs domain", se["url"],
          "https://jobs.smartrecruiters.com/SanDisk/10")

    print(f"SELFTEST PASSED (all {n} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
