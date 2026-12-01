#!/usr/bin/env python3
"""gh_twopass.py -- two-pass Greenhouse fetch for boards whose content=true
payload blows the fetch-tool character cap (Databricks ~700K+, Scale AI).

The single-shot `?content=true` fetch truncates below the recent postings and
recovers zero records. Instead:

  PASS 1  fetch the board list WITHOUT content=true (small; carries id +
          first_published for every job). This script's --list mode parses it
          and prints only the job ids whose first_published is inside the
          window, plus the per-job content URL to fetch next.

  PASS 2  the scan fetches each in-window job at
          /v1/boards/<slug>/jobs/<id>?content=true (a few small responses),
          saves them, and this script's --wrap mode bundles those single-job
          objects into a {"jobs":[...]} array that parse_board.py --ats
          greenhouse parses exactly like a normal board payload.

Text stages therefore run on full content for the handful of in-window jobs,
and the board stops being a permanent blind spot.

Usage
  python3 gh_twopass.py --list  --in list.json --slug databricks --after 2026-08-16 --out ids.json
  # ... scan fetches each url in ids.json ...
  python3 gh_twopass.py --wrap  --in "jobdir/*.json" --out board.json
  python3 gh_twopass.py --selftest
"""
import argparse, glob, json, os, sys

API = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{id}?content=true"


def _loads(raw):
    raw = raw.strip()
    if not raw:
        return {}
    return json.loads(raw)


def list_in_window(raw, slug, after):
    """Return list of {id, first_published, url} for jobs first_published >= after."""
    data = _loads(raw)
    jobs = data.get("jobs", data if isinstance(data, list) else [])
    out = []
    for j in jobs:
        fp = (j.get("first_published") or "")[:10]
        if fp and fp >= after:
            out.append({
                "id": j.get("id"),
                "first_published": fp,
                "url": API.format(slug=slug, id=j.get("id")),
            })
    return out


def wrap_jobs(paths):
    """Bundle per-job single-object payloads into {"jobs":[...], "meta":{...}}."""
    jobs = []
    for p in paths:
        try:
            obj = _loads(open(p, encoding="utf-8").read())
        except (json.JSONDecodeError, OSError):
            continue
        if isinstance(obj, dict) and "jobs" in obj:
            jobs.extend(obj["jobs"])
        elif isinstance(obj, dict) and obj.get("id"):
            jobs.append(obj)
    return {"jobs": jobs, "meta": {"total": len(jobs)}}


def main():
    p = argparse.ArgumentParser(description="Two-pass Greenhouse fetch helper")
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
        print(f"{len(rows)} in-window job(s) for {args.slug} since {args.after}")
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
        print(f"wrapped {bundle['meta']['total']} job(s) from {len(paths)} file(s)")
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

    lst = json.dumps({"jobs": [
        {"id": 1, "first_published": "2026-08-18T00:00:00Z", "title": "A"},
        {"id": 2, "first_published": "2026-08-10T00:00:00Z", "title": "B"},
        {"id": 3, "first_published": "2026-08-16T12:00:00Z", "title": "C"},
        {"id": 4, "title": "no-date"},
    ], "meta": {"total": 4}})
    rows = list_in_window(lst, "databricks", "2026-08-16")
    check("in-window count", len(rows), 2)
    check("in-window ids", sorted(r["id"] for r in rows), [1, 3])
    check("url built", rows[0]["url"],
          "https://boards-api.greenhouse.io/v1/boards/databricks/jobs/1?content=true")
    check("empty list ok", list_in_window("", "x", "2026-08-16"), [])

    # wrap: single-object job files + one already-wrapped file
    import tempfile
    d = tempfile.mkdtemp()
    open(os.path.join(d, "a.json"), "w").write(json.dumps(
        {"id": 1, "title": "A", "content": "hello"}))
    open(os.path.join(d, "b.json"), "w").write(json.dumps(
        {"jobs": [{"id": 2, "title": "B", "content": "x"}]}))
    open(os.path.join(d, "bad.json"), "w").write("not json{")
    bundle = wrap_jobs(sorted(glob.glob(os.path.join(d, "*.json"))))
    check("wrap total", bundle["meta"]["total"], 2)
    check("wrap ids", sorted(j["id"] for j in bundle["jobs"]), [1, 2])
    check("wrap keeps content", bundle["jobs"][0]["content"], "hello")

    print(f"SELFTEST PASSED (all {n} checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
