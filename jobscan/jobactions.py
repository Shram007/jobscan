#!/usr/bin/env python3
"""Status changes made outside the page (the `jobs` CLI), kept in step with it.

The page owns the job list: it saves its whole copy of dashboard-state.json on
every change. A status set from the terminal and written straight into that file
would be overwritten by the next save from a tab holding an older copy. So each
outside change is an ACTION, appended to ../job-actions.jsonl with a rising id:

  {"id": 7, "at": "2026-10-15T21:04:11Z", "url": "...", "kind": "status", "status": "applied"}
  {"id": 8, "at": "...", "url": "...", "kind": "remove", "reason": "inactive" | "manual"}

and applied in three places, all idempotent:

  1. to the state file at once (so apply_queue.py and the digest see it now),
  2. to every page save whose ack (state key jobdash_actions_applied_v1) is older,
     so a stale tab can never undo it, and
  3. by the page itself when it polls /api/job-actions, which then advances its ack.

Stdlib only. serve.py is the only writer.
"""
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from filters import normalize_url  # noqa: E402

LOG = os.path.join(ROOT, "job-actions.jsonl")
JOBS_KEY = "jobdash_job_dashboard_v3"
REMOVED_KEY = "jobdash_removed_jobs_v1"
ACK_KEY = "jobdash_actions_applied_v1"
STATUSES = ("pending", "applied", "oa", "interview", "offer", "rejected")
REASONS = ("inactive", "manual")


def now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def read(path=LOG, after=0):
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    a = json.loads(line)
                except ValueError:
                    continue
                if isinstance(a, dict) and isinstance(a.get("id"), int) and a["id"] > after:
                    out.append(a)
    except OSError:
        pass
    return out


def validate(action):
    """Return an error string, or None when the action is well formed."""
    if not isinstance(action.get("url"), str) or not action["url"].strip():
        return "url required"
    if action.get("kind") == "status":
        return None if action.get("status") in STATUSES else "status must be one of %s" % ", ".join(STATUSES)
    if action.get("kind") == "remove":
        return None if action.get("reason") in REASONS else "reason must be inactive (closed) or manual (not a fit)"
    return "kind must be status or remove"


def append(action, path=LOG):
    """Stamp id and time, append, return the stored action."""
    last = read(path)
    a = {"id": (last[-1]["id"] + 1) if last else 1, "at": now()}
    a.update({k: action[k] for k in ("url", "kind", "status", "reason") if k in action})
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(a, ensure_ascii=False) + "\n")
    return a


def ack_of(keys):
    try:
        return int((keys or {}).get(ACK_KEY) or 0)
    except (TypeError, ValueError):
        return 0


def apply_to_keys(keys, actions):
    """Return (new_keys, n_changed). Pure: input is not mutated. Actions on a URL the
    page does not hold are skipped (a removal still lands in the blocklist via serve.py)."""
    if not actions:
        return keys, 0
    out = dict(keys or {})
    try:
        jobs = json.loads(out.get(JOBS_KEY) or "[]")
        removed = json.loads(out.get(REMOVED_KEY) or "[]")
    except ValueError:
        return keys, 0
    removed_urls = {normalize_url(r.get("url")) for r in removed if isinstance(r, dict)}
    changed = 0
    for a in actions:
        n = normalize_url(a.get("url"))
        idx = next((i for i, j in enumerate(jobs) if normalize_url(j.get("url")) == n), None)
        if a.get("kind") == "status" and idx is not None:
            j = jobs[idx]
            if j.get("status") != a["status"]:
                jobs[idx] = dict(j, status=a["status"], statusAt=a.get("at") or now())
                changed += 1
        elif a.get("kind") == "remove" and idx is not None:
            j = jobs.pop(idx)
            if n not in removed_urls:
                removed.append({"url": j.get("url"), "title": j.get("title", ""), "company": j.get("company", ""),
                                "location": j.get("location", ""), "reason": a["reason"],
                                "removedAt": a.get("at") or now(), "via": "cli"})
                removed_urls.add(n)
            changed += 1
    if changed:
        out[JOBS_KEY] = json.dumps(jobs, ensure_ascii=False)
        out[REMOVED_KEY] = json.dumps(removed, ensure_ascii=False)
    return out, changed


def reconcile_incoming(keys, path=LOG):
    """For a page save: re-apply every action newer than the page's ack."""
    return apply_to_keys(keys, read(path, ack_of(keys)))


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    import tempfile
    log = os.path.join(tempfile.mkdtemp(), "a.jsonl")
    check("validate status", validate({"url": "u", "kind": "status", "status": "applied"}), None)
    check("validate bad status", validate({"url": "u", "kind": "status", "status": "maybe"}) is not None, True)
    check("validate remove", validate({"url": "u", "kind": "remove", "reason": "inactive"}), None)
    check("validate bad kind", validate({"url": "u", "kind": "delete"}) is not None, True)
    check("validate needs url", validate({"kind": "status", "status": "applied"}), "url required")
    a1 = append({"url": "https://a.co/1/apply", "kind": "status", "status": "applied"}, log)
    a2 = append({"url": "https://a.co/2", "kind": "remove", "reason": "inactive"}, log)
    check("ids rise", (a1["id"], a2["id"]), (1, 2))
    check("read after", [a["id"] for a in read(log, 1)], [2])

    keys = {JOBS_KEY: json.dumps([{"url": "https://a.co/1", "title": "SWE", "status": "pending"},
                                  {"url": "https://a.co/2", "title": "BE", "company": "A", "status": "pending"}]),
            REMOVED_KEY: "[]", "other": "x"}
    new, n = apply_to_keys(keys, read(log))
    jobs, rem = json.loads(new[JOBS_KEY]), json.loads(new[REMOVED_KEY])
    check("status applied (apply-suffix normalised)", (n, jobs[0]["status"], bool(jobs[0].get("statusAt"))), (2, "applied", True))
    check("removal moves the role", ([j["url"] for j in jobs], rem[0]["reason"], rem[0]["via"]), (["https://a.co/1"], "inactive", "cli"))
    check("input untouched", json.loads(keys[JOBS_KEY])[0]["status"], "pending")
    check("other keys kept", new["other"], "x")
    again, n2 = apply_to_keys(new, read(log))
    check("idempotent", (n2, again[JOBS_KEY] == new[JOBS_KEY]), (0, True))
    stale = dict(keys, **{ACK_KEY: "0"})
    fixed, n3 = reconcile_incoming(stale, log)
    check("stale page save gets the actions", (n3, json.loads(fixed[JOBS_KEY])[0]["status"]), (2, "applied"))
    acked = dict(keys, **{ACK_KEY: "2"})
    check("acked page save left alone", reconcile_incoming(acked, log), (acked, 0))
    check("unknown url skipped", apply_to_keys(keys, [{"url": "https://z", "kind": "status", "status": "applied"}])[1], 0)
    check("garbage state tolerated", apply_to_keys({JOBS_KEY: "{oops"}, read(log)), ({JOBS_KEY: "{oops"}, 0))

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


if __name__ == "__main__":
    sys.exit(_selftest() if "--selftest" in sys.argv else (print(__doc__) or 0))
