#!/usr/bin/env python3
"""Hybrid screening layer: local Ollama model alongside the canonical filters.

filters.py stays the single source of truth and is NOT modified by this file.
Everything here wraps it. If this module is deleted, the pipeline behaves
exactly as it does today.

Three modes, set in llm-config.json:

  off      Passthrough. filters.screen() verdict returned unchanged, no model
           call at all. This is the default and the safe resting state.

  shadow   Run the deterministic screen AND the enabled model tasks. Return the
           DETERMINISTIC verdict every time. Disagreements are appended to
           llm-shadow.jsonl for adjudication. Zero behaviour change, which is
           what makes it safe to leave running for a few scans.

  assist   As shadow, plus the individually enabled actions in
           config["assist_actions"] may change an outcome. Every action taken is
           written to llm-actions.jsonl with the model's evidence string, so a
           dropped posting is auditable rather than invisible.

Two rules are structural, not configurable:

  1. The model may never overturn a reject at stages "excluded", "dedup" or
     "work-auth". Those are the invariants tests/test_filters.py protects and
     self_improve.py is forbidden from loosening. A local 20B model does not
     get a vote on them.
  2. The model may never turn any reject into a keep. It can tighten, annotate
     or abstain. Loosening is what would quietly undo a tested rule.

Tightening is the riskier direction in practice (a wrongly dropped posting is
one the candidate never sees), which is why every tightening action defaults to off and
logs its evidence when enabled.

CLI:
  python3 llm_screen.py --in jobs.json --after 2026-08-07 --out kept.json
  python3 llm_screen.py --digest jobs.json --out digests.json
"""
import argparse
import json
import os
import sys
import time

import filters
from filters import MAX_YOE, normalize_url
import llm_client

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "llm-config.json")

PROTECTED_STAGES = ("excluded", "dedup", "work-auth")

DEFAULT_CONFIG = {
    "mode": "off",
    "model": "qwen3-coder",
    "host": "http://127.0.0.1:11434",
    "timeout_seconds": 90,
    "num_ctx": 8192,
    "max_text_chars": 6000,
    "tasks": {
        "title_class": True,
        "yoe_extract": True,
        "degree_req": True,
        "sponsorship": True,
        "jd_digest": False,
    },
    "assist_actions": {
        "reject_on_yoe": False,
        "reject_on_degree": False,
    },
    "shadow_log": "llm-shadow.jsonl",
    "action_log": "llm-actions.jsonl",
}


def load_config(path=None):
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(path or CONFIG_PATH, "r", encoding="utf-8") as fh:
            user = json.load(fh)
        for k, v in user.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                merged = dict(cfg[k])
                merged.update(v)
                cfg[k] = merged
            else:
                cfg[k] = v
    except Exception:
        pass
    cfg["model"] = os.environ.get("OLLAMA_MODEL", cfg["model"])
    cfg["host"] = os.environ.get("OLLAMA_HOST", cfg["host"])
    cfg["mode"] = os.environ.get("JOBSCAN_LLM_MODE", cfg["mode"])
    return cfg


# --------------------------------------------------------------------------
# Text budgeting. Send the model the part of the JD that actually decides the
# question, not 8kB of benefits boilerplate.
# --------------------------------------------------------------------------
def focus_text(text, limit):
    text = (text or "").strip()
    if not text:
        return ""
    try:
        scoped = filters._min_quals_scope(text)
        if scoped and len(scoped) > 120:
            text = scoped
    except Exception:
        pass
    if len(text) <= limit:
        return text
    head = int(limit * 0.7)
    return text[:head] + "\n[...]\n" + text[-(limit - head):]


# --------------------------------------------------------------------------
# Task registry
# --------------------------------------------------------------------------
class Task(object):
    def __init__(self, name, prompt_version, system, schema, applies, build_user,
                 cache_key, reference):
        self.name = name
        self.prompt_version = prompt_version
        self.system = system
        self.schema = schema
        self.applies = applies
        self.build_user = build_user
        self.cache_key = cache_key
        self.reference = reference


_SYS = ("You screen job postings for an entry-level software engineer. "
        "Answer only from the text given. If the text does not state something, "
        "say so with the 'unstated' or null option rather than guessing. "
        "Respond with JSON only.")

_has_text = lambda j: bool((j.get("text") or "").strip())

TASKS = {}

TASKS["title_class"] = Task(
    name="title_class",
    prompt_version=1,
    system=_SYS,
    schema={"type": "object", "properties": {
        "level": {"type": "string",
                  "enum": ["intern", "new_grad", "entry", "mid", "senior", "lead_plus", "unclear"]},
        "is_software_role": {"type": "boolean"},
        "function": {"type": "string",
                     "enum": ["engineering", "research", "data", "product", "design",
                              "sales", "recruiting", "other"]},
    }, "required": ["level", "is_software_role", "function"]},
    applies=lambda j: bool(j.get("title")),
    build_user=lambda j, cfg: "Job title: %s\nCompany: %s" % (
        j.get("title"), j.get("company") or "unknown"),
    cache_key=lambda j: (j.get("title") or "").lower().strip(),
    reference=lambda j: {"det_reject": filters.title_reject(j.get("title"))},
)

TASKS["yoe_extract"] = Task(
    name="yoe_extract",
    prompt_version=1,
    system=_SYS,
    schema={"type": "object", "properties": {
        "min_years": {"type": ["integer", "null"]},
        "scope": {"type": "string", "enum": ["minimum", "preferred", "unstated"]},
        "evidence": {"type": "string"},
    }, "required": ["min_years", "scope", "evidence"]},
    applies=_has_text,
    build_user=lambda j, cfg: (
        "Read the requirements below and report the MINIMUM years of professional "
        "experience required. Ignore anything listed as preferred, nice to have, or "
        "a plus. If several minimums are given as alternatives, report the lowest. "
        "If no minimum is stated, use null and scope 'unstated'. Quote the sentence "
        "you used as evidence.\n\n%s" % focus_text(j.get("text"), cfg["max_text_chars"])),
    cache_key=lambda j: normalize_url(j.get("url")) or (j.get("title") or ""),
    reference=lambda j: {"det_yoe": filters.extract_yoe(j.get("text") or "")},
)

TASKS["degree_req"] = Task(
    name="degree_req",
    prompt_version=1,
    system=_SYS,
    schema={"type": "object", "properties": {
        "min_degree": {"type": "string",
                       "enum": ["none", "associate", "bachelors", "masters", "phd", "unstated"]},
        "masters_holder_eligible": {"type": "boolean"},
        "current_students_only": {"type": "boolean"},
        "evidence": {"type": "string"},
    }, "required": ["min_degree", "masters_holder_eligible", "current_students_only", "evidence"]},
    applies=_has_text,
    build_user=lambda j, cfg: (
        "The candidate holds a completed Master's in Computer Science (graduated "
        "May 2025). From the text below: what is the MINIMUM degree required, is a "
        "completed Master's holder eligible to apply, and is the posting restricted "
        "to students currently enrolled or graduating in a future term? Quote your "
        "evidence.\n\nTitle: %s\n\n%s" % (
            j.get("title"), focus_text(j.get("text"), cfg["max_text_chars"]))),
    cache_key=lambda j: normalize_url(j.get("url")) or (j.get("title") or ""),
    reference=lambda j: {"det_ncg": filters.ncg_gate(j.get("title"), j.get("text"))},
)

TASKS["sponsorship"] = Task(
    name="sponsorship",
    prompt_version=1,
    system=_SYS,
    schema={"type": "object", "properties": {
        "status": {"type": "string",
                   "enum": ["offered", "not_offered", "citizenship_required",
                            "clearance_required", "unstated"]},
        "evidence": {"type": "string"},
    }, "required": ["status", "evidence"]},
    applies=_has_text,
    build_user=lambda j, cfg: (
        "Does the posting below state anything about visa sponsorship, US "
        "citizenship, or a security clearance? Report only what the text says. "
        "Quote your evidence.\n\n%s" % focus_text(j.get("text"), cfg["max_text_chars"])),
    cache_key=lambda j: normalize_url(j.get("url")) or (j.get("title") or ""),
    reference=lambda j: {"det_workauth": filters.work_auth_reject(j)},
)

TASKS["jd_digest"] = Task(
    name="jd_digest",
    prompt_version=1,
    system=_SYS,
    schema={"type": "object", "properties": {
        "summary": {"type": "string"},
        "required_skills": {"type": "array", "items": {"type": "string"}, "maxItems": 6},
        "nice_to_have": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
        "team_or_product": {"type": "string"},
    }, "required": ["summary", "required_skills", "nice_to_have", "team_or_product"]},
    applies=_has_text,
    build_user=lambda j, cfg: (
        "Summarise this posting in at most two sentences, then list the required "
        "skills and the nice-to-haves as short noun phrases, and name the team or "
        "product if stated.\n\nTitle: %s at %s\n\n%s" % (
            j.get("title"), j.get("company"),
            focus_text(j.get("text"), cfg["max_text_chars"]))),
    cache_key=lambda j: normalize_url(j.get("url")) or (j.get("title") or ""),
    reference=lambda j: {},
)


def run_task(job, task_name, cfg, use_cache=True):
    """Run one task. Returns the parsed object or None (no opinion)."""
    task = TASKS.get(task_name)
    if task is None or not task.applies(job):
        return None
    return llm_client.chat_json(
        task.system, task.build_user(job, cfg), task.schema,
        model=cfg["model"], host=cfg["host"], timeout=cfg["timeout_seconds"],
        task=task.name, prompt_version=task.prompt_version,
        cache_key=task.cache_key(job), num_ctx=cfg["num_ctx"], use_cache=use_cache)


def run_enabled_tasks(job, cfg, use_cache=True):
    out = {}
    for name, on in (cfg.get("tasks") or {}).items():
        if not on:
            continue
        res = run_task(job, name, cfg, use_cache=use_cache)
        if res is not None:
            out[name] = res
    return out


# --------------------------------------------------------------------------
# Assist actions. Each returns a (reason, evidence) tuple to TIGHTEN, or None.
# None of them can loosen: screen_hybrid never converts a reject into a keep.
# --------------------------------------------------------------------------
def _action_reject_on_yoe(job, verdict, llm):
    res = llm.get("yoe_extract")
    if not res or res.get("scope") != "minimum":
        return None
    years = res.get("min_years")
    if not isinstance(years, int) or years <= MAX_YOE:
        return None
    # Only act where the deterministic extractor found nothing. If it found a
    # number, it wins; that path is already tested.
    if filters.extract_yoe(job.get("text") or "") is not None:
        return None
    return ("seniority: %d YOE stated (max %d), model read" % (years, MAX_YOE),
            res.get("evidence") or "")


def _action_reject_on_degree(job, verdict, llm):
    res = llm.get("degree_req")
    if not res:
        return None
    if res.get("min_degree") == "phd" and not res.get("masters_holder_eligible"):
        return ("ncg-gate: PhD required, model read", res.get("evidence") or "")
    if res.get("current_students_only"):
        return ("ncg-gate: restricted to currently enrolled students, model read",
                res.get("evidence") or "")
    return None


ASSIST_ACTIONS = {
    "reject_on_yoe": (_action_reject_on_yoe, "seniority"),
    "reject_on_degree": (_action_reject_on_degree, "ncg-gate"),
}


def _append_jsonl(path, row):
    if not path:
        return
    try:
        full = path if os.path.isabs(path) else os.path.join(HERE, path)
        with open(full, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def disagreements(job, verdict, llm):
    """Where the model and the deterministic filter tell different stories."""
    out = []
    tc = llm.get("title_class")
    if tc:
        det_rejected = filters.title_reject(job.get("title")) is not None
        model_senior = tc.get("level") in ("senior", "lead_plus")
        model_nonsw = not tc.get("is_software_role")
        model_rejects = model_senior or model_nonsw
        if det_rejected != model_rejects:
            out.append({"task": "title_class", "det_reject": det_rejected,
                        "model_reject": model_rejects, "model": tc})
    ye = llm.get("yoe_extract")
    if ye:
        det = filters.extract_yoe(job.get("text") or "")
        mod = ye.get("min_years") if ye.get("scope") == "minimum" else None
        if det != mod:
            out.append({"task": "yoe_extract", "det_yoe": det, "model_yoe": mod,
                        "evidence": ye.get("evidence")})
    dg = llm.get("degree_req")
    if dg:
        det_ok, det_note = filters.ncg_gate(job.get("title"), job.get("text"))
        mod_ok = dg.get("masters_holder_eligible") and not dg.get("current_students_only")
        if det_ok != mod_ok:
            out.append({"task": "degree_req", "det_ok": det_ok, "det_note": det_note,
                        "model_ok": mod_ok, "model": dg})
    sp = llm.get("sponsorship")
    if sp:
        det = filters.work_auth_reject(job)
        mod = sp.get("status") in ("not_offered", "citizenship_required", "clearance_required")
        if (det is not None) != mod:
            out.append({"task": "sponsorship", "det_reject": det, "model_status": sp.get("status"),
                        "evidence": sp.get("evidence")})
    return out


def screen_hybrid(job, after_date=None, seen=None, cfg=None, use_cache=True):
    """filters.screen() plus the local model, per the configured mode.

    Returns the same verdict dict shape with two extra keys:
      llm      the raw per-task model output (may be {})
      llmNote  a short string when assist mode changed the outcome
    """
    cfg = cfg or load_config()
    verdict = filters.screen(job, after_date, seen, strict_seniority=False)
    verdict = dict(verdict)
    verdict["llm"] = {}
    verdict["llmNote"] = ""

    mode = (cfg.get("mode") or "off").lower()
    if mode == "off":
        return verdict

    # Never spend a model call on a posting the cheap deterministic rules
    # already rejected at a protected stage. Those are final and the model has
    # no vote, so calling it would be pure cost.
    if not verdict["keep"] and verdict["stage"] in PROTECTED_STAGES:
        return verdict

    llm = run_enabled_tasks(job, cfg, use_cache=use_cache)
    verdict["llm"] = llm
    if not llm:
        return verdict

    diffs = disagreements(job, verdict, llm)
    if diffs:
        _append_jsonl(cfg.get("shadow_log"), {
            "ts": int(time.time()), "mode": mode, "model": cfg["model"],
            "title": job.get("title"), "company": job.get("company"),
            "url": job.get("url"), "det_stage": verdict["stage"],
            "det_keep": verdict["keep"], "diffs": diffs})

    if mode != "assist" or not verdict["keep"]:
        # shadow, or already a reject: the model never loosens.
        return verdict

    for action_name, enabled in (cfg.get("assist_actions") or {}).items():
        if not enabled or action_name not in ASSIST_ACTIONS:
            continue
        fn, stage = ASSIST_ACTIONS[action_name]
        hit = fn(job, verdict, llm)
        if not hit:
            continue
        reason, evidence = hit
        verdict["keep"] = False
        verdict["reason"] = reason
        verdict["stage"] = stage + " (llm)"
        verdict["llmNote"] = "%s: %s" % (action_name, evidence[:300])
        _append_jsonl(cfg.get("action_log"), {
            "ts": int(time.time()), "action": action_name, "model": cfg["model"],
            "title": job.get("title"), "company": job.get("company"),
            "url": job.get("url"), "reason": reason, "evidence": evidence})
        break

    return verdict


def digest_jobs(jobs, cfg=None, use_cache=True):
    """Attach jd_digest output to each posting. Enrichment only, no decisions.

    This is the token-saving pass: a Claude phase downstream reads the digest
    instead of the full description.
    """
    cfg = cfg or load_config()
    out = []
    for j in jobs:
        d = run_task(j, "jd_digest", cfg, use_cache=use_cache)
        row = dict(j)
        if d:
            row["digest"] = d
            row.pop("text", None)
        out.append(row)
    return out


def main():
    p = argparse.ArgumentParser(description="Hybrid local-model + deterministic screening")
    p.add_argument("--in", dest="infile", help="input JSON array of job records")
    p.add_argument("--after", help="afterDate YYYY-MM-DD")
    p.add_argument("--seen", help="path to seen-urls.txt")
    p.add_argument("--out", help="write output JSON here")
    p.add_argument("--digest", metavar="FILE", help="run jd_digest over FILE instead of screening")
    p.add_argument("--mode", help="override config mode: off, shadow, assist")
    p.add_argument("--dup-cap", type=int, default=3,
                   help="max postings sharing one (company, title) pair")
    p.add_argument("--no-cache", action="store_true")
    args = p.parse_args()

    cfg = load_config()
    if args.mode:
        cfg["mode"] = args.mode

    if args.digest:
        with open(args.digest, "r", encoding="utf-8") as fh:
            jobs = json.load(fh)
        if isinstance(jobs, dict):
            jobs = jobs.get("jobs", [])
        out = digest_jobs(jobs, cfg, use_cache=not args.no_cache)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as fh:
                json.dump(out, fh, indent=2, ensure_ascii=False)
        print("digested %d posting(s) | %s" % (len(out), json.dumps(llm_client.STATS.as_dict())))
        return 0

    if not args.infile:
        p.error("--in or --digest is required")
    with open(args.infile, "r", encoding="utf-8") as fh:
        jobs = json.load(fh)
    if isinstance(jobs, dict):
        jobs = jobs.get("jobs", [])
    seen = filters.load_seen(args.seen) if args.seen else None

    kept, changed = [], 0
    for j in jobs:
        v = screen_hybrid(j, args.after, seen, cfg)
        if v["keep"]:
            row = dict(j)
            row["referral"] = v["referral"]
            row.setdefault("match", filters.match_grade(j.get("title")))
            if v["flags"]:
                row["flags"] = v["flags"]
            if v["llm"]:
                row["llm"] = v["llm"]
            kept.append(row)
        elif v["llmNote"]:
            changed += 1

    # Same post-processing as filters.py's CLI, so this stays a drop-in.
    kept = filters.apply_referral_cap(kept)
    kept, dup_dropped = filters.cap_duplicate_titles(kept, args.dup_cap)
    for j in kept:
        j.pop("text", None)
        j.pop("qualifications", None)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(kept, fh, indent=2, ensure_ascii=False)
    print("mode=%s model=%s | scanned %d | kept %d | model-driven rejects %d"
          % (cfg["mode"], cfg["model"], len(jobs), len(kept), changed))
    print("stats: %s" % json.dumps(llm_client.STATS.as_dict()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
