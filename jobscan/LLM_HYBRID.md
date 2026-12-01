# Local-model hybrid layer

A local Ollama model handles the high-volume, mechanical passes over job
postings. Claude keeps the judgment work: tailoring, cover letters, ambiguous
calls. This directory holds the scaffold, not a decision to switch anything on.

## Why this shape

`filters.py` is the tested, invariant-protected core of the scan and it stays
network-free so it can run in the bash sandbox. Nothing here modifies it. The
layer wraps it. Delete these four files and the pipeline behaves exactly as it
does today.

| file | role |
|---|---|
| `llm_client.py` | Ollama transport. Stdlib urllib, disk cache, degrades to None on any failure. |
| `llm_screen.py` | Task registry and the off / shadow / assist modes. |
| `llm_eval.py` | Agreement harness against `tests/fixtures/corpus.json`. |
| `llm-config.json` | Config. Ships with mode `off` and every assist action disabled. |

## The safety contract

Two rules are structural, enforced in code, not configurable:

1. The model may never overturn a reject at `excluded`, `dedup` or `work-auth`.
   Those are the invariants `tests/test_filters.py` protects and
   `self_improve.py` is forbidden from loosening.
2. The model may never turn any reject into a keep. It can tighten, annotate,
   or abstain.

Tightening is the riskier direction in practice: a wrongly dropped posting is
one you never see, whereas a wrongly kept one is a visible dashboard row. So
every tightening action defaults to off, acts only where the deterministic rule
found no signal at all, and writes its evidence to `llm-actions.jsonl`.

## Modes

- **off** (default) Passthrough. No model call at all.
- **shadow** Both run. The deterministic verdict is always what gets returned.
  Disagreements append to `llm-shadow.jsonl`. Zero behaviour change, which is
  what makes it safe to leave on for a few scans.
- **assist** As shadow, plus the individually enabled `assist_actions` may
  tighten an outcome.

## Tasks

| task | applies to | replaces / augments |
|---|---|---|
| `title_class` | every posting | `title_reject` (level and function) |
| `yoe_extract` | postings with text | `extract_yoe`, which is regex-scoped and brittle |
| `degree_req` | postings with text | `ncg_gate`, especially "degree requirement unverified" |
| `sponsorship` | postings with text | `work_auth_reject`. Shadow only by policy: protected stage. |
| `jd_digest` | postings with text | nothing. Pure enrichment, and the real token saving. |

`jd_digest` is the pass with no decision risk and the clearest payoff: a
downstream Claude phase reads a two-sentence digest and six skill phrases
instead of a 1.6kB description. Turn it on first.

## Bring-up order

```
# 1. Is Ollama reachable and does it have a model
python3 llm_client.py --probe
python3 llm_client.py --smoke --model qwen3-coder

# 2. Measure before trusting anything. Start small.
python3 llm_eval.py --model qwen3-coder --limit 60 --with-text-only

# 3. Read the disagreements by hand. This is the actual work.
#    eval/disagreements.json

# 4. If it looks sane, widen
python3 llm_eval.py --model qwen3-coder --with-text-only

# 5. Set mode to "shadow" in llm-config.json and run a few real scans.
#    Read llm-shadow.jsonl.

# 6. Only then consider one assist action, one at a time.
```

The corpus is 1556 postings, 279 of which carry description text. The text
tasks are scored on those 279; `title_class` is scored on all 1556.

## Reading the eval

The deterministic filter is the **reference, not ground truth**. Agreement of
100% would mean the model adds nothing. The interesting cells are:

- *filter rejects only*: the model would have let these through. Model errors,
  mostly.
- *model rejects only*: the model would have dropped these. Check every one.
  This cell is where a wrongly dropped job comes from.
- *filter found none, model found a number* (YOE): candidate coverage gain,
  and the case `reject_on_yoe` exists to serve.

## Model notes

Ollama's ExcludedCo-compatible endpoint has no prompt caching, so the disk cache
in `llm_client.py` is doing that job instead. It is keyed by model, task,
prompt version and normalized URL, so re-scans of the same posting are free.
Bump a task's `prompt_version` when you change its prompt or schema, otherwise
you will read stale answers.

Start with `qwen3-coder` or `gpt-oss:20b` locally. If agreement is poor on the
text tasks, try a cloud model (`glm-4.7:cloud`) before concluding the approach
does not work: it separates "small model" from "bad prompt".
