#!/usr/bin/env python3
"""
Local job dashboard server.

Why this exists
---------------
The dashboard used to be a published claude.ai artifact. Artifact manifests are
PER SESSION, and different session types expose different push tools
(`Artifact`, `mcp__cowork__update_artifact`, `mcp__remote-devices__update_artifact`).
When a session could not see the target artifact it created a new one, so the
dashboard forked into two live URLs that were each updated by whichever session
type happened to run. Worse, all user state (status marks, notes, removed jobs,
group collapse, saved resume paths) lived in localStorage, which is scoped per
origin -- two URLs meant two genuinely divergent state stores that no amount of
re-publishing could merge.

This server removes the whole failure class:

  * ONE origin: http://127.0.0.1:8787 . There is no id, no manifest, no
    publish step, and nothing for a session to "not find".
  * State lives in dashboard-state.json on disk, not in a browser. It survives
    browser resets, is readable by the scan, and is backed up on every write.
  * The scan's job is now only to write job-dashboard-data.json. The page is
    built from template + data at REQUEST time, so a scan that finishes while
    the page is open just needs a refresh.

Routes
------
  GET  /               built dashboard HTML
  GET  /api/jobs       job-dashboard-data.json verbatim
  GET  /api/state      {"version":1,"updatedAt":...,"keys":{...}}
  POST /api/state      body {"keys":{...}} -- full replacement, atomic
  GET  /api/sync       proxy to the Apps Script status store (token injected here)
  POST /api/sync       same, for writes
  GET  /api/fetch?url= server-side text fetch, replaces the Exa/MCP board reader
  POST /api/check-live         body {urls:[...]} (max 200); runs jobscan/check_live.py and
                                returns one evidence object per URL: active, expired or unknown
  GET  /api/check-active-log   recent Check-active audit entries (JSON, newest last)
  POST /api/check-active-log   append Check-active audit entries (dashboard posts here
                                after every "Check active" run -- see check-active-log.jsonl)
  GET  /api/queue?minutes=&limit=   ranked "apply next" list (jobscan/apply_queue.py)
  POST /api/apply-pack         body {url,open?}; builds packs/<date>_<co>_<role>/ (jobscan/apply_pack.py)
  GET  /api/funnel             counts by current status from the event store (jobscan/store.py)
  POST /api/referral-ask       body {url,company}; logs a referral_ask event in applications.db
                               (local only; the Apply Next "Ask" button)
  POST /api/job-action         body {url, kind: status|remove, status?|reason?}: a change made outside
                               the page (the jobs CLI). Applied to the state file now and to every
                               stale page save after (jobscan/jobactions.py). Local only.
  GET  /api/job-actions?after=N  actions newer than N, for the page to apply and ack
  POST /api/tailor             body {url, mode: cloud|local, coverLetter}: start a tailoring run
                               (jobscan/tailor.py). Local only; 409 with the reason when refused.
  GET  /api/tailor-jobs        runs + estimated spend + tailored PDFs (pulls from GitHub, throttled)
  POST /api/open               body {path}: open a PDF under tailored/ (Windows; local only)
  GET  /api/tailored-file?path= a .pdf/.docx under tailored/ (local only); PDFs open inline, &download=1 saves
  GET  /healthz        {"ok":true,...}

Every POST to /api/state also records status changes and removals (closed vs not a fit) as events in applications.db.
The queue, pack and funnel routes accept only same-origin requests (see is_local_request).

Usage
-----
  python serve.py --selftest
  python serve.py                 (serves on 127.0.0.1:8787)
  python serve.py --port 9000 --open
"""

import argparse
import http.server
import json
import os
import shutil
import socketserver
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import candidate  # noqa: E402
import jobactions  # noqa: E402
import removals  # noqa: E402

TEMPLATE = os.path.join(BASE, "job-dashboard-template.html")
DATA = os.path.join(BASE, "job-dashboard-data.json")
STATE = os.path.join(BASE, "dashboard-state.json")
SYNC_TOKEN_FILE = os.path.join(BASE, ".sync-token")
NOT_A_FIT = os.path.join(BASE, "not-a-fit.json")

DEFAULT_PORT = 8787

LOG = os.path.join(BASE, "dashboard-server.log")
LOG_MAX = 2 * 1024 * 1024

# Audit trail for the dashboard's "Check active" button: one JSON line per job
# it checked (not just the ones it removed), so a job marked expired can be
# verified later against what the board actually reported instead of trusted
# blind. Written by _append_check_log, read back by _read_check_log.
CHECK_LOG = os.path.join(BASE, "check-active-log.jsonl")
MATCH_SCORES = os.path.join(BASE, "match-scores.json")
CHECK_LOG_MAX = 5 * 1024 * 1024

# The real console, captured at import BEFORE anything replaces it. Under
# `pythonw` on Windows there is no console: sys.stdout and sys.stderr are None,
# a bare print() raises RuntimeError("lost sys.stdout") and sys.stderr.write()
# raises AttributeError. Either one inside a request handler kills the thread
# before it writes a byte, and the browser shows ERR_EMPTY_RESPONSE with no
# explanation. Nothing in this file may touch sys.stdout/sys.stderr directly.
_CONSOLE = sys.stdout if sys.stdout is not None else None


def _write_log(line):
    """The only place that touches the log file. Must never call log() or write
    to sys.stdout, or it recurses through _LogStream."""
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > LOG_MAX:
            try:
                os.replace(LOG, LOG + ".1")
            except OSError:
                pass
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line)
    except OSError:
        pass


def _stamp(msg):
    return "%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)


def log(msg):
    line = _stamp(msg)
    _write_log(line)
    if _CONSOLE is not None:
        try:
            _CONSOLE.write(line)
            _CONSOLE.flush()
        except Exception:
            pass


class _LogStream:
    """Stands in for a missing sys.stdout/sys.stderr so library code that writes
    to them (socketserver's handle_error calls traceback.print_exc()) lands in
    the log instead of raising. Writes to the file directly: routing through
    log() would recurse, because log() echoes to sys.stdout."""

    def write(self, s):
        if s and s.strip():
            _write_log(_stamp(s.rstrip()))
        return len(s)

    def flush(self):
        pass

    def isatty(self):
        return False


def install_log_streams():
    if sys.stderr is None:
        sys.stderr = _LogStream()
    if sys.stdout is None:
        sys.stdout = _LogStream()


def _append_check_log(entries):
    """Append one JSON line per Check-active entry to check-active-log.jsonl.
    Rotates like the server log so it never grows unbounded. Each entry already
    carries the dashboard's own `checkedAt`; `loggedAt` is stamped here so a
    clock-skewed browser doesn't hide when the server actually received it."""
    try:
        if os.path.exists(CHECK_LOG) and os.path.getsize(CHECK_LOG) > CHECK_LOG_MAX:
            try:
                os.replace(CHECK_LOG, CHECK_LOG + ".1")
            except OSError:
                pass
        with open(CHECK_LOG, "a", encoding="utf-8") as f:
            for e in entries:
                if not isinstance(e, dict):
                    continue
                e = dict(e)
                e.setdefault("loggedAt", time.strftime("%Y-%m-%dT%H:%M:%S"))
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
    except OSError as exc:
        log("check-active-log write failed: %s" % exc)


def _read_check_log(limit=500):
    """Return up to the most recent `limit` entries, oldest first (as written)."""
    if not os.path.exists(CHECK_LOG):
        return []
    try:
        with open(CHECK_LOG, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return []
    out = []
    for line in lines[-limit:]:
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def read_sync_config():
    cfg = {"endpoint": "", "token": ""}
    try:
        with open(SYNC_TOKEN_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                if k in cfg:
                    cfg[k] = v.strip()
    except FileNotFoundError:
        pass
    return cfg


# ── State store ──────────────────────────────────────────────────────────────
# A flat {key: string} map with exactly localStorage semantics, so the page's
# persistence code needed only a prefix swap (localStorage. -> DS.) rather than
# a rewrite.

_state_lock = threading.Lock()


def load_state():
    try:
        with open(STATE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("keys"), dict):
            return d
    except (FileNotFoundError, ValueError):
        pass
    return {"version": 1, "updatedAt": None, "keys": {}}


def save_state(keys):
    """Atomic write plus a single rolling backup. A half-written state file
    would silently lose every status mark, so never write in place."""
    if not isinstance(keys, dict):
        raise ValueError("state keys must be an object")
    for k, v in keys.items():
        if not isinstance(k, str) or not isinstance(v, str):
            raise ValueError("state must be a flat map of string -> string")
    doc = {"version": 1, "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"), "keys": keys}
    d = os.path.dirname(STATE)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".state-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False)
        if os.path.exists(STATE):
            try:
                shutil.copyfile(STATE, STATE + ".bak")
            except OSError:
                pass
        os.replace(tmp, STATE)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return doc


# ── Not-a-fit blocklist ──────────────────────────────────────────────────────
# push.py reads not-a-fit.json as a permanent scan-side blocklist: URLs in it are
# skipped on merge and purged from the data file. Until now the dashboard could
# only hand the user a JSON array to paste into chat so Claude could write the
# file, because a published artifact has no filesystem. Served locally it does,
# so removals go straight to disk and the manual round trip is gone.

_naf_lock = threading.Lock()


def load_not_a_fit():
    try:
        with open(NOT_A_FIT, "r", encoding="utf-8") as f:
            d = json.load(f)
        return [u for u in d if isinstance(u, str)] if isinstance(d, list) else []
    except (FileNotFoundError, ValueError):
        return []


def update_not_a_fit(add=None, remove=None):
    """Merge a set of URLs in and/or out. Order-preserving and idempotent, so the
    page can post its whole removed set on every save without duplicating."""
    add = [u for u in (add or []) if isinstance(u, str) and u.strip()]
    remove = {u for u in (remove or []) if isinstance(u, str)}
    current = load_not_a_fit()
    seen = set(current)
    merged = [u for u in current if u not in remove]
    for u in add:
        if u not in seen and u not in remove:
            merged.append(u)
            seen.add(u)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(NOT_A_FIT), prefix=".naf-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(merged, f, indent=2, ensure_ascii=False)
        if os.path.exists(NOT_A_FIT):
            try:
                shutil.copyfile(NOT_A_FIT, NOT_A_FIT + ".bak")
            except OSError:
                pass
        os.replace(tmp, NOT_A_FIT)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return merged


# ── Page build ───────────────────────────────────────────────────────────────

BOOT_SHIM = """<script>
/* Injected by jobscan/serve.py. Replaces browser localStorage with a
   server-backed store so dashboard state lives in dashboard-state.json and is
   shared by every browser that opens this origin. Semantics match
   localStorage exactly (string keys, string values, synchronous reads), so the
   page code needed only a prefix swap. Writes are debounced and sent as one
   full-map replacement, which is atomic on the server side. */
window.__BOOT__ = __BOOT_JSON__;
window.DS = (function () {
  var mem = {};
  var boot = (window.__BOOT__ && window.__BOOT__.state) || {};
  for (var k in boot) { if (Object.prototype.hasOwnProperty.call(boot, k)) mem[k] = boot[k]; }
  var timer = null, inflight = null, again = false;
  // Returns a promise that resolves once mem is actually confirmed saved, chaining
  // through a second round trip if a write came in while the first was in flight.
  // A caller that needs the save to have landed before it does anything else --
  // re-querying /api/queue right after marking a role applied, say -- awaits this
  // instead of firing the next request blind against a server file that has not
  // been rewritten yet.
  function flush() {
    if (timer) { clearTimeout(timer); timer = null; }
    if (inflight) { again = true; return inflight; }
    inflight = fetch('/api/state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ keys: mem })
    }).catch(function (e) {
      console.warn('[state] save failed, kept in memory for this tab', e);
    }).finally(function () {
      var again2 = again;
      inflight = null;
      again = false;
      if (again2) return flush();
    });
    return inflight;
  }
  function schedule() {
    if (timer) clearTimeout(timer);
    timer = setTimeout(flush, 400);
  }
  window.addEventListener('beforeunload', function () {
    if (!timer) return;
    clearTimeout(timer); timer = null;
    try {
      navigator.sendBeacon('/api/state',
        new Blob([JSON.stringify({ keys: mem })], { type: 'application/json' }));
    } catch (e) { /* best effort */ }
  });
  return {
    getItem: function (k) { return Object.prototype.hasOwnProperty.call(mem, k) ? mem[k] : null; },
    setItem: function (k, v) { mem[k] = String(v); schedule(); },
    removeItem: function (k) { delete mem[k]; schedule(); },
    clear: function () { mem = {}; schedule(); },
    key: function (i) { return Object.keys(mem)[i]; },
    get length() { return Object.keys(mem).length; },
    _flushNow: flush
  };
})();
</script>
"""

# (original, replacement, mandatory)
PATCHES = [
    (
        "const SYNC_URL = 'https://script.google.com/macros/s/"
        "EXAMPLE_DEPLOYMENT_ID/exec';",
        "const SYNC_URL = '/api/sync';  /* serve.py proxies and injects the token */",
        False,
    ),
    (
        "function syncToken() {\n"
        "  try { return localStorage.getItem(SYNC_TOKEN_KEY) || ''; } catch { return ''; }\n"
        "}",
        "function syncToken() {\n"
        "  /* The credential lives in .sync-token on disk and never reaches this page. */\n"
        "  return (window.__BOOT__ && window.__BOOT__.syncReady) ? 'server' : '';\n"
        "}",
        False,
    ),
    (
        "  try {\n"
        "    const mcp = await getMcp();\n"
        "    if (!mcp) return null;\n"
        "    const r = await mcp.callTool('Exa', 'web_fetch_exa', "
        "{ urls: [url], maxCharacters: maxChars || 900000 });\n"
        "    if (!r) return null;\n"
        "    if (Array.isArray(r.content)) return r.content.map(c => (c && c.text) || '')"
        ".join('\\n') || null;\n"
        "    return null;\n"
        "  } catch (e) { return null; }",
        "  /* Served locally, so there is no artifact CSP and no need for the Exa\n"
        "     connector: the server fetches the board directly. */\n"
        "  try {\n"
        "    const r = await fetch('/api/fetch?url=' + encodeURIComponent(url));\n"
        "    if (!r.ok) return null;\n"
        "    const t = await r.text();\n"
        "    return t || null;\n"
        "  } catch (e) { return null; }",
        False,
    ),
]


def build_html():
    """Build the page from template + data at request time, then swap the
    persistence and network layers over to this server."""
    sys.path.insert(0, HERE)
    import build_dashboard  # noqa: E402  (same directory, stdlib-only)

    fd, tmp = tempfile.mkstemp(suffix=".html")
    os.close(fd)
    try:
        build_dashboard.build(TEMPLATE, DATA, tmp)
        with open(tmp, "r", encoding="utf-8") as f:
            html = f.read()
    finally:
        os.unlink(tmp)

    warnings = []
    for original, replacement, mandatory in PATCHES:
        n = html.count(original)
        if n == 1:
            html = html.replace(original, replacement, 1)
        elif mandatory:
            raise RuntimeError("mandatory patch matched %d times, expected 1" % n)
        else:
            warnings.append("optional patch matched %d times (expected 1): %s..."
                            % (n, original[:60].replace("\n", " ")))

    # Persistence swap. Every remaining use is `localStorage.<method>(`, verified
    # by grep before this was written; bare `localStorage` appears only in prose
    # comments, which this deliberately leaves alone.
    hits = html.count("localStorage.")
    if hits == 0:
        raise RuntimeError("no localStorage. call sites found -- template changed shape")
    html = html.replace("localStorage.", "DS.")

    cfg = read_sync_config()
    boot = {
        "state": reclassify_removed_in_state(load_state()["keys"])[0],
        "syncReady": bool(cfg["endpoint"] and cfg["token"]),
        "servedAt": int(time.time() * 1000),
        "profile": candidate.boot_profile(),
        "referrals": candidate.load_referrals(),
        "matchScores": load_match_scores(),
        "cloudExpired": cloud_expired(),
        "tailored": tailored_files(),
        "asks": referral_asks_safe(),
    }
    shim = BOOT_SHIM.replace("__BOOT_JSON__", json.dumps(boot, ensure_ascii=False))

    marker = "<script>"
    idx = html.index(marker, html.index("<body>"))
    html = html[:idx] + shim + html[idx:]
    return html, warnings, hits


_page_cache = {"key": None, "html": None, "warnings": []}


def load_match_scores():
    """Compact {url: [score, est, variant, matched, missing, yoe]} for the page, {} if none yet."""
    try:
        import score_matches
        return score_matches.compact(score_matches.load_scores(MATCH_SCORES))
    except Exception as e:  # noqa: BLE001 -- scores are optional decoration
        log("! match scores unreadable: %s" % e)
        return {}


def _match_scorer_loop(first_delay=15, every=300):
    """Score new jobs in the background. The daily scan adds jobs to the data file
    while this server runs; each pass is a no-op unless something lacks a score
    (or a base resume changed), so polling every few minutes costs nothing."""
    time.sleep(first_delay)
    while True:
        try:
            import score_matches
            n, fetched = score_matches.score_pending(log=log, workers=6)
            if n:
                log("match scores: %d scored, %d JD fetch(es)" % (n, fetched))
        except Exception as e:  # noqa: BLE001
            log("! match scoring failed: %s" % e)
        time.sleep(every)


def cached_html():
    """Rebuild only when the template, the data, the state or the scores changed."""
    try:
        key = (os.path.getmtime(TEMPLATE), os.path.getmtime(DATA),
               os.path.getmtime(STATE) if os.path.exists(STATE) else 0,
               os.path.getmtime(CHECK_LOG) if os.path.exists(CHECK_LOG) else 0,
               os.path.getmtime(MATCH_SCORES) if os.path.exists(MATCH_SCORES) else 0)
    except OSError:
        key = None
    if key is None or _page_cache["key"] != key:
        html, warnings, _ = build_html()
        _page_cache.update(key=key, html=html, warnings=warnings)
        for w in warnings:
            log("! %s" % w)
    return _page_cache["html"]


# ── Application history (event store) ───────────────────────────────────────

def is_local_request(host, origin, port):
    """Guard for routes that expose personal data or write files. The server is
    bound to 127.0.0.1, but a web page you visit can still send requests to it, and
    DNS rebinding can point a hostile name at it. Require a loopback Host, and if
    the browser sent an Origin, require it to be the loopback origin as well."""
    ok_hosts = ("127.0.0.1:%d" % port, "localhost:%d" % port)
    if (host or "") not in ok_hosts:
        return False
    if not origin:
        return True  # same-origin GETs and non-browser clients send no Origin
    return origin in tuple("http://" + h for h in ok_hosts)


def record_state_events(old_keys, new_keys, db_path=None):
    """Turn a page-state save into status and removal events. Must never fail a state save."""
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import store
        conn = store.connect(db_path)
        try:
            n = store.record_state_diff(conn, old_keys, new_keys) + store.record_removed_diff(conn, old_keys, new_keys)
        finally:
            conn.close()
        if n:
            log("store: %d event(s)" % n)
        return n
    except Exception as e:  # noqa: BLE001
        log("store: event capture failed: %s" % e)
        return 0


def reclassify_removed_in_state(keys, verdicts=None):
    """Return (keys, n_changed). Legacy `not-a-fit` removals that the Check-active log
    verified as expired are presented as `inactive` (closed). Applied to the copy sent to
    the page; the page persists it on its next save. Never raises: a page build must not
    depend on this."""
    raw = (keys or {}).get(store_removed_key())
    if not raw:
        return keys, 0
    try:
        items = json.loads(raw)
        if verdicts is None:
            import apply_queue
            verdicts = apply_queue.latest_verdicts(CHECK_LOG)
        new, n = removals.reclassify_legacy(items, verdicts)
    except Exception as e:  # noqa: BLE001
        log("removed reclassification skipped: %s" % e)
        return keys, 0
    if not n:
        return keys, 0
    out = dict(keys)
    out[store_removed_key()] = json.dumps(new, ensure_ascii=False)
    return out, n


def cloud_expired(base=None, check_log=None):
    """[{url, checkedAt, ats, method, note, verdict}] for postings whose latest verdict in
    check-active-cloud.jsonl (written by the cloud scan, synced through git) is
    expired. The page closes the untouched pending ones on load. Never raises."""
    try:
        import apply_queue
        latest = {}
        with open(os.path.join(base or BASE, "check-active-cloud.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if isinstance(e, dict) and e.get("url") and e.get("verdict"):
                    latest[apply_queue.normalize_url(e["url"])] = e
        # The dashboard's own log can overrule: a later manual check that found it active wins.
        local = apply_queue._verdicts_with_ts(check_log or CHECK_LOG)
        out = []
        for n, e in latest.items():
            if e["verdict"] != "expired":
                continue
            newer_active = any(u == n and v == "active" and ts > str(e.get("checkedAt") or "")
                               for (u, ts), v in local.items())
            if not newer_active:
                out.append({k: e.get(k) for k in ("url", "checkedAt", "ats", "method", "note", "verdict")})
        return out
    except OSError:
        return []
    except Exception as e:  # noqa: BLE001 -- a page build must not depend on this
        log("cloud expired list skipped: %s" % e)
        return []


ACTIONS_LOG = os.path.join(BASE, "job-actions.jsonl")


def apply_job_action(action, db_path=None):
    """Append a CLI action, apply it to the state file now, record events and the
    blocklist. The page applies the same action when it next polls (idempotent)."""
    a = jobactions.append(action, ACTIONS_LOG)
    with _state_lock:
        old = load_state()["keys"]
        new, n = jobactions.apply_to_keys(old, [a])
        if n:
            save_state(new)
    try:
        import store
        conn = store.connect(db_path)
        try:
            if n:
                store.record_state_diff(conn, old, new, src="cli")
                store.record_removed_diff(conn, old, new)
            elif a["kind"] == "status":
                store.record(conn, a["url"], "status", {"to": a["status"], "src": "cli"})
        finally:
            conn.close()
    except Exception as e:  # noqa: BLE001 -- the action itself is already safe in the log
        log("store: cli action event failed: %s" % e)
    if a["kind"] == "remove":
        with _naf_lock:
            update_not_a_fit(add=[a["url"]])
    log("job-action %d: %s %s" % (a["id"], a["kind"], a["url"]))
    return a


def referral_asks_safe():
    """{company: latest referral_ask ts} for the page's Ask buttons. Never raises."""
    try:
        import apply_queue
        return apply_queue.referral_asks(BASE)
    except Exception:  # noqa: BLE001
        return {}


def tailored_files():
    """[{company, role, kind, path}] for PDFs under tailored/, for the page to link a
    resume to its role by company without a pasted path. Never raises."""
    try:
        import applications
        return [{k: r[k] for k in ("company", "role", "kind", "path", "mtime")}
                for r in applications.scan_resumes(os.path.join(BASE, "tailored"))]
    except Exception:  # noqa: BLE001
        return []


TAILORED_TYPES = {".pdf": "application/pdf",
                  ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


def tailored_file(rel):
    """(code, bytes-or-error-dict, filename, content type) for a resume download. Only a
    .pdf/.docx inside tailored/; anything else (traversal, other types) is refused."""
    root = os.path.realpath(os.path.join(BASE, "tailored"))
    ext = os.path.splitext(rel)[1].lower() if isinstance(rel, str) else ""
    if ext not in TAILORED_TYPES:
        return 400, {"ok": False, "error": "path must be a .pdf or .docx under tailored/"}, None, None
    full = os.path.realpath(os.path.join(root, rel))
    if not full.startswith(root + os.sep) or not os.path.isfile(full):
        return 404, {"ok": False, "error": "no such file under tailored/"}, None, None
    with open(full, "rb") as f:
        return 200, f.read(), os.path.basename(full), TAILORED_TYPES[ext]


def tailored_disposition(ctype, download=""):
    """'inline' for a PDF so the browser shows it in a tab; 'attachment' for anything
    else, or when the page asked to save it (?download=1)."""
    return "inline" if ctype == "application/pdf" and download != "1" else "attachment"


def open_tailored(rel):
    """Open a PDF under tailored/ with the OS viewer. Returns (code, body)."""
    root = os.path.realpath(os.path.join(BASE, "tailored"))
    if not isinstance(rel, str) or not rel.lower().endswith(".pdf"):
        return 400, {"ok": False, "error": "path must be a .pdf under tailored/"}
    full = os.path.realpath(os.path.join(root, rel))
    if not full.startswith(root + os.sep) or not os.path.isfile(full):
        return 404, {"ok": False, "error": "no such file under tailored/"}
    if hasattr(os, "startfile"):
        try:
            os.startfile(full)
            return 200, {"ok": True, "opened": True, "path": full}
        except OSError as e:
            return 200, {"ok": True, "opened": False, "path": full, "error": str(e)}
    return 200, {"ok": True, "opened": False, "path": full}


def store_removed_key():
    return "jobdash_removed_jobs_v1"


def known_job_urls():
    """Normalized URLs of every job the dashboard knows, so the pack builder can only
    be pointed at roles that are already on it (no arbitrary-URL fetches)."""
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import applications
    from filters import normalize_url
    return {normalize_url(u) for u in applications.load_jobs(BASE)}


# ── HTTP ─────────────────────────────────────────────────────────────────────

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "JobDashboard/1.0"

    def log_message(self, fmt, *args):
        if os.environ.get("JOBDASH_QUIET"):
            return
        try:
            log(fmt % args)
        except Exception:
            pass

    # -- helpers --
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self, limit=64 * 1024 * 1024):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("body too large")
        return self.rfile.read(n).decode("utf-8") if n else ""

    def _local_only(self):
        return is_local_request(self.headers.get("Host"), self.headers.get("Origin"),
                                self.server.server_address[1])

    # -- routes --
    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        path, qs = u.path, urllib.parse.parse_qs(u.query)
        try:
            if path in ("/", "/index.html"):
                return self._send(200, cached_html(), "text/html; charset=utf-8")
            if path == "/healthz":
                cfg = read_sync_config()
                return self._json(200, {
                    "ok": True,
                    "jobs": os.path.exists(DATA),
                    "state": os.path.exists(STATE),
                    "syncReady": bool(cfg["endpoint"] and cfg["token"]),
                    "warnings": _page_cache["warnings"],
                })
            if path == "/api/tailored-file":
                if not self._local_only():
                    return self._json(403, {"ok": False, "error": "cross-origin request refused"})
                code, body, name, ctype = tailored_file((qs.get("path") or [""])[0])
                if code != 200:
                    return self._json(code, body)
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                # A PDF opens in the browser tab (the row's Resume / Cover letter buttons);
                # .docx, or ?download=1, saves it instead.
                disp = tailored_disposition(ctype, (qs.get("download") or [""])[0])
                self.send_header("Content-Disposition", "%s; filename*=UTF-8''%s" % (disp, urllib.parse.quote(name)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return None
            if path in ("/api/job-actions", "/api/tailor-jobs"):
                if not self._local_only():
                    return self._json(403, {"ok": False, "error": "cross-origin request refused"})
                if path == "/api/job-actions":
                    try:
                        after = int((qs.get("after") or ["0"])[0])
                    except ValueError:
                        after = 0
                    return self._json(200, {"ok": True, "actions": jobactions.read(ACTIONS_LOG, after)})
                import tailor
                st = tailor.status(BASE)
                return self._json(200, {"ok": True, **st, "tailored": tailored_files()})
            if path == "/api/jobs":
                with open(DATA, "r", encoding="utf-8") as f:
                    return self._send(200, f.read())
            if path == "/api/state":
                return self._json(200, load_state())
            if path == "/api/not-a-fit":
                urls = load_not_a_fit()
                return self._json(200, {"ok": True, "count": len(urls), "urls": urls})
            if path == "/api/sync":
                return self._proxy_sync("GET", None)
            if path in ("/api/queue", "/api/funnel"):
                if not self._local_only():
                    return self._json(403, {"ok": False, "error": "cross-origin request refused"})
                if HERE not in sys.path:
                    sys.path.insert(0, HERE)
                if path == "/api/queue":
                    import apply_queue
                    def _int(k, default):
                        try:
                            return int((qs.get(k) or [""])[0])
                        except ValueError:
                            return default
                    minutes = _int("minutes", 0) or None
                    items = apply_queue.queue_for_today(minutes, _int("limit", 10), use_sheet=False)
                    return self._json(200, {"ok": True, "count": len(items), "minutes": minutes, "items": items})
                import store
                conn = store.connect()
                try:
                    return self._json(200, {"ok": True, **store.funnel(conn)})
                finally:
                    conn.close()
            if path == "/api/fetch":
                url = (qs.get("url") or [""])[0]
                return self._remote_fetch(url)
            if path == "/api/check-active-log":
                raw_limit = (qs.get("limit") or [""])[0]
                try:
                    limit = int(raw_limit) if raw_limit else 500
                except ValueError:
                    limit = 500
                entries = _read_check_log(limit)
                return self._json(200, {"ok": True, "count": len(entries), "entries": entries})
            return self._json(404, {"ok": False, "error": "not found"})
        except Exception as e:  # noqa: BLE001 -- a 500 with a reason beats a dead socket
            return self._json(500, {"ok": False, "error": str(e)})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        try:
            if u.path == "/api/state":
                payload = json.loads(self._body() or "{}")
                keys = payload.get("keys")
                if isinstance(keys, dict):
                    # A tab holding an older copy must not undo a change made from the CLI.
                    keys = jobactions.reconcile_incoming(keys)[0]
                with _state_lock:
                    old_keys = load_state()["keys"]
                    doc = save_state(keys)
                record_state_events(old_keys, keys)
                return self._json(200, {"ok": True, "updatedAt": doc["updatedAt"],
                                        "count": len(doc["keys"])})
            if u.path == "/api/apply-pack":
                if not self._local_only():
                    return self._json(403, {"ok": False, "error": "cross-origin request refused"})
                payload = json.loads(self._body() or "{}")
                url = payload.get("url")
                if HERE not in sys.path:
                    sys.path.insert(0, HERE)
                from filters import normalize_url
                if not isinstance(url, str) or normalize_url(url) not in known_job_urls():
                    return self._json(404, {"ok": False, "error": "url is not a job on the dashboard"})
                import apply_pack
                r = apply_pack.build_pack(url)
                log("apply-pack: %s -> %s (%d chars jd, %d warning(s))" % (url, r["dir"], r["jd_chars"], len(r["warnings"])))
                if payload.get("open") and hasattr(os, "startfile"):
                    try:
                        os.startfile(r["dir"])
                    except OSError as e:
                        r["warnings"].append("could not open folder: %s" % e)
                return self._json(200, {"ok": True, **r, "dir": os.path.relpath(r["dir"], BASE).replace(os.sep, "/")})
            if u.path == "/api/referral-ask":
                if not self._local_only():
                    return self._json(403, {"ok": False, "error": "cross-origin request refused"})
                payload = json.loads(self._body() or "{}")
                url = payload.get("url")
                if HERE not in sys.path:
                    sys.path.insert(0, HERE)
                from filters import normalize_url
                if not isinstance(url, str) or normalize_url(url) not in known_job_urls():
                    return self._json(404, {"ok": False, "error": "url is not a job on the dashboard"})
                import store
                conn = store.connect()
                try:
                    store.record(conn, url, "referral_ask", {"company": str(payload.get("company") or "")[:200]})
                finally:
                    conn.close()
                log("referral-ask: %s" % url)
                return self._json(200, {"ok": True})
            if u.path in ("/api/job-action", "/api/tailor", "/api/open"):
                if not self._local_only():
                    return self._json(403, {"ok": False, "error": "cross-origin request refused"})
                payload = json.loads(self._body() or "{}")
                if u.path == "/api/open":
                    return self._json(*open_tailored(payload.get("path")))
                url = payload.get("url")
                if HERE not in sys.path:
                    sys.path.insert(0, HERE)
                from filters import normalize_url
                if not isinstance(url, str) or normalize_url(url) not in known_job_urls():
                    return self._json(404, {"ok": False, "error": "url is not a job on the dashboard"})
                if u.path == "/api/job-action":
                    act = {k: payload.get(k) for k in ("url", "kind", "status", "reason") if payload.get(k) is not None}
                    err = jobactions.validate(act)
                    if err:
                        return self._json(400, {"ok": False, "error": err})
                    return self._json(200, {"ok": True, "action": apply_job_action(act)})
                import applications
                import candidate as cand
                import tailor
                job = next((j for k, j in applications.load_jobs(BASE).items() if normalize_url(k) == normalize_url(url)), None)
                rec, why = tailor.start(job or {"url": url}, payload.get("mode") or "local",
                                        bool(payload.get("coverLetter")), cand.local_today())
                if why:
                    return self._json(409, {"ok": False, "error": why})
                log("tailor: %s %s (%s)" % (rec["mode"], rec["company"], rec["id"]))
                return self._json(200, {"ok": True, "run": rec})
            if u.path == "/api/not-a-fit":
                payload = json.loads(self._body() or "{}")
                with _naf_lock:
                    merged = update_not_a_fit(payload.get("add"), payload.get("remove"))
                return self._json(200, {"ok": True, "count": len(merged)})
            if u.path == "/api/sync":
                return self._proxy_sync("POST", self._body())
            if u.path == "/api/check-live":
                payload = json.loads(self._body() or "{}")
                urls = payload.get("urls")
                if not isinstance(urls, list) or not all(isinstance(x, str) for x in urls):
                    return self._json(400, {"ok": False, "error": "urls must be a list of strings"})
                if len(urls) > 200:
                    return self._json(400, {"ok": False, "error": "at most 200 urls per request"})
                if HERE not in sys.path:
                    sys.path.insert(0, HERE)
                import check_live  # noqa: E402  stdlib only, same directory
                results = check_live.check_many(urls, workers=8)
                tally = {}
                for r in results:
                    tally[r["verdict"]] = tally.get(r["verdict"], 0) + 1
                log("check-live: %d urls -> %s" % (len(urls), tally))
                return self._json(200, {"ok": True, "results": results})
            if u.path == "/api/check-active-log":
                payload = json.loads(self._body() or "{}")
                entries = payload.get("entries")
                entries = entries if isinstance(entries, list) else []
                if entries:
                    _append_check_log(entries)
                return self._json(200, {"ok": True, "count": len(entries)})
            return self._json(404, {"ok": False, "error": "not found"})
        except Exception as e:  # noqa: BLE001
            return self._json(500, {"ok": False, "error": str(e)})

    def _proxy_sync(self, method, body):
        """Talk to the Apps Script status store on the page's behalf, swapping in
        the real token. Keeps cross-device status working (phone reads the Sheet)
        without ever handing a credential to the browser."""
        cfg = read_sync_config()
        if not (cfg["endpoint"] and cfg["token"]):
            return self._json(200, {"ok": False, "error": "sync not configured"})
        try:
            if method == "GET":
                url = "%s?token=%s" % (cfg["endpoint"], urllib.parse.quote(cfg["token"]))
                req = urllib.request.Request(url)
            else:
                payload = json.loads(body or "{}")
                payload["token"] = cfg["token"]
                req = urllib.request.Request(
                    cfg["endpoint"],
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "text/plain;charset=utf-8"},
                    method="POST",
                )
            with urllib.request.urlopen(req, timeout=20) as r:
                return self._send(200, r.read(), "application/json; charset=utf-8")
        except Exception as e:  # noqa: BLE001
            return self._json(200, {"ok": False, "error": "sync unreachable: %s" % e})

    def _remote_fetch(self, url):
        if not url.startswith(("http://", "https://")):
            return self._json(400, {"ok": False, "error": "bad url"})
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "job-dashboard/1.0"})
            with urllib.request.urlopen(req, timeout=25) as r:
                return self._send(200, r.read(), "text/plain; charset=utf-8")
        except Exception as e:  # noqa: BLE001
            return self._json(502, {"ok": False, "error": str(e)})


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request, client_address):
        # The base class writes a traceback to sys.stderr, which is None under
        # pythonw. Log it instead so a failing request leaves a trace.
        import traceback
        log("request error from %s:\n%s" % (client_address, traceback.format_exc()))


def serve(port, do_open):
    import traceback
    log("Job dashboard starting")
    log("  data     %s" % DATA)
    log("  state    %s" % STATE)
    cfg = read_sync_config()
    log("  sync     %s" % ("on (token held server-side)" if cfg["endpoint"] and cfg["token"]
                           else "off (no .sync-token)"))
    try:
        cached_html()
        log("  build    ok")
    except Exception as e:  # noqa: BLE001
        log("  build    FAILED: %s" % e)
        log(traceback.format_exc())
        return 1
    url = "http://127.0.0.1:%d/" % port
    threading.Thread(target=_match_scorer_loop, name="match-scorer", daemon=True).start()
    log("  scoring  new jobs against the base resumes every 5 min (match-scores.json)")
    log("  listening on %s" % url)
    if do_open:
        import webbrowser
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    with Server(("127.0.0.1", port), Handler) as httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            log("stopped")
    return 0


# ── Selftest ─────────────────────────────────────────────────────────────────

def _selftest():
    global STATE, SYNC_TOKEN_FILE, NOT_A_FIT, ACTIONS_LOG
    fails = []
    ran = [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    with tempfile.TemporaryDirectory() as td:
        real_state = STATE
        STATE = os.path.join(td, "state.json")

        # cloud Check-active verdicts: latest per URL; a newer manual "active" overrules
        def jl(path, rows):
            with open(path, "w", encoding="utf-8") as f:
                f.write("".join(json.dumps(r) + "\n" for r in rows))
        jl(os.path.join(td, "check-active-cloud.jsonl"), [
            {"url": "https://a.co/1", "verdict": "expired", "checkedAt": "2026-10-10T00:00:00Z"},
            {"url": "https://a.co/2", "verdict": "expired", "checkedAt": "2026-10-10T00:00:00Z"},
            {"url": "https://a.co/2", "verdict": "active", "checkedAt": "2026-10-12T00:00:00Z"},
            {"url": "https://a.co/3", "verdict": "expired", "checkedAt": "2026-10-10T00:00:00Z"},
            "not json"])
        jl(os.path.join(td, "local.jsonl"), [{"url": "https://a.co/3", "verdict": "active", "checkedAt": "2026-10-11T00:00:00Z"}])
        ce = cloud_expired(td, os.path.join(td, "local.jsonl"))
        check("cloud expired: latest verdict per url", [e["url"] for e in ce], ["https://a.co/1"])
        check("cloud expired: missing file is empty", cloud_expired(os.path.join(td, "nope")), [])

        # CLI actions: applied to the state file, logged, recorded, blocklisted
        real_actions, real_naf = ACTIONS_LOG, NOT_A_FIT
        ACTIONS_LOG, NOT_A_FIT = os.path.join(td, "actions.jsonl"), os.path.join(td, "naf.json")
        try:
            save_state({"jobdash_job_dashboard_v3": json.dumps([{"url": "https://a.co/1", "status": "pending"},
                                                               {"url": "https://a.co/2", "status": "pending"}]),
                        "jobdash_removed_jobs_v1": "[]"})
            db = os.path.join(td, "events.db")
            a1 = apply_job_action({"url": "https://a.co/1", "kind": "status", "status": "applied"}, db)
            apply_job_action({"url": "https://a.co/2", "kind": "remove", "reason": "manual"}, db)
            st = json.loads(load_state()["keys"]["jobdash_job_dashboard_v3"])
            check("cli status lands in state", [(j["url"], j["status"]) for j in st], [("https://a.co/1", "applied")])
            check("cli removal blocklisted", load_not_a_fit(), ["https://a.co/2"])
            check("cli action id", a1["id"], 1)
            import store as _store
            c = _store.connect(db)
            check("cli status event recorded", _store.current_status(c)[_store.normalize_url("https://a.co/1")][0], "applied")
            c.close()
            stale = {"jobdash_job_dashboard_v3": json.dumps([{"url": "https://a.co/1", "status": "pending"}]),
                     "jobdash_removed_jobs_v1": "[]", "jobdash_actions_applied_v1": "0"}
            fixed = jobactions.reconcile_incoming(stale, ACTIONS_LOG)[0]
            check("stale page save cannot undo a cli change", json.loads(fixed["jobdash_job_dashboard_v3"])[0]["status"], "applied")
        finally:
            ACTIONS_LOG, NOT_A_FIT = real_actions, real_naf
            for fn in (STATE, STATE + ".bak"):
                if os.path.exists(fn):
                    os.remove(fn)

        # opening a tailored PDF never leaves tailored/
        check("open refuses non-pdf", open_tailored("../dashboard-state.json")[0], 400)
        check("open refuses traversal", open_tailored("../../etc/x.pdf")[0], 404)
        check("open refuses missing", open_tailored("nope-not-here.pdf")[0], 404)
        check("download refuses other types", tailored_file("../dashboard-state.json")[0], 400)
        check("download refuses traversal", tailored_file("../profile/x.docx")[0], 404)
        check("download refuses missing", tailored_file("nope-not-here.pdf")[0], 404)
        check("PDF opens in the tab, docx and ?download=1 save",
              (tailored_disposition("application/pdf"), tailored_disposition("application/pdf", "1"),
               tailored_disposition(TAILORED_TYPES[".docx"])), ("inline", "attachment", "attachment"))

        # 1. empty store reads as an empty map, not a crash
        check("empty state", load_state()["keys"], {})

        # 2-3. round trip
        save_state({"a": "1", "b": "two"})
        check("round trip", load_state()["keys"], {"a": "1", "b": "two"})
        check("updatedAt stamped", bool(load_state()["updatedAt"]), True)

        # 4. a second write leaves a backup of the previous contents
        save_state({"a": "9"})
        check("backup written", json.load(open(STATE + ".bak"))["keys"], {"a": "1", "b": "two"})

        # 5-6. non-string values and non-dict payloads are rejected, not coerced
        try:
            save_state({"a": 1})
            check("numeric value rejected", "accepted", "raised")
        except ValueError:
            check("numeric value rejected", "raised", "raised")
        try:
            save_state(["a"])
            check("list payload rejected", "accepted", "raised")
        except ValueError:
            check("list payload rejected", "raised", "raised")

        # 7. a corrupt state file degrades to empty rather than taking the server down
        with open(STATE, "w") as f:
            f.write("{not json")
        check("corrupt state survives", load_state()["keys"], {})
        STATE = real_state

    # 8-12. the not-a-fit blocklist merges in and out without duplicating
    real_naf = NOT_A_FIT
    with tempfile.TemporaryDirectory() as td:
        NOT_A_FIT = os.path.join(td, "naf.json")
        check("missing file reads empty", load_not_a_fit(), [])
        update_not_a_fit(add=["u1", "u2"])
        check("add", load_not_a_fit(), ["u1", "u2"])
        update_not_a_fit(add=["u1", "u2", "u3"])
        check("re-adding does not duplicate", load_not_a_fit(), ["u1", "u2", "u3"])
        update_not_a_fit(remove=["u2"])
        check("remove", load_not_a_fit(), ["u1", "u3"])
        # A restore must win even when the same URL is still in the posted set,
        # or restoring a job would never actually unblock it for the scan.
        update_not_a_fit(add=["u1", "u3", "u4"], remove=["u4"])
        check("remove beats add in one call", load_not_a_fit(), ["u1", "u3"])
        with open(NOT_A_FIT, "w") as f:
            f.write("{not json")
        check("corrupt file degrades to empty", load_not_a_fit(), [])
    NOT_A_FIT = real_naf

    # sync config: parsed from a fixture, so the test never depends on (or reads) a real credential
    real_tok = SYNC_TOKEN_FILE
    _tok_dir = tempfile.TemporaryDirectory()
    SYNC_TOKEN_FILE = os.path.join(_tok_dir.name, ".sync-token")
    check("missing token file gives blanks", read_sync_config(), {"endpoint": "", "token": ""})
    with open(SYNC_TOKEN_FILE, "w", encoding="utf-8") as f:
        f.write("# comment\nendpoint=https://script.google.com/macros/s/EXAMPLE_DEPLOYMENT_ID/exec\ntoken=fake-token-value-123456\n")
    cfg = read_sync_config()
    check("sync endpoint parsed", cfg["endpoint"].startswith("https://script.google.com"), True)
    check("sync token parsed", len(cfg["token"]) > 10, True)

    # the liveness checker imports, classifies, and leaves unsupported sites alone
    # without touching the network
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import check_live
    check("check_live classifies amazon", check_live.classify("https://www.amazon.jobs/en/jobs/123/x"), ("amazon", ("123",)))
    ev = check_live.check_many(["https://www.metacareers.com/jobs/1"])[0]
    check("check_live leaves unsupported sites unknown", (ev["verdict"], ev["method"]), ("unknown", "unsupported"))

    # 9-13. the real page builds and every swap actually took
    if os.path.exists(TEMPLATE) and os.path.exists(DATA):
        html, warnings, hits = build_html()
        check("localStorage call sites found", hits > 0, True)
        check("no localStorage. left", "localStorage." in html, False)
        check("DS shim injected", "window.DS = (function" in html, True)
        check("boot state injected", "window.__BOOT__ = {" in html, True)
        check("sync url localised", "SYNC_URL = '/api/sync'" in html, True)
        check("no credential in page", cfg["token"] in html, False)
        check("seed placeholder consumed", "/*__SEED_JOBS_DATA__*/" in html, False)
        check("optional patches applied", warnings, [])
    else:
        fails.append("template or data missing, cannot build-test")
    SYNC_TOKEN_FILE = real_tok
    _tok_dir.cleanup()

    # --- origin guard ---
    check("loopback host, no origin", is_local_request("127.0.0.1:8787", None, 8787), True)
    check("localhost host ok", is_local_request("localhost:8787", "http://localhost:8787", 8787), True)
    check("foreign host refused (DNS rebinding)", is_local_request("evil.example:8787", None, 8787), False)
    check("foreign origin refused", is_local_request("127.0.0.1:8787", "http://evil.example", 8787), False)
    check("null origin refused", is_local_request("127.0.0.1:8787", "null", 8787), False)
    check("wrong port refused", is_local_request("127.0.0.1:9999", None, 8787), False)
    check("missing host refused", is_local_request(None, None, 8787), False)

    # --- legacy removals presented as closed only with evidence ---
    keys_in = {"jobdash_removed_jobs_v1": json.dumps([{"url": "https://l.co/1", "reason": "not-a-fit"}, {"url": "https://l.co/2", "reason": "not-a-fit"},
                                                    {"url": "https://l.co/3", "reason": "manual"}])}
    from filters import normalize_url as _nu
    out_keys, n_re = reclassify_removed_in_state(keys_in, {_nu("https://l.co/1"): "expired", _nu("https://l.co/3"): "expired"})
    check("boot reclassifies only verified legacy entries", (n_re, [r["reason"] for r in json.loads(out_keys["jobdash_removed_jobs_v1"])]),
          (1, ["inactive", "not-a-fit", "manual"]))
    check("boot reclassify leaves input untouched", json.loads(keys_in["jobdash_removed_jobs_v1"])[0]["reason"], "not-a-fit")
    check("boot reclassify tolerates a missing key", reclassify_removed_in_state({}, {}), ({}, 0))

    # --- status events from a state save ---
    _real_log = globals()["log"]
    globals()["log"] = lambda msg: None  # keep selftest noise out of the real server log
    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "e.db")
        mk = lambda st: {"jobdash_job_dashboard_v3": json.dumps([{"url": "https://a.co/1", "status": st}])}  # noqa: E731
        check("state save records a status change", record_state_events(mk("pending"), mk("applied"), db), 1)
        check("unchanged state records nothing", record_state_events(mk("applied"), mk("applied"), db), 0)
        rk = lambda *i: {"jobdash_removed_jobs_v1": json.dumps([{"url": u, "reason": r} for u, r in i])}  # noqa: E731
        check("state save records a removal", record_state_events(rk(("https://x.co/0", "manual")), rk(("https://x.co/0", "manual"), ("https://x.co/1", "inactive")), db), 1)
        check("bad db path never raises", record_state_events(mk("pending"), mk("applied"), os.path.join(td, "no", "such", "dir", "x.db")), 0)
    check("boot reclassify tolerates garbage", reclassify_removed_in_state({"jobdash_removed_jobs_v1": "{oops"}, {})[1], 0)
    globals()["log"] = _real_log

    # --- new routes over real HTTP ---
    import http.client
    prev_quiet = os.environ.get("JOBDASH_QUIET")
    os.environ["JOBDASH_QUIET"] = "1"
    srv = Server(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def http_req(method, path, headers=None, body=None):
        # A route that refuses before reading its POST body can close the socket with
        # unread data; Windows then resets the connection (WinError 10053) before the
        # client reads the 403. That is a transport race, not a wrong answer: retry.
        for attempt in range(3):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            try:
                c.request(method, path, body=body, headers=headers or {})
                r = c.getresponse()
                return r.status, r.read().decode("utf-8", "replace")
            except ConnectionError:
                if attempt == 2:
                    raise
            finally:
                c.close()

    try:
        code, body = http_req("GET", "/api/queue?limit=3")
        check("queue route ok", (code, json.loads(body).get("ok")), (200, True))
        check("queue tolerates junk params", http_req("GET", "/api/queue?minutes=abc&limit=zzz")[0], 200)
        check("queue refuses foreign host", http_req("GET", "/api/queue", {"Host": "evil.example"})[0], 403)
        check("funnel refuses foreign origin", http_req("GET", "/api/funnel", {"Origin": "http://evil.example"})[0], 403)
        check("pack refuses foreign origin", http_req("POST", "/api/apply-pack", {"Origin": "http://evil.example"}, '{"url":"x"}')[0], 403)
        check("pack refuses url not on dashboard", http_req("POST", "/api/apply-pack", {}, '{"url":"https://not-on-dashboard.example/x"}')[0], 404)
        check("pack refuses non-string url", http_req("POST", "/api/apply-pack", {}, '{"url":123}')[0], 404)
        check("referral-ask refuses foreign origin", http_req("POST", "/api/referral-ask", {"Origin": "http://evil.example"}, '{"url":"x"}')[0], 403)
        check("referral-ask refuses url not on dashboard", http_req("POST", "/api/referral-ask", {}, '{"url":"https://not-on-dashboard.example/x"}')[0], 404)
        for route in ("/api/job-action", "/api/tailor", "/api/open"):
            check("%s refuses foreign origin" % route, http_req("POST", route, {"Origin": "http://evil.example"}, '{"url":"x"}')[0], 403)
        check("job-action refuses url not on dashboard", http_req("POST", "/api/job-action", {}, '{"url":"https://nope.example/x","kind":"status","status":"applied"}')[0], 404)
        check("tailor refuses url not on dashboard", http_req("POST", "/api/tailor", {}, '{"url":"https://nope.example/x"}')[0], 404)
        check("job-actions read refuses foreign host", http_req("GET", "/api/job-actions", {"Host": "evil.example"})[0], 403)
        code, body = http_req("GET", "/api/job-actions?after=999999")
        check("job-actions read ok", (code, json.loads(body).get("actions")), (200, []))
    finally:
        srv.shutdown()
        srv.server_close()
        if prev_quiet is None:
            os.environ.pop("JOBDASH_QUIET", None)
        else:
            os.environ["JOBDASH_QUIET"] = prev_quiet

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    p = argparse.ArgumentParser(description="Serve the job dashboard locally")
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--open", action="store_true", help="open a browser once ready")
    p.add_argument("--selftest", action="store_true")
    a = p.parse_args()
    install_log_streams()
    if a.selftest:
        return _selftest()
    try:
        return serve(a.port, a.open)
    except Exception:
        import traceback
        log("fatal:\n%s" % traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
