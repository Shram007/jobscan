#!/usr/bin/env python3
"""Hand-off of cloud-built resumes to this PC without ever putting them on `main`.

A cloud tailoring session runs on a remote machine that cannot see this disk, so the
PDF has to travel through something both sides reach. That is a private branch,
`tailored-inbox`, used as a mailbox:

  push (cloud)  add files to `inbox/` on the branch with git plumbing (hash-object,
                mktree, commit-tree): no checkout, no index, `main` and the working
                tree are never touched. Retries on a race with another run.
  pull (PC)     fetch the branch, copy each `inbox/` file into ../tailored/, then
                force the branch back to one empty commit (lease on the tip it read,
                so a file that arrived meanwhile is never lost: the lease fails and
                the next pull takes it). The commits that held the PDFs become
                unreachable and GitHub garbage-collects them.

`tailored/` stays gitignored. tailor.status() calls pull() while a cloud run is
waiting (and every 15 minutes otherwise, for runs started elsewhere).

  python tailor_inbox.py push FILE [FILE ...] [--message MSG]
  python tailor_inbox.py pull
  python tailor_inbox.py --selftest
"""
import argparse
import datetime as dt
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BRANCH = "tailored-inbox"
TRACK = "refs/remotes/origin/" + BRANCH
DIR = "inbox"
EXTS = (".pdf", ".docx")
IDENT = {"GIT_AUTHOR_NAME": "tailor-inbox", "GIT_AUTHOR_EMAIL": "tailor-inbox@localhost",
         "GIT_COMMITTER_NAME": "tailor-inbox", "GIT_COMMITTER_EMAIL": "tailor-inbox@localhost"}
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _git(root, *args, data=None):
    """(code, stdout bytes, stderr text). Never raises."""
    try:
        r = subprocess.run(["git"] + list(args), cwd=root, input=data, capture_output=True, timeout=120,
                           env=dict(os.environ, **IDENT), creationflags=NO_WINDOW)
        return r.returncode, r.stdout, r.stderr.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError) as e:
        return 1, b"", str(e)


def _out(root, *args, data=None):
    code, out, err = _git(root, *args, data=data)
    if code != 0:
        raise RuntimeError("git %s: %s" % (args[0], err.strip()[:300]))
    return out.decode("utf-8").strip()


def _fetch(root, remote):
    """Tip sha of the remote branch, or None when it does not exist yet."""
    code, _o, _e = _git(root, "fetch", "-q", remote, "+refs/heads/%s:%s" % (BRANCH, TRACK))
    if code != 0:
        return None
    code, out, _e = _git(root, "rev-parse", "--verify", "-q", TRACK)
    return out.decode().strip() if code == 0 else None


def _entries(root, tip):
    """[(mode, type, sha, name)] under inbox/ at tip."""
    if not tip:
        return []
    code, out, _e = _git(root, "ls-tree", tip, DIR + "/")
    rows = []
    for line in out.decode("utf-8").splitlines() if code == 0 else []:
        meta, path = line.split("\t", 1)
        mode, typ, sha = meta.split()
        if typ == "blob":
            rows.append((mode, typ, sha, path.split("/", 1)[1]))
    return rows


def _tree(root, rows):
    inner = _out(root, "mktree", data="".join("%s %s %s\t%s\n" % r for r in rows).encode("utf-8"))
    return _out(root, "mktree", data=("040000 tree %s\t%s\n" % (inner, DIR)).encode("utf-8"))


def push(files, root=ROOT, remote="origin", message="Tailored resume", tries=4):
    """Add files to inbox/ on the branch. Returns {"ok", "files", "error"}."""
    names = []
    for f in files:
        if not os.path.isfile(f) or not f.lower().endswith(EXTS):
            return {"ok": False, "files": [], "error": "not a .pdf/.docx file: %s" % f}
        names.append(os.path.basename(f))
    err = ""
    for _ in range(tries):
        try:
            tip = _fetch(root, remote)
            keep = [r for r in _entries(root, tip) if r[3] not in names]
            new = [("100644", "blob", _out(root, "hash-object", "-w", "--", f), os.path.basename(f)) for f in files]
            tree = _tree(root, sorted(keep + new, key=lambda r: r[3]))
            commit = _out(root, "commit-tree", tree, *(["-p", tip] if tip else []), "-m", message)
            code, _o, err = _git(root, "push", "-q", remote, "%s:refs/heads/%s" % (commit, BRANCH))
            if code == 0:
                return {"ok": True, "files": names, "error": ""}
        except RuntimeError as e:
            err = str(e)
    return {"ok": False, "files": [], "error": err.strip()[:300]}


def pull(root=ROOT, dest=None, remote="origin", now=None):
    """Copy inbox/ files into dest (../tailored), then empty the branch.
    Returns {"ok", "copied": [names], "replaced": [names], "error"}. Never raises."""
    dest = dest or os.path.join(root, "tailored")
    out = {"ok": True, "copied": [], "replaced": [], "error": ""}
    tip = _fetch(root, remote)
    rows = _entries(root, tip)
    if not rows:
        return out
    stamp = (now or dt.datetime.now()).strftime("%Y%m%d-%H%M")
    try:
        os.makedirs(dest, exist_ok=True)
        for _m, _t, sha, name in rows:
            name = os.path.basename(name)
            if not name.lower().endswith(EXTS):
                continue
            data = subprocess.run(["git", "cat-file", "blob", sha], cwd=root, capture_output=True, check=True,
                                  creationflags=NO_WINDOW).stdout
            target = os.path.join(dest, name)
            if os.path.exists(target):
                with open(target, "rb") as f:
                    if f.read() == data:
                        continue
                stem, ext = os.path.splitext(target)
                os.replace(target, "%s.old-%s%s" % (stem, stamp, ext))
                out["replaced"].append(name)
            with open(target + ".part", "wb") as f:
                f.write(data)
            os.replace(target + ".part", target)
            out["copied"].append(name)
        empty = _out(root, "mktree", data=b"")
        commit = _out(root, "commit-tree", empty, "-m", "inbox emptied")
        code, _o, err = _git(root, "push", "-q", "--force-with-lease=refs/heads/%s:%s" % (BRANCH, tip),
                             remote, "%s:refs/heads/%s" % (commit, BRANCH))
        if code != 0:  # a file arrived meanwhile: keep it for the next pull
            out["error"] = "not emptied yet: " + err.strip()[:200]
    except (OSError, RuntimeError, subprocess.SubprocessError) as e:
        out.update(ok=False, error=str(e)[:300])
    return out


def _selftest():
    import shutil
    import tempfile
    ran = [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            print("FAIL %s: got %r want %r" % (name, got, want))
            sys.exit(1)
    tmp = tempfile.mkdtemp()
    try:
        _out(tmp, "init", "-q", "--bare", "remote.git")
        for side in ("cloud", "pc"):
            _out(tmp, "init", "-q", side)
            _out(os.path.join(tmp, side), "remote", "add", "origin", os.path.join(tmp, "remote.git"))
        cloud, pc = os.path.join(tmp, "cloud"), os.path.join(tmp, "pc")
        dest = os.path.join(pc, "tailored")
        a = os.path.join(cloud, "A_SWE.pdf")
        with open(a, "wb") as f:
            f.write(b"%PDF one")
        check("pull with no branch is a no-op", pull(pc, dest)["copied"], [])
        check("push creates the branch", push([a], cloud)["ok"], True)
        check("push refuses non-pdf", push([os.path.join(tmp, "x.txt")], cloud)["ok"], False)
        b = os.path.join(cloud, "B_FDE.docx")
        with open(b, "wb") as f:
            f.write(b"docx")
        check("second push keeps the first file", push([b], cloud)["ok"], True)
        check("cloud work tree untouched", sorted(os.listdir(cloud)), [".git", "A_SWE.pdf", "B_FDE.docx"])
        r = pull(pc, dest)
        check("pull copies both", sorted(r["copied"]), ["A_SWE.pdf", "B_FDE.docx"])
        with open(os.path.join(dest, "A_SWE.pdf"), "rb") as f:
            check("bytes intact", f.read(), b"%PDF one")
        check("branch emptied", _entries(pc, _fetch(pc, "origin")), [])
        check("second pull has nothing", pull(pc, dest)["copied"], [])
        with open(a, "wb") as f:
            f.write(b"%PDF two")
        check("push after emptying", push([a], cloud)["ok"], True)
        r = pull(pc, dest, now=dt.datetime(2026, 1, 2, 3, 4))
        check("changed file replaces, old kept", (r["copied"], r["replaced"]), (["A_SWE.pdf"], ["A_SWE.pdf"]))
        check("old copy named", os.path.exists(os.path.join(dest, "A_SWE.old-20260102-0304.pdf")), True)
        code = _git(tmp, "--git-dir", os.path.join(tmp, "remote.git"), "rev-parse", "--verify", "-q",
                    "refs/heads/main")[0]
        check("main never created on the remote", code != 0, True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", nargs="?", choices=("push", "pull"))
    ap.add_argument("files", nargs="*")
    ap.add_argument("--message", default="Tailored resume")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    if a.cmd == "push":
        r = push(a.files, message=a.message)
        print(("pushed to %s: %s" % (BRANCH, ", ".join(r["files"]))) if r["ok"] else "push failed: " + r["error"])
        return 0 if r["ok"] else 1
    if a.cmd == "pull":
        r = pull()
        print("copied: %s%s" % (", ".join(r["copied"]) or "nothing", ("  (" + r["error"] + ")") if r["error"] else ""))
        return 0 if r["ok"] else 1
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
