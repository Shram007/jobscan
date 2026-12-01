#!/usr/bin/env python3
"""One-click resume tailoring: start a Claude run for a job and track it to the PDF.

  cloud (--cloud)  `claude --cloud --model sonnet "<task>"` creates a cloud session.
                   It clones GitHub `main`, runs the tailor-resume skill and sends the
                   PDF to the private `tailored-inbox` branch (tailor_inbox.py), never
                   `main`. status() empties that branch into tailored/ here. Paid from
                   the cloud-session credit, not this machine. Opens a console window
                   (`claude --cloud` needs a terminal).
  local (default)  `claude -p --model sonnet "<task>"` in this folder, in a hidden window. The PDF lands
                   in tailored/ directly. Uses normal plan usage.

The task text comes from docs/task-prompts/tailor-cloud.md. Cover letters only when
asked (cover_letter=True).

Every run is a record in ../tailor-jobs.json (gitignored):
  {"id", "url", "company", "title", "mode", "coverLetter", "startedAt", "status",
   "log", "exitCode", "sessionUrl", "files", "estCost"}
status: running -> (cloud) in-cloud -> done | failed | stale
A run is done when a resume for that company appears in tailored/ dated on or after
the day it started (applications.scan_resumes, same company matching as the queue).

Spending guard (queue-config.json > "tailor"): at most daily_cap cloud runs per day,
and none once the estimated spend (est_cost_usd per cloud run) reaches budget_usd.
The estimate is a guide only; the real figure is on your claude.ai usage page.

  python tailor.py --start URL [--cloud] [--cover-letter]
  python tailor.py --nightly [N] [--dry-run] [--no-cover-letter]   # run-digest.bat, 9 PM
  python tailor.py --status
  python tailor.py --selftest
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import applications  # noqa: E402

JOBS_PATH = os.path.join(ROOT, "tailor-jobs.json")
LOG_DIR = os.path.join(ROOT, "packs", "tailor-logs")
PROMPT_PATH = os.path.join(ROOT, "docs", "task-prompts", "tailor-cloud.md")
CONFIG_PATH = os.path.join(ROOT, "queue-config.json")
# cloud_enabled: a cloud run hands its PDF back through the private `tailored-inbox` branch
# (tailor_inbox.py), never `main`; the PC copies it into tailored/ and empties the branch.
DEFAULTS = {"model": "sonnet", "cloud_enabled": True, "daily_cap": 6, "budget_usd": 70.0, "est_cost_usd": 2.0, "stale_hours": 3,
            "local_allowed_tools": "Read Write Edit Glob Grep Skill Bash(node:*) Bash(python:*) Bash(python3:*) "
                                   "Bash(soffice:*) Bash(libreoffice:*) Bash(curl:*) Bash(ls:*) Bash(mkdir:*) Bash(cp:*) Bash(mv:*) "
                                   # Web reads: some boards (e.g. jobs.uber.com) 403 a direct curl, and a
                                   # non-interactive run denies any tool not listed here.
                                   "WebFetch WebSearch mcp__claude_ai_Exa__web_fetch_exa mcp__claude_ai_Exa__web_search_exa"}
# CREATE_NO_WINDOW: a local run (and every console program it starts, e.g. claude.exe,
# python, powershell) gets a hidden console instead of popping a window over your work.
# DETACHED_PROCESS alone is not enough: its children allocate a new, visible console.
NO_WINDOW = 0x08000000 if os.name == "nt" else 0
SESSION_RE = re.compile(r"https://claude\.ai/code/[\w-]+")

SETUP = {
    "cloud": "Run `git fetch origin main && git checkout -B main origin/main`, then read `CLAUDE.md`.",
    "local": ("You are in the project folder on the user's machine. Read `CLAUDE.md`. Do not run git. "
              "If the posting refuses a direct request, read it with WebFetch or the Exa fetch tool, "
              "or find it with WebSearch. This machine has no LibreOffice: make each PDF with "
              "`python resume-tailor/scripts/docx2pdf.py tailored/<stem>.docx` (uses Word, prints the page count). "
              "Shell commands are pre-approved only when they START with python, node, curl, ls, mkdir, cp or mv: "
              "run each as one plain command from the project root (e.g. `python resume-tailor/scripts/jd_tools.py ...`), "
              "never prefixed with cd, an env var or a $(...) substitution, and never chained with && or |, "
              "or it is denied. Save the fetched posting text to `resume-tailor/work/<slug>/jd.txt`."),
}
PUBLISH = {
    "cloud": ("Deliver the new files with ONE command: `python jobscan/tailor_inbox.py push tailored/<stem>.pdf "
              "tailored/<stem>.docx --message 'Tailored resume: {company} {title}'` (add the cover letter PDF if you "
              "made one). It sends them only to the private branch `tailored-inbox`, which the user's PC empties into "
              "its own tailored/ folder. Do NOT `git add`, commit or push anything else: `tailored/` is gitignored and "
              "resumes must never reach `main`. If the command fails, say so first in your reply."),
    "local": "Leave the files in `tailored/`. Do not commit.",
}


def load_config(path=CONFIG_PATH):
    cfg = dict(DEFAULTS)
    try:
        with open(path, encoding="utf-8") as f:
            cfg.update((json.load(f) or {}).get("tailor") or {})
    except (OSError, ValueError):
        pass
    return cfg


def build_prompt(job, mode, cover_letter=False, template_path=PROMPT_PATH):
    with open(template_path, encoding="utf-8") as f:
        text = f.read()
    text = text.split("\n---\n", 1)[-1].strip()
    build = ("Build the tailored resume, then a matching cover letter with the `cover-letter` skill."
             if cover_letter else "Build the tailored resume only. No cover letter.")
    fields = {"company": job.get("company", ""), "title": job.get("title", ""), "url": job.get("url", "")}
    publish = PUBLISH[mode].format(**fields)
    return text.format(setup=SETUP[mode], build=build, publish=publish, **fields)


def command(mode, prompt, cfg):
    # One line, no double quotes: on Windows `claude` is often an npm .cmd wrapper, and
    # cmd.exe mangles multi-line or quoted arguments on the way through.
    prompt = " ".join(prompt.replace('"', "'").split())
    if mode == "cloud":
        return ["claude", "--cloud", prompt, "--model", cfg["model"]]
    return ["claude", "-p", prompt, "--model", cfg["model"], "--allowedTools", cfg["local_allowed_tools"]]


# ── record store ──────────────────────────────────────────────────────────────

def load_jobs(path=JOBS_PATH):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, list) else []
    except (OSError, ValueError):
        return []


def save_jobs(jobs, path=JOBS_PATH):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(jobs, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def update_job(job_id, path=JOBS_PATH, **fields):
    """Read-modify-write one record. Two writers (server, runner) touch different fields."""
    for _ in range(5):
        try:
            jobs = load_jobs(path)
            for j in jobs:
                if j.get("id") == job_id:
                    j.update(fields)
            save_jobs(jobs, path)
            return
        except OSError:
            time.sleep(0.2)


def _utc():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def spend(jobs, cfg, today):
    cloud = [j for j in jobs if j.get("mode") == "cloud" and j.get("status") != "failed"]
    return {"cloudToday": sum(1 for j in cloud if (j.get("startedAt") or "")[:10] == today.isoformat()),
            "estSpent": round(sum(float(j.get("estCost") or 0) for j in cloud), 2),
            "budget": float(cfg["budget_usd"]), "dailyCap": int(cfg["daily_cap"])}


def est_cost(cfg, mode, cover_letter=False):
    """Estimated spend for one run: est_cost_usd per cloud resume, x1.5 with a cover letter."""
    return float(cfg["est_cost_usd"]) * (1.5 if cover_letter else 1) if mode == "cloud" else 0.0


def check_allowed(jobs, job, mode, cfg, today, cover_letter=False):
    """Return a refusal string, or None."""
    for j in jobs:
        if applications.same_company(j.get("company"), job.get("company")) and j.get("url") == job.get("url") \
                and j.get("status") in ("running", "in-cloud"):
            return "already tailoring this role (started %s)" % j.get("startedAt")
    if mode == "cloud" and not cfg.get("cloud_enabled"):
        return ("cloud tailoring is off: resumes stay on this PC and a cloud run can only deliver by pushing "
                "to GitHub. Tailor here instead (set tailor.cloud_enabled in queue-config.json to override)")
    if mode == "cloud":
        s = spend(jobs, cfg, today)
        if s["cloudToday"] >= s["dailyCap"]:
            return "daily cloud cap reached (%d today); raise tailor.daily_cap in queue-config.json or use local" % s["cloudToday"]
        if s["estSpent"] + est_cost(cfg, mode, cover_letter) > s["budget"]:
            return "estimated cloud spend $%.2f would pass the $%.2f budget (tailor.budget_usd)" % (s["estSpent"], s["budget"])
    return None


def start(job, mode="cloud", cover_letter=False, today=None, cfg=None, launcher=None, path=JOBS_PATH):
    """Record and launch one run. Returns (record, None) or (None, refusal).

    mode "chat" launches nothing: it records that you copied the tailoring request into a
    Claude chat, so the PDF the chat produces is linked to this role when it lands in
    tailored/ (see refresh). Copying again restarts the wait instead of adding a run."""
    if mode not in ("cloud", "local", "chat"):
        return None, "mode must be cloud, local or chat"
    if not job.get("url") or not job.get("company"):
        return None, "job needs url and company"
    cfg = cfg or load_config()
    today = today or dt.date.today()
    jobs = load_jobs(path)
    if mode == "chat":
        for j in jobs:
            if j.get("url") == job["url"] and j.get("mode") == "chat" and j.get("status") in ("running", "stale"):
                j.update(startedAt=_utc(), status="running", coverLetter=bool(cover_letter) or bool(j.get("coverLetter")))
                save_jobs(jobs, path)
                return j, None
    why = check_allowed(jobs, job, mode, cfg, today, cover_letter)
    if why:
        return None, why
    rid = "t%d" % int(time.time() * 1000)
    rec = {"id": rid, "url": job["url"], "company": job["company"], "title": job.get("title", ""), "mode": mode,
           "coverLetter": bool(cover_letter), "startedAt": _utc(), "status": "running",
           "log": os.path.join("packs", "tailor-logs", rid + ".log").replace(os.sep, "/"),
           "estCost": est_cost(cfg, mode, cover_letter)}
    jobs.append(rec)
    save_jobs(jobs, path)
    if mode != "chat":
        (launcher or _spawn_runner)(rec, build_prompt(job, mode, cover_letter), cfg, path)
    return rec, None


def clean_env(env=None):
    """The environment for a `claude` child. Variables a running Claude Code session sets
    (CLAUDECODE, CLAUDE_CODE_*, ...) make the child think it is nested in that session and
    use the host's auth, which reports "not logged in"; the user's own login is in
    ~/.claude. CLAUDE_CONFIG_DIR is the user's setting, so it stays."""
    env = dict(os.environ if env is None else env)
    return {k: v for k, v in env.items()
            if k == "CLAUDE_CONFIG_DIR" or not (k.startswith("CLAUDE") or k == "AI_AGENT")}


def console_script(cmd, title):
    """A .cmd file that runs `cmd` in its own console window. `claude --cloud` refuses to
    run without an interactive terminal, so cloud runs cannot be detached and logged like
    local ones. The window stays open on failure so the error can be read."""
    def q(a):
        a = str(a).replace("%", "%%")  # cmd.exe expands %VAR% even inside quotes
        return '"%s"' % a if (not a or any(c in a for c in ' &|<>^()')) else a
    safe_title = "".join(c for c in title if c.isalnum() or c in " -_.,()") or "Tailoring"
    return "\r\n".join(["@echo off", "title %s" % safe_title, " ".join(q(a) for a in cmd),
                         "if errorlevel 1 (echo. & echo Tailoring did not start; the error is above. & pause)", ""])


def _spawn_runner(rec, prompt, cfg, path):
    """Run `python tailor.py --run <id>` detached, so the server returns at once. A cloud run
    on Windows opens its own console instead (see console_script) and is marked in-cloud."""
    os.makedirs(LOG_DIR, exist_ok=True)
    spec = os.path.join(LOG_DIR, rec["id"] + ".json")
    cmd = command(rec["mode"], prompt, cfg)
    with open(spec, "w", encoding="utf-8") as f:
        json.dump({"cmd": cmd, "path": path}, f)
    if rec["mode"] == "cloud" and os.name == "nt":
        import shutil
        cmd = [shutil.which(cmd[0]) or cmd[0]] + cmd[1:]
        bat = os.path.join(LOG_DIR, rec["id"] + ".cmd")
        with open(bat, "w", encoding="utf-8", newline="") as f:
            f.write(console_script(cmd, "Tailoring %s (cloud)" % rec["company"]))
        subprocess.Popen(["cmd.exe", "/c", bat], cwd=ROOT, env=clean_env(),
                         creationflags=0x00000010)  # CREATE_NEW_CONSOLE: a real TTY for --cloud
        update_job(rec["id"], path, status="in-cloud", console=True)
        return
    kw = {"cwd": ROOT, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
          "env": clean_env()}
    if os.name == "nt":
        kw["creationflags"] = NO_WINDOW | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "--run", rec["id"]], **kw)


def run(rec_id, runner=subprocess.run):
    """The detached half: run the claude command, keep its output, record the outcome."""
    spec_path = os.path.join(LOG_DIR, rec_id + ".json")
    with open(spec_path, encoding="utf-8") as f:
        spec = json.load(f)
    log_path = os.path.join(LOG_DIR, rec_id + ".log")
    import shutil
    cmd = list(spec["cmd"])
    cmd[0] = shutil.which(cmd[0]) or cmd[0]  # finds claude.cmd / claude.exe via PATHEXT on Windows
    with open(log_path, "w", encoding="utf-8") as log:
        try:
            r = runner(cmd, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                       timeout=3 * 3600, env=clean_env(), creationflags=NO_WINDOW)
            code = r.returncode
        except FileNotFoundError:
            log.write("claude CLI not found on PATH. Install Claude Code and sign in with `claude auth login`.\n")
            code = 127
        except subprocess.TimeoutExpired:
            log.write("timed out after 3 hours\n")
            code = 124
    with open(log_path, encoding="utf-8", errors="replace") as f:
        out = f.read()
    m = SESSION_RE.search(out)
    jobs = [j for j in load_jobs(spec["path"]) if j.get("id") == rec_id]
    mode = jobs[0]["mode"] if jobs else "local"
    status = "failed" if code != 0 else ("in-cloud" if mode == "cloud" else "running")
    update_job(rec_id, spec["path"], exitCode=code, finishedAt=_utc(), status=status,
               sessionUrl=m.group(0) if m else None)
    return code


def _started(run):
    try:
        return dt.datetime.strptime(run["startedAt"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except (KeyError, ValueError, TypeError):
        return None


def _is_new(r, run):
    """Whether resume file `r` was written after `run` started. Uses the file's exact
    mtime when scan_resumes gave one (a minute of slack for clock rounding), else its date."""
    st = _started(run)
    if isinstance(r.get("mtimeTs"), (int, float)) and st:
        return r["mtimeTs"] >= st.timestamp() - 60
    return r.get("mtime", "") >= (run.get("startedAt") or "")[:10]


def refresh(jobs, resumes, now=None, stale_hours=3):
    """Mark runs done when their resume shows up; stale when nothing arrived in time.
    Pure: returns new list. resumes: applications.scan_resumes() output.

    Each resume file belongs to ONE run, so two roles at the same company never share a
    resume: open runs are served oldest first, each taking the oldest new resume no other
    run has claimed. That is what links a PDF to the exact role it was made for."""
    now = now or dt.datetime.now(dt.timezone.utc)
    out = [dict(j) for j in jobs]
    claimed = {p for j in out if j.get("status") == "done" for p in (j.get("files") or [])}
    waiting = sorted((j for j in out if j.get("status") in ("running", "in-cloud", "stale")),
                     key=lambda j: j.get("startedAt") or "")
    for j in waiting:
        fresh = [r for r in resumes if r["path"] not in claimed and applications.same_company(r["company"], j.get("company"))
                 and _is_new(r, j)]
        res = sorted((r for r in fresh if r["kind"] == "resume"), key=lambda r: (r.get("mtimeTs") or 0, r["path"]))
        if res:
            files = [res[0]["path"]] + ([r["path"] for r in fresh if r["kind"] == "cover"] if j.get("coverLetter") else [])
            j.update(status="done", files=sorted(files))
            claimed.update(files)
            continue
        st = _started(j)
        if st and now - st > dt.timedelta(hours=stale_hours):
            j["status"] = "stale"
    return out


_last_sync = [0.0]
_last_inbox = [0.0]


def status(root=ROOT, path=JOBS_PATH, do_sync=True, sync_every=120, syncer=None, inbox_every=900, inbox=None):
    """Refresh and return {"jobs": [...], "spend": {...}}. While a cloud run is outstanding,
    pulls from GitHub and empties the `tailored-inbox` hand-off branch into tailored/
    (throttled); otherwise checks the hand-off branch every inbox_every seconds, for runs
    started elsewhere."""
    cfg = load_config()
    jobs = load_jobs(path)
    waiting = any(j.get("mode") == "cloud" and j.get("status") in ("running", "in-cloud", "stale") for j in jobs)
    if do_sync and waiting and time.time() - _last_sync[0] > sync_every:
        _last_sync[0] = time.time()
        try:
            (syncer or __import__("sync").sync)(root)
        except Exception:  # noqa: BLE001 -- status must render without git
            pass
    if do_sync and time.time() - _last_inbox[0] > (sync_every if waiting else inbox_every):
        _last_inbox[0] = time.time()
        try:
            (inbox or __import__("tailor_inbox").pull)(root)
        except Exception:  # noqa: BLE001
            pass
    new = refresh(jobs, applications.scan_resumes(os.path.join(root, "tailored")), stale_hours=cfg["stale_hours"])
    if new != jobs:
        save_jobs(new, path)
    import candidate
    return {"jobs": new, "spend": spend(new, cfg, candidate.local_today())}


# ── nightly: cloud tailoring for the top of Apply Next (run-digest.bat, 9 PM) ─────

def role_stem(job):
    """YourName_<Co>_<ROLE>, the filename a resume made for this exact role gets
    (resume-tailor/scripts/jd_tools.py), or None when that module is unavailable."""
    scripts = os.path.join(ROOT, "resume-tailor", "scripts")
    if scripts not in sys.path:
        sys.path.append(scripts)
    try:
        import candidate
        import jd_tools
        return "%s_%s_%s" % (candidate.file_prefix(), jd_tools.ascii_squash(job.get("company") or ""),
                             jd_tools.role_abbrev(job.get("title") or ""))
    except Exception:  # noqa: BLE001
        return None


def own_resume(job, runs, resumes, stem=None):
    """Why this role already has, or is getting, a resume of its own; None if it has none.
    Matched by the job's URL, as the dashboard does: a run for this URL still going, or
    done with its file still in tailored/, or a PDF named with this role's stem. A resume
    made for another role at the same company does not count. A cloud run that never sent
    a PDF back (stale) is not retried here, so one role cannot spend twice unattended."""
    from filters import normalize_url
    n = normalize_url(job.get("url") or "")
    paths = {r["path"] for r in resumes}
    for r in sorted(runs, key=lambda x: x.get("startedAt") or "", reverse=True):
        if normalize_url(r.get("url") or "") != n:
            continue
        st = r.get("status")
        if st in ("running", "in-cloud"):
            return "tailoring already started %s" % r.get("startedAt")
        if st == "done":
            have = [f for f in r.get("files") or [] if f in paths]
            if have:
                return "has its own resume (%s)" % have[0]
        if st == "stale" and r.get("mode") == "cloud":
            return "cloud run from %s sent no PDF back; retry it from the dashboard" % r.get("startedAt")
    if stem and any(p.split("/")[-1].lower() == stem.lower() + ".pdf" for p in paths):
        return "has its own resume (%s.pdf)" % stem
    return None


def nightly(n=3, cover_letter=True, root=ROOT, path=JOBS_PATH, items=None, cfg=None, today=None,
            launcher=None, dry_run=False, refresh_first=True):
    """For each of the top n Apply Next roles with no resume of its own, start a cloud run
    through start(), the same call as the dashboard's "Tailor in cloud" button, so the
    daily cap, the budget guard and the tailored-inbox hand-off are identical. Results come
    back on later status() polls, linked to the role by its URL. Returns [(job, rec, note)]."""
    import candidate
    cfg = cfg or load_config()
    today = today or candidate.local_today()
    if refresh_first:
        try:
            status(root, path)  # empties tailored-inbox, links last night's PDFs to their runs
        except Exception:  # noqa: BLE001
            pass
    if items is None:
        import apply_queue
        items = apply_queue.queue_for_today(limit=n)
    resumes = applications.scan_resumes(os.path.join(root, "tailored"))
    out = []
    for it in items[:n]:
        job = {"url": it.get("url", ""), "company": it.get("company", ""), "title": it.get("title", "")}
        note = own_resume(job, load_jobs(path), resumes, role_stem(job))
        if note:
            out.append((job, None, "skip: " + note))
            continue
        if dry_run:
            why = check_allowed(load_jobs(path), job, "cloud", cfg, today, cover_letter)
            out.append((job, None, ("refused: " + why) if why else "would start ($%.2f est.)" % est_cost(cfg, "cloud", cover_letter)))
            continue
        rec, why = start(job, "cloud", cover_letter, today, cfg, launcher, path)
        out.append((job, rec, ("refused: " + why) if why else "started %s ($%.2f est.)" % (rec["id"], rec["estCost"])))
    return out


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    import tempfile
    td = tempfile.mkdtemp()
    path = os.path.join(td, "jobs.json")
    check("cloud on by default (delivers via tailored-inbox)", check_allowed([], {"company": "A", "url": "u"}, "cloud",
                                                                              dict(DEFAULTS), dt.date.today()), None)
    cfg = dict(DEFAULTS, cloud_enabled=True, daily_cap=2, budget_usd=5.0, est_cost_usd=2.0)
    job = {"url": "https://jobs.ashbyhq.com/acme/1", "company": "Acme AI", "title": "Software Engineer"}

    p = build_prompt(job, "cloud")
    check("prompt names the job", ("Acme AI | Software Engineer" in p, job["url"] in p), (True, True))
    check("cloud prompt delivers via tailored-inbox, never main",
          ("tailor_inbox.py push" in p, "Tailored resume: Acme AI" in p, "git push origin main" in p), (True, True, False))
    check("resume only by default", "No cover letter" in p, True)
    check("cover letter on request", "cover-letter" in build_prompt(job, "cloud", cover_letter=True), True)
    check("local prompt never runs git", ("Do not run git" in build_prompt(job, "local"),
                                          "git push" in build_prompt(job, "local")), (True, False))
    check("template header stripped", p.startswith("Tailor a resume for one job"), True)
    check("cloud command", command("cloud", "x", cfg)[:3] + command("cloud", "x", cfg)[3:5], ["claude", "--cloud", "x", "--model", "sonnet"])
    check("local command has tool allowlist", "--allowedTools" in command("local", "x", cfg), True)
    check("local prompt names the Word PDF converter", "docx2pdf.py" in build_prompt(job, "local"), True)
    check("local runs get no window", NO_WINDOW, 0x08000000 if os.name == "nt" else 0)
    allow = command("local", "x", cfg)[-1].split()
    check("local allowlist can fetch the posting",
          ("WebFetch" in allow, "mcp__claude_ai_Exa__web_fetch_exa" in allow), (True, True))
    cs = console_script(["C:/x/claude.exe", "--cloud", "fix 100% & ship", "--model", "sonnet"], "Tailoring A&B (cloud)")
    check("console script quotes the task and doubles %", '"fix 100%% & ship"' in cs, True)
    check("console script title is cmd-safe", cs.split("\r\n")[1], "title Tailoring AB (cloud)")
    check("console script pauses on failure", "pause" in cs.split("\r\n")[3], True)
    check("bare & is quoted", console_script(["a&b"], "t").split("\r\n")[2], '"a&b"')
    env = clean_env({"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "x", "CLAUDE_CONFIG_DIR": "d", "PATH": "p", "AI_AGENT": "z"})
    check("child env drops the parent session's Claude vars", sorted(env), ["CLAUDE_CONFIG_DIR", "PATH"])
    check("task passed as one line without double quotes", command("cloud", 'a\n  "b"\nc', cfg)[2], "a 'b' c")

    launched = []
    t = dt.datetime.now(dt.timezone.utc).date()  # start() stamps real UTC time, so "today" must be real too
    rec, why = start(job, "cloud", today=t, cfg=cfg, launcher=lambda *a: launched.append(a[0]["id"]), path=path)
    check("start records and launches", (why, rec["status"], launched == [rec["id"]]), (None, "running", True))
    check("same role twice refused", start(job, "cloud", today=t, cfg=cfg, launcher=lambda *a: None, path=path)[1] is not None, True)
    job2 = dict(job, url="https://jobs.ashbyhq.com/acme/2")
    rec2, why2 = start(job2, "cloud", today=t, cfg=cfg, launcher=lambda *a: None, path=path)
    check("second cloud run ok", why2, None)
    job3 = dict(job, url="https://jobs.ashbyhq.com/acme/3")
    check("daily cap refuses", "daily cloud cap" in (start(job3, "cloud", today=t, cfg=cfg, launcher=lambda *a: None, path=path)[1] or ""), True)
    check("budget refuses", "budget" in (start(job3, "cloud", today=t + dt.timedelta(days=1), cfg=cfg,
                                               launcher=lambda *a: None, path=path)[1] or ""), True)
    check("local ignores cloud limits", start(job3, "local", today=t, cfg=cfg, launcher=lambda *a: None, path=path)[1], None)
    check("bad mode refused", start(job, "mars", cfg=cfg, path=path)[1], "mode must be cloud, local or chat")
    s = spend(load_jobs(path), cfg, t)
    check("spend counts cloud only", (s["cloudToday"], s["estSpent"]), (2, 4.0))

    jobs = load_jobs(path)
    resumes = [{"company": "AcmeAI", "kind": "resume", "path": "YourName_AcmeAI_SWE.pdf", "mtime": "2026-10-15"},
               {"company": "Other", "kind": "resume", "path": "x.pdf", "mtime": "2026-10-15"}]
    for j in jobs:
        j["startedAt"] = "2026-10-15T10:00:00Z"
    done = refresh(jobs, resumes, now=dt.datetime(2026, 10, 15, 11, tzinfo=dt.timezone.utc))
    check("one resume finishes only the oldest run at that company",
          [j["status"] for j in done], ["done"] + ["running"] * (len(done) - 1))
    check("files recorded", done[0]["files"], ["YourName_AcmeAI_SWE.pdf"])
    two = resumes + [{"company": "AcmeAI", "kind": "resume", "path": "YourName_AcmeAI_MLE.pdf", "mtime": "2026-10-15"}]
    again = refresh(done, two, now=dt.datetime(2026, 10, 15, 11, tzinfo=dt.timezone.utc))
    check("a second resume goes to the next run, never a shared file",
          [j.get("files") for j in again][:2], [["YourName_AcmeAI_SWE.pdf"], ["YourName_AcmeAI_MLE.pdf"]])
    one = {"company": "AcmeAI", "startedAt": "2026-10-15T10:00:00Z", "status": "running"}
    ts = dt.datetime(2026, 10, 15, 10, tzinfo=dt.timezone.utc).timestamp()
    check("exact mtime: a PDF from earlier that day does not count",
          refresh([one], [{"company": "AcmeAI", "kind": "resume", "path": "a.pdf", "mtime": "2026-10-15", "mtimeTs": ts - 3600}],
                  now=dt.datetime(2026, 10, 15, 11, tzinfo=dt.timezone.utc))[0]["status"], "running")
    check("exact mtime: a PDF after the start does",
          refresh([one], [{"company": "AcmeAI", "kind": "resume", "path": "a.pdf", "mtime": "2026-10-15", "mtimeTs": ts + 600}],
                  now=dt.datetime(2026, 10, 15, 11, tzinfo=dt.timezone.utc))[0]["status"], "done")
    chat_path = os.path.join(td, "chat.json")
    calls = []
    c1, why = start(job, "chat", cfg=cfg, launcher=lambda *a: calls.append(a), path=chat_path)
    check("chat run records without launching or costing", (why, c1["mode"], c1["status"], c1["estCost"], calls), (None, "chat", "running", 0.0, []))
    c2, _ = start(job, "chat", cover_letter=True, cfg=cfg, path=chat_path)
    check("copying again restarts the same chat run", (c2["id"] == c1["id"], len(load_jobs(chat_path)), c2["coverLetter"]), (True, 1, True))
    old = [{"company": "Zed", "startedAt": "2026-10-15T00:00:00Z", "status": "in-cloud"}]
    check("nothing after the window -> stale",
          refresh(old, resumes, now=dt.datetime(2026, 10, 15, 5, tzinfo=dt.timezone.utc))[0]["status"], "stale")
    older_pdf = [{"company": "AcmeAI", "kind": "resume", "path": "old.pdf", "mtime": "2026-10-01"}]
    check("an older resume does not count",
          refresh([dict(jobs[0], status="running")], older_pdf, now=dt.datetime(2026, 10, 15, 11, tzinfo=dt.timezone.utc))[0]["status"],
          "running")

    class R:
        returncode = 0
    os.makedirs(LOG_DIR, exist_ok=True)
    rid = rec2["id"]
    spec = os.path.join(LOG_DIR, rid + ".json")
    with open(spec, "w", encoding="utf-8") as f:
        json.dump({"cmd": ["claude"], "path": path}, f)

    def fake_run(cmd, stdout=None, **kw):
        stdout.write("Session ID: session_01X\nView: https://claude.ai/code/session_01X?from=cli\n")
        return R()
    check("runner exit code", run(rid, runner=fake_run), 0)
    after = [j for j in load_jobs(path) if j["id"] == rid][0]
    check("cloud run -> in-cloud with session link", (after["status"], after["sessionUrl"]),
          ("in-cloud", "https://claude.ai/code/session_01X"))

    def missing(cmd, **kw):
        raise FileNotFoundError
    with open(spec, "w", encoding="utf-8") as f:
        json.dump({"cmd": ["claude"], "path": path}, f)
    check("missing CLI -> failed", (run(rid, runner=missing), [j for j in load_jobs(path) if j["id"] == rid][0]["status"]),
          (127, "failed"))
    for fn in (spec, os.path.join(LOG_DIR, rid + ".log")):
        try:
            os.remove(fn)
        except OSError:
            pass

    # nightly: top-n roles, matched by URL, through start()
    check("cover letter costs 1.5x", (est_cost(cfg, "cloud"), est_cost(cfg, "cloud", True), est_cost(cfg, "local", True)),
          (2.0, 3.0, 0.0))
    np_ = os.path.join(td, "nightly.json")
    q = [{"url": "https://jobs.ashbyhq.com/n/1", "company": "Nco", "title": "SWE"},
         {"url": "https://jobs.ashbyhq.com/n/2", "company": "Mco", "title": "AI Engineer"},
         {"url": "https://jobs.ashbyhq.com/n/3", "company": "Oco", "title": "SWE"},
         {"url": "https://jobs.ashbyhq.com/n/4", "company": "Pco", "title": "SWE"}]
    save_jobs([{"id": "a", "url": q[1]["url"], "company": "Mco", "mode": "cloud", "status": "in-cloud",
                "startedAt": "2026-11-24T02:00:00Z", "estCost": 3.0}], np_)
    started = []
    ncfg = dict(DEFAULTS, daily_cap=5, budget_usd=100.0)
    res = nightly(3, root=td, path=np_, items=q, cfg=ncfg, today=t, refresh_first=False,
                  launcher=lambda rec, *a: started.append(rec["url"]))
    check("nightly takes the top 3 only, skips a role already tailoring",
          ([r[2].split(" ")[0] for r in res], started), (["started", "skip:", "started"], [q[0]["url"], q[2]["url"]]))
    recs = [j for j in load_jobs(np_) if j["url"] == q[0]["url"]]
    check("nightly runs are cloud with a cover letter at $3", (recs[0]["mode"], recs[0]["coverLetter"], recs[0]["estCost"]),
          ("cloud", True, 3.0))
    res = nightly(3, root=td, path=np_, items=q, cfg=ncfg, today=t, refresh_first=False, launcher=lambda *a: None)
    check("second night: all three already covered", [r[2].split(" ")[0] for r in res], ["skip:"] * 3)
    check("own resume by URL, never by company",
          (own_resume({"url": "u1"}, [{"url": "u1", "status": "done", "files": ["A.pdf"]}], [{"path": "A.pdf"}]) is not None,
           own_resume({"url": "u2"}, [{"url": "u1", "status": "done", "files": ["A.pdf"]}], [{"path": "A.pdf"}])),
          (True, None))
    check("own resume by role stem", own_resume({"url": "u9"}, [], [{"path": "YourName_Nco_SWE.pdf"}],
                                                "YourName_Nco_SWE") is not None, True)
    check("a stale cloud run is not retried unattended",
          own_resume({"url": "u3"}, [{"url": "u3", "status": "stale", "mode": "cloud"}], []) is not None, True)
    tight = dict(ncfg, budget_usd=5.0)
    dry = nightly(1, root=td, path=os.path.join(td, "dry.json"), items=[dict(q[3])], cfg=tight, today=t,
                  refresh_first=False, dry_run=True)
    check("dry run launches nothing", (dry[0][2].startswith("would start"), load_jobs(os.path.join(td, "dry.json"))), (True, []))
    save_jobs([{"id": "b", "url": "x", "company": "Z", "mode": "cloud", "status": "done", "startedAt": "2026-11-01T00:00:00Z",
                "estCost": 2.5}], os.path.join(td, "b.json"))
    check("budget guard uses the cover-letter cost ($2.50 + $3 > $5)",
          nightly(1, root=td, path=os.path.join(td, "b.json"), items=[dict(q[3])], cfg=tight, today=t,
                  refresh_first=False, launcher=lambda *a: None)[0][2].startswith("refused: estimated"), True)

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", metavar="URL")
    ap.add_argument("--local", action="store_true", help="default; kept for old scripts")
    ap.add_argument("--cloud", action="store_true", help="run in a cloud session (opens a console, pushes to main)")
    ap.add_argument("--cover-letter", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--nightly", type=int, nargs="?", const=3, metavar="N",
                    help="cloud-tailor each of the top N Apply Next roles with no resume of its own (default 3)")
    ap.add_argument("--no-cover-letter", action="store_true", help="--nightly: resume only")
    ap.add_argument("--dry-run", action="store_true", help="--nightly: show what would start, launch nothing")
    ap.add_argument("--run", metavar="ID", help=argparse.SUPPRESS)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    if a.run:
        return run(a.run)
    if a.nightly is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except AttributeError:
            pass
        import candidate
        res = nightly(a.nightly, cover_letter=not a.no_cover_letter, dry_run=a.dry_run)
        print("NIGHTLY TAILOR %s: top %d Apply Next role(s)%s" % (candidate.local_today(), a.nightly,
                                                             " (dry run)" if a.dry_run else ""))
        for job, _rec, note in res:
            print("  %s | %s: %s" % (job["company"], job["title"][:60], note))
        if not res:
            print("  nothing eligible in Apply Next")
        s = spend(load_jobs(), load_config(), candidate.local_today())
        print("est. cloud spend $%.2f of $%.2f (%d cloud run(s) today, cap %d)" % (
            s["estSpent"], s["budget"], s["cloudToday"], s["dailyCap"]))
        return 1 if any(n.startswith("refused") for _j, _r, n in res) else 0
    if a.start:
        import candidate
        from filters import normalize_url
        jobs = applications.load_jobs(ROOT)
        job = next((j for u, j in jobs.items() if normalize_url(u) == normalize_url(a.start)), None)
        if not job:
            print("not a job on the dashboard: %s" % a.start)
            return 2
        rec, why = start(job, "cloud" if a.cloud else "local", a.cover_letter, candidate.local_today())
        print(why or "started %s (%s): log %s" % (rec["id"], rec["mode"], rec["log"]))
        return 1 if why else 0
    if a.status:
        print(json.dumps(status(), indent=1))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
