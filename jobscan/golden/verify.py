#!/usr/bin/env python3
"""Cross-platform golden check for filters.py.

Runs the same four cases as capture.sh into a temp dir and compares each output with
golden/before/, ignoring line endings (Windows writes CRLF, the baselines are LF).
Exit 0 when all match. c.txt is EXPECTED to drift: case c reads the live, append-only
../seen-urls.txt, so its dedup count grows. c.json must still match.

  python golden/verify.py            compare against golden/before/
  python golden/verify.py --update   rewrite golden/before/ from the current output (LF endings)
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
JOBSCAN = os.path.dirname(HERE)
CORPUS = "tests/fixtures/corpus.json"
CASES = {
    "a": ["--after", "2026-01-01"],
    "b": ["--after", "2026-01-01", "--strict-seniority"],
    "c": ["--after", "2026-06-01", "--seen", "../seen-urls.txt"],
    "d": ["--after", "2026-01-01", "--dup-cap", "1"],
}
MAY_DRIFT = {"c.txt"}


def norm(b):
    return b.replace(b"\r\n", b"\n")


def main():
    update = "--update" in sys.argv[1:]
    bad = []
    with tempfile.TemporaryDirectory() as out:
        for name, args in CASES.items():
            cmd = [sys.executable, "filters.py", "--in", CORPUS, *args,
                   "--out", os.path.join(out, name + ".json"), "--report", os.path.join(out, name + ".txt")]
            r = subprocess.run(cmd, cwd=JOBSCAN, capture_output=True, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            if r.returncode != 0:
                print("case %s failed to run:\n%s" % (name, r.stderr.decode("utf-8", "replace")))
                return 2
        for name in CASES:
            for ext in ("json", "txt"):
                fn = "%s.%s" % (name, ext)
                with open(os.path.join(out, fn), "rb") as f:
                    got = norm(f.read())
                if update:
                    os.makedirs(os.path.join(HERE, "before"), exist_ok=True)
                    with open(os.path.join(HERE, "before", fn), "wb") as f:
                        f.write(got)
                    continue
                with open(os.path.join(HERE, "before", fn), "rb") as f:
                    want = norm(f.read())
                if got != want:
                    (print("drift (allowed) %s" % fn) if fn in MAY_DRIFT else bad.append(fn))
    if update:
        print("GOLDEN UPDATED (%d files)" % (len(CASES) * 2))
        return 0
    if bad:
        print("GOLDEN MISMATCH: " + ", ".join(bad))
        return 1
    print("GOLDEN OK (%d files)" % (len(CASES) * 2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
