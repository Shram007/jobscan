#!/usr/bin/env python3
"""Why a role left the dashboard: closed vs genuinely not a fit.

Both are blocked from re-appearing (not-a-fit.json is one blocklist), but they mean
different things. A CLOSED posting says nothing about fit. Only NOT A FIT is a judgement
about the role, so only those entries are usable as a signal about what you do not want.

reason values seen in the page state
  inactive    closed. Set by Check active, or by you marking a posting closed.
  manual      you removed it with the X. A judgement, treated as not a fit.
  not-a-fit   legacy: entries migrated from the old URL-only list, with no reason recorded.
              Reclassified to `inactive` only when the Check-active log verified the URL
              expired; otherwise left as not a fit (unknown).

  python removals.py --selftest
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from filters import normalize_url  # noqa: E402

CLOSED_REASONS = frozenset({"inactive"})
NOTE_LEGACY = "verified expired in the Check-active log"
NOTE_MARKED = "marked closed by you"


def kind(reason):
    """'closed' or 'not_a_fit'."""
    return "closed" if reason in CLOSED_REASONS else "not_a_fit"


def counts(removed):
    out = {"closed": 0, "not_a_fit": 0}
    for r in removed or []:
        out[kind((r or {}).get("reason"))] += 1
    return out


def reclassify_legacy(removed, verdicts):
    """Return (new_list, n_changed). Only legacy `not-a-fit` entries whose URL the
    Check-active log verified as expired become `inactive`. A `manual` removal is your
    explicit decision and is never touched. Input is not mutated."""
    out, changed = [], 0
    for r in removed or []:
        r = dict(r)
        if r.get("reason") == "not-a-fit" and verdicts.get(normalize_url(r.get("url", ""))) == "expired":
            r["reason"] = "inactive"
            r["checkNote"] = NOTE_LEGACY
            r["reclassified"] = True
            changed += 1
        out.append(r)
    return out, changed


def _selftest():
    fails, ran = [], [0]

    def check(name, got, want):
        ran[0] += 1
        if got != want:
            fails.append("%s: got %r want %r" % (name, got, want))

    check("inactive is closed", kind("inactive"), "closed")
    check("manual is not a fit", kind("manual"), "not_a_fit")
    check("legacy is not a fit until verified", kind("not-a-fit"), "not_a_fit")
    check("missing reason is not a fit", kind(None), "not_a_fit")
    check("counts", counts([{"reason": "inactive"}, {"reason": "manual"}, {"reason": "not-a-fit"}, {}]),
          {"closed": 1, "not_a_fit": 3})
    check("counts tolerate empty/None", (counts([]), counts(None)), ({"closed": 0, "not_a_fit": 0},) * 2)

    removed = [{"url": "https://a.co/1", "reason": "not-a-fit", "title": "(removed)"},
               {"url": "https://a.co/2/apply", "reason": "not-a-fit"},
               {"url": "https://a.co/3", "reason": "not-a-fit"},
               {"url": "https://a.co/4", "reason": "manual"},
               {"url": "https://a.co/5", "reason": "inactive"}]
    verdicts = {normalize_url("https://a.co/1"): "expired", normalize_url("https://a.co/2"): "expired",
                normalize_url("https://a.co/3"): "active", normalize_url("https://a.co/4"): "expired"}
    new, n = reclassify_legacy(removed, verdicts)
    check("verified-expired legacy entries become closed", [r["reason"] for r in new], ["inactive", "inactive", "not-a-fit", "manual", "inactive"])
    check("changed count", n, 2)
    check("legacy live-verdict entry left alone", new[2]["reason"], "not-a-fit")
    check("manual removal never reclassified even if expired", new[3]["reason"], "manual")
    check("evidence note recorded", new[0]["checkNote"], NOTE_LEGACY)
    check("apply-suffix url matched via normalization", new[1]["reason"], "inactive")
    check("input not mutated", removed[0]["reason"], "not-a-fit")
    check("idempotent", reclassify_legacy(new, verdicts)[1], 0)
    check("no verdicts changes nothing", reclassify_legacy(removed, {})[1], 0)
    check("empty input", reclassify_legacy(None, verdicts), ([], 0))

    if fails:
        print("SELFTEST FAILED (%d):" % len(fails))
        for f in fails:
            print("  " + f)
        return 1
    print("SELFTEST PASSED (all %d checks)" % ran[0])
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        sys.exit(_selftest())
    print(__doc__)
