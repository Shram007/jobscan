#!/usr/bin/env python3
"""Two-way sync with GitHub `main`, the one implementation behind sync-data.bat,
`jobs sync` and the dashboard's tailoring status.

  pull  what the cloud pushed: the daily scan's data, tailored resumes, verdicts
  push  not-a-fit.json, which the local dashboard writes when you close or drop a role

Never fails its caller: every step reports instead of raising, and nothing is
force-pushed or rebased. A pull that would overwrite local edits to scan-written
files stops and says so (commit or discard them first, see CLAUDE.md).

  python sync.py            pull + push
  python sync.py --pull     pull only
  python sync.py --selftest
"""
import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PUSHED_FILES = ("not-a-fit.json",)


def _git(args, runner, cwd):
    try:
        r = runner(["git"] + args, cwd=cwd, capture_output=True, text=True, timeout=120)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.SubprocessError) as e:
        return -1, str(e)


def sync(root=ROOT, push=True, runner=subprocess.run):
    """Return {"ok", "pulled", "pushed", "notes": [...]}."""
    notes, out = [], {"ok": True, "pulled": False, "pushed": False}
    code, _ = _git(["rev-parse", "--is-inside-work-tree"], runner, root)
    if code != 0:
        return dict(out, ok=False, notes=["not a git checkout (or git is not installed)"])
    if push:
        _git(["add"] + list(PUSHED_FILES), runner, root)
        code, _ = _git(["diff", "--cached", "--quiet"], runner, root)
        if code == 1:
            c, msg = _git(["commit", "-q", "-m", "Dashboard: not-a-fit update"], runner, root)
            notes.append("committed not-a-fit.json" if c == 0 else "commit failed: " + msg.strip()[:200])
    code, msg = _git(["pull", "-q", "--no-rebase", "--no-edit", "origin", "main"], runner, root)
    if code != 0:
        return dict(out, ok=False, notes=notes + ["pull failed: " + msg.strip()[:300]])
    out["pulled"] = True
    if push:
        code, msg = _git(["push", "-q", "origin", "HEAD:main"], runner, root)
        out["pushed"] = code == 0
        if code != 0:
            notes.append("push failed, will retry next time: " + msg.strip()[:200])
    out["notes"] = notes
    return out


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    class R:
        def __init__(self, code, out=""):
            self.returncode, self.stdout, self.stderr = code, out, ""

    def fake(script):
        calls = []

        def run(cmd, **kw):
            calls.append(" ".join(cmd[1:3]))
            for prefix, code in script.items():
                if " ".join(cmd[1:]).startswith(prefix):
                    return R(code)
            return R(0)
        return run, calls

    run, calls = fake({"diff --cached": 1})
    r = sync("/x", runner=run)
    check("full sync ok", (r["ok"], r["pulled"], r["pushed"]), (True, True, True))
    check("commits staged blocklist", "committed not-a-fit.json" in r["notes"], True)
    check("pull then push order", [c for c in calls if c.startswith(("pull", "push"))], ["pull -q", "push -q"])
    run, calls = fake({"diff --cached": 0})
    sync("/x", runner=run)
    check("nothing staged, no commit", any(c.startswith("commit") for c in calls), False)
    run, _ = fake({"pull": 1})
    r = sync("/x", runner=run)
    check("pull failure reported, no push", (r["ok"], r["pushed"]), (False, False))
    run, calls = fake({})
    r = sync("/x", push=False, runner=run)
    check("pull-only never stages or pushes", any(c.startswith(("add", "push")) for c in calls), False)
    run, _ = fake({"rev-parse": 128})
    check("not a checkout", sync("/x", runner=run)["ok"], False)

    def boom(cmd, **kw):
        raise OSError("git missing")
    check("git missing never raises", sync("/x", runner=boom)["ok"], False)

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pull", action="store_true", help="pull only")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    r = sync(push=not a.pull)
    for n in r["notes"]:
        print("sync: " + n)
    print("sync: up to date with origin/main." if r["ok"] else "sync: not synced. Run \"git status\" in this folder.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
