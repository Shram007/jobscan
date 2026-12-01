#!/usr/bin/env python3
"""Append-only event store for application history (SQLite, stdlib only).

Why: status used to live in three places (the page's working copy, the Apps
Script sheet, the data file) and none kept history, so "when did I apply?" had
no answer. Every status change is now an immutable event with a timestamp.
Current state is derived from the log, never stored, so it cannot drift.

Tables
  events(id, ts, url, type, data)   unique (url, type, ts) makes re-import idempotent
  snapshots(url, kind, ts, body)    job description captured at apply time; postings vanish

Event types written today
  status   data={"from","to","src"}   src: page | sheet | api
  pack     data={"dir","resume"}      an apply pack was built for the role
  removed / reclassified / restored
           data={"reason","kind",...} a role left the dashboard as `closed` (posting gone) or
           `not_a_fit` (your judgement). Only not_a_fit says anything about fit.

The DB lives at ../applications.db (gitignored, personal data).

  python store.py --backfill      import the status sheet + page dates (idempotent)
  python store.py --funnel        counts by current status
  python store.py --selftest
"""
import argparse
import datetime as dt
import json
import os
import sqlite3
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import removals  # noqa: E402
from filters import normalize_url  # noqa: E402

ROOT = os.path.dirname(HERE)
DB_PATH = os.path.join(ROOT, "applications.db")
PAGE_JOBS_KEY = "jobdash_job_dashboard_v3"
REMOVED_KEY = "jobdash_removed_jobs_v1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  id   INTEGER PRIMARY KEY AUTOINCREMENT,
  ts   TEXT NOT NULL,
  url  TEXT NOT NULL,
  type TEXT NOT NULL,
  data TEXT NOT NULL DEFAULT '{}',
  UNIQUE (url, type, ts)
);
CREATE INDEX IF NOT EXISTS events_url ON events (url);
CREATE INDEX IF NOT EXISTS events_type_ts ON events (type, ts);
CREATE TABLE IF NOT EXISTS snapshots (
  url  TEXT NOT NULL,
  kind TEXT NOT NULL,
  ts   TEXT NOT NULL,
  body TEXT NOT NULL,
  PRIMARY KEY (url, kind)
);
"""


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def connect(path=None):
    """One short-lived connection per caller: the server is threaded, and SQLite
    connections must not cross threads.

    journal_mode is DELETE (SQLite's plain rollback journal), not WAL. WAL needs a
    persistent -wal file plus shared-memory mmap + byte-range locking between every
    connection, which the network-mounted drive this project lives on does not
    support correctly: the local dashboard server and the cloud daily-scan sandbox
    both open this file, and their disagreement over the WAL/shm state produced a
    ".fuse_hidden*" (FUSE silly-rename) file on every write for days -- 32 of them,
    32KB each, accumulating daily until this was fixed. DELETE briefly locks the
    whole file per write instead of allowing concurrent readers, which is a real
    cost under real concurrency but irrelevant here: writes are one event at a time,
    never truly simultaneous. Setting it here converts an existing WAL-mode file on
    the very next connection; no separate migration needed.
    """
    conn = sqlite3.connect(path or DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.executescript(SCHEMA)
    return conn


def record(conn, url, type_, data=None, ts=None):
    """Insert one event. Returns True if it was new."""
    cur = conn.execute("INSERT OR IGNORE INTO events (ts, url, type, data) VALUES (?,?,?,?)",
                       (ts or now(), normalize_url(url), type_, json.dumps(data or {}, ensure_ascii=False)))
    conn.commit()
    return cur.rowcount == 1


def _jobs_by_url(keys):
    try:
        jobs = json.loads((keys or {}).get(PAGE_JOBS_KEY, "[]"))
    except (ValueError, TypeError):
        return {}
    return {normalize_url(j["url"]): j for j in jobs if isinstance(j, dict) and j.get("url")}


def record_state_diff(conn, old_keys, new_keys, ts=None, src="page"):
    """Emit a status event for every job whose status differs between two page
    state snapshots. A job that first appears as 'pending' is not a change.
    Returns the number of events written."""
    old, new, n = _jobs_by_url(old_keys), _jobs_by_url(new_keys), 0
    ts = ts or now()
    for url, j in new.items():
        to = j.get("status") or "pending"
        prev = (old.get(url) or {}).get("status") or "pending"
        if to != prev:
            n += record(conn, url, "status", {"from": prev, "to": to, "src": src}, ts)
    return n


def _removed_by_url(keys):
    try:
        items = json.loads((keys or {}).get(REMOVED_KEY, "[]"))
    except (ValueError, TypeError):
        return {}
    return {normalize_url(r["url"]): r for r in items if isinstance(r, dict) and r.get("url")}


def record_removed_diff(conn, old_keys, new_keys, ts=None):
    """Emit removed / reclassified / restored events between two page-state snapshots.
    With no baseline (the old state has no removed list at all) nothing is written,
    so a fresh page cannot fabricate a burst of removals. Returns events written."""
    if REMOVED_KEY not in (old_keys or {}):
        return 0
    old, new, n, ts = _removed_by_url(old_keys), _removed_by_url(new_keys), 0, ts or now()
    for url, r in new.items():
        reason = r.get("reason") or "manual"
        prev = old.get(url)
        info = {"reason": reason, "kind": removals.kind(reason), "company": r.get("company", ""), "title": r.get("title", "")}
        if prev is None:
            n += record(conn, url, "removed", info, ts)
        elif (prev.get("reason") or "manual") != reason:
            n += record(conn, url, "reclassified",
                        dict(info, **{"from": prev.get("reason") or "manual", "legacy": bool(r.get("reclassified"))}), ts)
    for url in old:
        if url not in new:
            n += record(conn, url, "restored", {}, ts)
    return n


def backfill_removed(conn, removed):
    """Import removals that predate the store, where their time is known (removedAt).
    Returns (inserted, skipped_without_timestamp). Idempotent."""
    inserted = skipped = 0
    for r in removed or []:
        if not (r.get("url") and r.get("removedAt")):
            skipped += 1
            continue
        reason = r.get("reason") or "manual"
        inserted += record(conn, r["url"], "removed", {"reason": reason, "kind": removals.kind(reason),
                                                        "company": r.get("company", ""), "title": r.get("title", "")}, r["removedAt"])
    return inserted, skipped


def current_status(conn):
    """{url: (status, ts)} from the latest status event per URL."""
    rows = conn.execute(
        "SELECT e.url, e.ts, e.data FROM events e JOIN "
        "(SELECT url, MAX(ts) m FROM events WHERE type='status' GROUP BY url) l "
        "ON e.url=l.url AND e.ts=l.m WHERE e.type='status'").fetchall()
    return {r["url"]: (json.loads(r["data"]).get("to"), r["ts"]) for r in rows}


def current_events(conn):
    """{url: {"status", "ts", "bulk"}} for the latest status event per URL. `bulk` is
    True when the event came from a bulk mark, so its date is only a lower bound."""
    rows = conn.execute(
        "SELECT e.url, e.ts, e.data FROM events e JOIN "
        "(SELECT url, MAX(ts) m FROM events WHERE type='status' GROUP BY url) l "
        "ON e.url=l.url AND e.ts=l.m WHERE e.type='status'").fetchall()
    out = {}
    for r in rows:
        d = json.loads(r["data"])
        out[r["url"]] = {"status": d.get("to"), "ts": r["ts"], "bulk": bool(d.get("bulk"))}
    return out


def referral_asks(conn):
    """{company: latest referral_ask ts} -- one ask per company covers every role there."""
    out = {}
    for r in conn.execute("SELECT ts, data FROM events WHERE type='referral_ask' ORDER BY ts"):
        c = (json.loads(r["data"]).get("company") or "").strip()
        if c:
            out[c] = r["ts"]
    return out


def history(conn, url):
    rows = conn.execute("SELECT ts, type, data FROM events WHERE url=? ORDER BY ts, id", (normalize_url(url),))
    return [{"ts": r["ts"], "type": r["type"], **json.loads(r["data"])} for r in rows]


def first_ts(conn, url, status):
    r = conn.execute("SELECT MIN(ts) t FROM events WHERE url=? AND type='status' AND json_extract(data,'$.to')=?",
                     (normalize_url(url), status)).fetchone()
    return r["t"]


def save_snapshot(conn, url, kind, body, ts=None, overwrite=False):
    """Store text under (url, kind). Keeps the first capture unless overwrite."""
    verb = "INSERT OR REPLACE" if overwrite else "INSERT OR IGNORE"
    cur = conn.execute("%s INTO snapshots (url, kind, ts, body) VALUES (?,?,?,?)" % verb,
                       (normalize_url(url), kind, ts or now(), body))
    conn.commit()
    return cur.rowcount == 1


def get_snapshot(conn, url, kind="jd"):
    r = conn.execute("SELECT ts, body FROM snapshots WHERE url=? AND kind=?", (normalize_url(url), kind)).fetchone()
    return dict(r) if r else None


def backfill(conn, sheet, page_jobs, bulk_min=8):
    """Import history that predates the store. Idempotent.

    sheet: {url: {status, updatedAt}} from the Apps Script store.
    page_jobs: iterable of job dicts that may carry statusAt.
    A sheet date shared by bulk_min+ rows is a bulk mark, flagged in the event.
    """
    live = {u: v for u, v in (sheet or {}).items() if (v or {}).get("status") not in (None, "", "pending")}
    per_day = {}
    for v in live.values():
        d = (v.get("updatedAt") or "")[:10]
        per_day[d] = per_day.get(d, 0) + 1
    n = 0
    for url, v in live.items():
        day = (v.get("updatedAt") or "")[:10]
        if not v.get("updatedAt"):
            continue
        n += record(conn, url, "status",
                    {"from": "pending", "to": v["status"], "src": "sheet", "bulk": per_day.get(day, 0) >= bulk_min},
                    v["updatedAt"])
    for j in page_jobs or []:
        if j.get("url") and j.get("statusAt") and (j.get("status") or "pending") != "pending":
            n += record(conn, j["url"], "status",
                        {"from": "pending", "to": j["status"], "src": "page"}, j["statusAt"])
    return n


def funnel(conn):
    """Counts of distinct URLs by current status, plus ever-applied."""
    cur = current_status(conn)
    out = {}
    for status, _ in cur.values():
        out[status] = out.get(status, 0) + 1
    ever = conn.execute("SELECT COUNT(DISTINCT url) c FROM events WHERE type='status' "
                        "AND json_extract(data,'$.to')='applied'").fetchone()["c"]
    return {"current": out, "ever_applied": ever}


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    with tempfile.TemporaryDirectory() as td:
        conn = connect(os.path.join(td, "t.db"))
        check("insert new", record(conn, "https://a.co/1", "status", {"to": "applied"}, "2026-09-01T00:00:00.000Z"), True)
        check("duplicate ignored", record(conn, "https://a.co/1/apply", "status", {"to": "applied"}, "2026-09-01T00:00:00.000Z"), False)

        def keys(*jobs):
            return {PAGE_JOBS_KEY: json.dumps([{"url": u, "status": s} for u, s in jobs])}

        old = keys(("https://a.co/1", "pending"), ("https://a.co/2", "applied"))
        new = keys(("https://a.co/1", "applied"), ("https://a.co/2", "applied"), ("https://a.co/3", "pending"))
        check("diff writes only changes", record_state_diff(conn, old, new, "2026-09-02T00:00:00.000Z"), 1)
        check("new pending job is not a change", record_state_diff(conn, {}, keys(("https://a.co/9", "pending")), "2026-09-02T00:00:01.000Z"), 0)
        check("first-seen non-pending is a change", record_state_diff(conn, {}, keys(("https://a.co/8", "applied")), "2026-09-02T00:00:02.000Z"), 1)
        check("garbage state tolerated", record_state_diff(conn, {PAGE_JOBS_KEY: "{oops"}, {PAGE_JOBS_KEY: "[]"}), 0)

        record(conn, "https://a.co/1", "status", {"from": "applied", "to": "interview"}, "2026-09-05T00:00:00.000Z")
        cur = current_status(conn)
        check("current = latest event", cur[normalize_url("https://a.co/1")][0], "interview")
        check("first applied ts", first_ts(conn, "https://a.co/1", "applied"), "2026-09-01T00:00:00.000Z")
        check("history ordered", [h.get("to") for h in history(conn, "https://a.co/1")], ["applied", "applied", "interview"])
        check("history length", len(history(conn, "https://a.co/1")), 3)

        check("snapshot first write", save_snapshot(conn, "https://a.co/1", "jd", "v1"), True)
        check("snapshot keeps first", save_snapshot(conn, "https://a.co/1", "jd", "v2"), False)
        check("snapshot body", get_snapshot(conn, "https://a.co/1")["body"], "v1")
        save_snapshot(conn, "https://a.co/1", "jd", "v3", overwrite=True)
        check("snapshot overwrite", get_snapshot(conn, "https://a.co/1")["body"], "v3")
        check("missing snapshot", get_snapshot(conn, "https://nope.co/x"), None)

        sheet = {"https://b.co/%d" % i: {"status": "applied", "updatedAt": "2026-08-26T01:00:00.%03dZ" % i} for i in range(8)}
        sheet["https://b.co/late"] = {"status": "applied", "updatedAt": "2026-09-11T10:00:00.000Z"}
        sheet["https://b.co/p"] = {"status": "pending", "updatedAt": "2026-09-11T10:00:00.000Z"}
        check("backfill count", backfill(conn, sheet, [{"url": "https://c.co/1", "status": "applied", "statusAt": "2026-09-03T00:00:00.000Z"}]), 10)
        check("backfill idempotent", backfill(conn, sheet, []), 0)
        bulk = json.loads(conn.execute("SELECT data FROM events WHERE url=?", (normalize_url("https://b.co/0"),)).fetchone()["data"])
        late = json.loads(conn.execute("SELECT data FROM events WHERE url=?", (normalize_url("https://b.co/late"),)).fetchone()["data"])
        check("bulk flagged", bulk["bulk"], True)
        check("single date not bulk", late["bulk"], False)
        f = funnel(conn)
        check("funnel ever applied", f["ever_applied"], 12)
        check("funnel current interview", f["current"].get("interview"), 1)
        ce = current_events(conn)
        check("current_events status", ce[normalize_url("https://a.co/1")]["status"], "interview")
        check("current_events bulk flag", ce[normalize_url("https://b.co/0")]["bulk"], True)
        check("current_events non-bulk", ce[normalize_url("https://b.co/late")]["bulk"], False)

        rk = lambda *items: {REMOVED_KEY: json.dumps([{"url": u, "reason": r} for u, r in items])}  # noqa: E731
        check("removed: no baseline writes nothing", record_removed_diff(conn, {}, rk(("https://r.co/1", "manual")), "2026-09-03T00:00:00.000Z"), 0)
        base = rk(("https://r.co/1", "manual"))
        nxt = rk(("https://r.co/1", "inactive"), ("https://r.co/2", "manual"))
        check("removed: new + reclassified", record_removed_diff(conn, base, nxt, "2026-09-04T00:00:00.000Z"), 2)
        check("removed: restore recorded", record_removed_diff(conn, nxt, rk(("https://r.co/2", "manual")), "2026-09-05T00:00:00.000Z"), 1)
        kinds = [(h["type"], h.get("kind")) for h in history(conn, "https://r.co/1")]
        check("removed: history keeps kind", kinds, [("reclassified", "closed"), ("restored", None)])
        check("removed: closed vs not a fit", [h.get("kind") for h in history(conn, "https://r.co/2")], ["not_a_fit"])
        check("removed: unchanged writes nothing", record_removed_diff(conn, nxt, nxt, "2026-09-06T00:00:00.000Z"), 0)
        check("removed: garbage tolerated", record_removed_diff(conn, {REMOVED_KEY: "{oops"}, {REMOVED_KEY: "[]"}), 0)
        check("removed backfill skips undated", backfill_removed(conn, [{"url": "https://r.co/9", "reason": "inactive", "removedAt": "2026-08-01T00:00:00.000Z"},
                                                                       {"url": "https://r.co/10", "reason": "not-a-fit"}]), (1, 1))
        check("removed backfill idempotent", backfill_removed(conn, [{"url": "https://r.co/9", "reason": "inactive", "removedAt": "2026-08-01T00:00:00.000Z"}]), (0, 0))
        record(conn, "https://x.co/1", "referral_ask", {"company": "Acme"}, "2026-09-01T00:00:00.000Z")
        record(conn, "https://x.co/2", "referral_ask", {"company": "Acme"}, "2026-09-05T00:00:00.000Z")
        record(conn, "https://y.co/1", "referral_ask", {}, "2026-09-05T00:00:00.000Z")
        check("referral asks: latest per company, blanks ignored", referral_asks(conn), {"Acme": "2026-09-05T00:00:00.000Z"})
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
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--funnel", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    conn = connect()
    if a.backfill:
        import applications
        sheet = applications.fetch_sheet()
        if sheet is None:
            print("WARNING: status sheet unreachable, importing page dates only")
        n = backfill(conn, sheet or {}, applications.load_jobs(ROOT).values())
        print("backfilled %d status event(s)" % n)
        keys = (applications._read_json(os.path.join(ROOT, "dashboard-state.json")) or {}).get("keys", {})
        try:
            items = json.loads(keys.get(REMOVED_KEY, "[]"))
        except ValueError:
            items = []
        ins, skipped = backfill_removed(conn, items)
        print("backfilled %d removal event(s); %d had no timestamp" % (ins, skipped))
    if a.funnel or not a.backfill:
        print(json.dumps(funnel(conn), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
