#!/usr/bin/env python3
"""Run every script's --selftest and print one line each. Exit 1 if any fails.

Expected check counts come from ../scan-config.json > tunables.selftest_expected,
so counts live in one place. A count mismatch is a warning, not a failure:
the script's own PASS/FAIL is authoritative.
"""
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = ["filters", "parse_board", "push", "gh_twopass", "sr_twopass", "intuit_twopass", "workday_twopass", "board_from_url",
           "self_improve", "discover_boards", "serve", "build_dashboard",
           "migrate_state", "check_live", "applications", "store", "apply_queue", "apply_pack", "digest", "removals", "candidate",
           "resume_match", "score_matches",
           "fit", "sponsors", "close_stale", "board_probe", "jobactions", "sync", "tailor", "tailor_inbox", "jobs", "tui", "inbox"]


def expected_counts():
    try:
        with open(os.path.join(HERE, "..", "scan-config.json"), encoding="utf-8") as f:
            return json.load(f).get("tunables", {}).get("selftest_expected", {})
    except (OSError, ValueError):
        return {}


def main():
    exp = expected_counts()
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    failed = 0
    for name in SCRIPTS:
        r = subprocess.run([sys.executable, os.path.join(HERE, name + ".py"), "--selftest"],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=180, env=env, cwd=HERE)
        out = (r.stdout + r.stderr).strip().splitlines()
        last = out[-1] if out else "(no output)"
        ok = r.returncode == 0 and "PASSED" in last
        m = re.search(r"all (\d+) checks", last)
        note = ""
        if ok and m and name in exp and int(m.group(1)) != exp[name]:
            note = f"  [config expects {exp[name]}]"
        print(f"{'ok  ' if ok else 'FAIL'} {name:<16} {last}{note}")
        failed += not ok
    print("ALL PASSED" if not failed else f"{failed} FAILED")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
