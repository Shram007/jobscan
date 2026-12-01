#!/usr/bin/env python3
"""Agreement harness for the local-model screening layer.

Runs the deterministic filters and the Ollama tasks over the same corpus and
reports where they differ. The deterministic filter is the REFERENCE, not
ground truth: it is the tested, invariant-protected component, so "agreement"
means "the model reproduces a rule we already trust". The genuinely useful
output is the disagreement file, which is short enough to read by hand and is
where both the model's errors and the filter's blind spots live.

Do not enable an assist action until you have read that file for its task.

Usage:
  python3 llm_eval.py --model qwen3-coder --limit 100
  python3 llm_eval.py --task yoe_extract --with-text-only --out eval/
  python3 llm_eval.py --model gpt-oss:20b --limit 200 --no-cache
"""
import argparse
import json
import os
import random
import sys
import time

import filters
import llm_client
import llm_screen

HERE = os.path.dirname(os.path.abspath(__file__))
CORPUS = os.path.join(HERE, "tests", "fixtures", "corpus.json")


def load_corpus(path, limit=None, with_text_only=False, seed=7):
    with open(path, "r", encoding="utf-8") as fh:
        jobs = json.load(fh)
    if isinstance(jobs, dict):
        jobs = jobs.get("jobs", [])
    if with_text_only:
        jobs = [j for j in jobs if (j.get("text") or "").strip()]
    if limit and limit < len(jobs):
        random.Random(seed).shuffle(jobs)
        jobs = jobs[:limit]
    return jobs


class Counter2x2(object):
    """Confusion of two binary decisions: reference vs model."""

    def __init__(self, label):
        self.label = label
        self.both_reject = 0
        self.both_keep = 0
        self.det_only = 0      # filter rejects, model does not
        self.model_only = 0    # model rejects, filter does not
        self.no_opinion = 0

    def add(self, det, mod):
        if mod is None:
            self.no_opinion += 1
        elif det and mod:
            self.both_reject += 1
        elif not det and not mod:
            self.both_keep += 1
        elif det and not mod:
            self.det_only += 1
        else:
            self.model_only += 1

    @property
    def scored(self):
        return self.both_reject + self.both_keep + self.det_only + self.model_only

    @property
    def agreement(self):
        return (self.both_reject + self.both_keep) / self.scored if self.scored else 0.0

    def lines(self):
        n = self.scored
        return [
            "%s  (n=%d scored, %d no-opinion)" % (self.label, n, self.no_opinion),
            "  agreement            %.1f%%" % (100 * self.agreement),
            "  both reject          %d" % self.both_reject,
            "  both keep            %d" % self.both_keep,
            "  filter rejects only  %d   <- model would have let these through" % self.det_only,
            "  model rejects only   %d   <- model would have dropped these" % self.model_only,
        ]


def eval_title(jobs, cfg, use_cache, diffs):
    c = Counter2x2("title_class vs title_reject")
    for j in jobs:
        det = filters.title_reject(j.get("title")) is not None
        res = llm_screen.run_task(j, "title_class", cfg, use_cache=use_cache)
        mod = None
        if res:
            mod = (res.get("level") in ("senior", "lead_plus")
                   or not res.get("is_software_role"))
        c.add(det, mod)
        if res is not None and det != mod:
            diffs.append({"task": "title_class", "title": j.get("title"),
                          "company": j.get("company"), "url": j.get("url"),
                          "filter_rejects": det, "model_rejects": mod, "model": res})
    return c


def eval_yoe(jobs, cfg, use_cache, diffs):
    exact = near = 0
    det_null_model_found = model_null_det_found = 0
    scored = no_opinion = 0
    for j in jobs:
        det = filters.extract_yoe(j.get("text") or "")
        res = llm_screen.run_task(j, "yoe_extract", cfg, use_cache=use_cache)
        if res is None:
            no_opinion += 1
            continue
        scored += 1
        mod = res.get("min_years") if res.get("scope") == "minimum" else None
        if det == mod:
            exact += 1
            continue
        if isinstance(det, int) and isinstance(mod, int) and abs(det - mod) <= 1:
            near += 1
        elif det is None and isinstance(mod, int):
            det_null_model_found += 1
        elif mod is None and isinstance(det, int):
            model_null_det_found += 1
        diffs.append({"task": "yoe_extract", "title": j.get("title"),
                      "company": j.get("company"), "url": j.get("url"),
                      "filter_yoe": det, "model_yoe": mod,
                      "scope": res.get("scope"), "evidence": res.get("evidence")})
    return {
        "label": "yoe_extract vs extract_yoe",
        "lines": [
            "yoe_extract vs extract_yoe  (n=%d scored, %d no-opinion)" % (scored, no_opinion),
            "  exact match          %d  (%.1f%%)" % (exact, 100 * exact / scored if scored else 0),
            "  within 1 year        %d" % near,
            "  filter found none, model found a number   %d   <- candidate coverage gain" % det_null_model_found,
            "  filter found one, model found none        %d   <- model misses" % model_null_det_found,
        ]}


def eval_degree(jobs, cfg, use_cache, diffs):
    c = Counter2x2("degree_req vs ncg_gate")
    unverified_resolved = 0
    for j in jobs:
        det_ok, det_note = filters.ncg_gate(j.get("title"), j.get("text"))
        res = llm_screen.run_task(j, "degree_req", cfg, use_cache=use_cache)
        mod = None
        if res:
            mod_ok = (res.get("masters_holder_eligible")
                      and not res.get("current_students_only"))
            mod = not mod_ok
            if det_note == "degree requirement unverified" and res.get("min_degree") != "unstated":
                unverified_resolved += 1
        c.add(not det_ok, mod)
        if res is not None and (not det_ok) != mod:
            diffs.append({"task": "degree_req", "title": j.get("title"),
                          "company": j.get("company"), "url": j.get("url"),
                          "filter_ok": det_ok, "filter_note": det_note,
                          "model": res})
    lines = c.lines()
    lines.append("  'degree requirement unverified' resolved by model  %d" % unverified_resolved)
    return c, lines


def eval_sponsorship(jobs, cfg, use_cache, diffs):
    c = Counter2x2("sponsorship vs work_auth_reject")
    for j in jobs:
        det = filters.work_auth_reject(j) is not None
        res = llm_screen.run_task(j, "sponsorship", cfg, use_cache=use_cache)
        mod = None
        if res:
            mod = res.get("status") in ("not_offered", "citizenship_required",
                                        "clearance_required")
        c.add(det, mod)
        if res is not None and det != mod:
            diffs.append({"task": "sponsorship", "title": j.get("title"),
                          "company": j.get("company"), "url": j.get("url"),
                          "filter_rejects": det, "model_status": res.get("status"),
                          "evidence": res.get("evidence")})
    return c


def main():
    p = argparse.ArgumentParser(description="Local-model vs deterministic-filter agreement")
    p.add_argument("--corpus", default=CORPUS)
    p.add_argument("--model", help="override llm-config.json model")
    p.add_argument("--host")
    p.add_argument("--limit", type=int, help="sample this many postings")
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--task", action="append",
                   choices=["title_class", "yoe_extract", "degree_req", "sponsorship"],
                   help="repeatable; default is all four")
    p.add_argument("--with-text-only", action="store_true",
                   help="restrict to postings that carry description text")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--out", default=os.path.join(HERE, "eval"),
                   help="directory for report.txt and disagreements.json")
    args = p.parse_args()

    cfg = llm_screen.load_config()
    if args.model:
        cfg["model"] = args.model
    if args.host:
        cfg["host"] = args.host

    models = llm_client.probe(cfg["host"])
    if models is None:
        print("Ollama unreachable at %s." % cfg["host"])
        print("Start Ollama on this machine, or point OLLAMA_HOST at it, then rerun.")
        return 2
    if cfg["model"] not in models and cfg["model"].split(":")[0] not in [m.split(":")[0] for m in models]:
        print("WARNING: %r is not in the host's model list: %s" % (cfg["model"], models))

    tasks = args.task or ["title_class", "yoe_extract", "degree_req", "sponsorship"]
    text_only = args.with_text_only or (tasks != ["title_class"] and "title_class" not in tasks)
    jobs = load_corpus(args.corpus, args.limit, text_only, args.seed)
    use_cache = not args.no_cache

    print("model=%s host=%s | %d posting(s) | tasks: %s"
          % (cfg["model"], cfg["host"], len(jobs), ", ".join(tasks)))
    started = time.time()
    diffs = []
    sections = []

    if "title_class" in tasks:
        sections.append(eval_title(jobs, cfg, use_cache, diffs).lines())
    if "yoe_extract" in tasks:
        with_text = [j for j in jobs if (j.get("text") or "").strip()]
        sections.append(eval_yoe(with_text, cfg, use_cache, diffs)["lines"])
    if "degree_req" in tasks:
        with_text = [j for j in jobs if (j.get("text") or "").strip()]
        _c, lines = eval_degree(with_text, cfg, use_cache, diffs)
        sections.append(lines)
    if "sponsorship" in tasks:
        with_text = [j for j in jobs if (j.get("text") or "").strip()]
        sections.append(eval_sponsorship(with_text, cfg, use_cache, diffs).lines())

    elapsed = time.time() - started
    stats = llm_client.STATS.as_dict()

    out = []
    out.append("LOCAL MODEL AGREEMENT REPORT")
    out.append("model      %s" % cfg["model"])
    out.append("corpus     %s (%d postings)" % (os.path.basename(args.corpus), len(jobs)))
    out.append("wall clock %.1fs   calls %d   cache hits %d   failures %d   avg %.2fs/call"
               % (elapsed, stats["calls"], stats["cache_hits"], stats["failures"],
                  stats["avg_seconds"]))
    out.append("")
    out.append("The deterministic filter is the reference, not ground truth.")
    out.append("Read disagreements.json before enabling any assist action.")
    out.append("")
    for lines in sections:
        out.extend(lines)
        out.append("")
    out.append("disagreements written: %d" % len(diffs))
    report = "\n".join(out)
    print("")
    print(report)

    try:
        os.makedirs(args.out, exist_ok=True)
        with open(os.path.join(args.out, "report.txt"), "w", encoding="utf-8") as fh:
            fh.write(report + "\n")
        with open(os.path.join(args.out, "disagreements.json"), "w", encoding="utf-8") as fh:
            json.dump(diffs, fh, indent=2, ensure_ascii=False)
        print("\nwrote %s/report.txt and %s/disagreements.json" % (args.out, args.out))
    except Exception as exc:
        print("could not write report: %s" % exc, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
