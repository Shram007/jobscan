#!/usr/bin/env python3
"""Minimal Ollama client for the local screening layer.

Stdlib only (urllib). Deliberately NOT imported by filters.py: filters.py
declares itself network-free so it can run inside the bash sandbox, and that
property is worth keeping. This module is the only place in the pipeline that
opens a socket to a model.

Design rules, in priority order:
  1. Every failure degrades to None. A dead Ollama must never break a scan.
  2. Structured output only. Every task ships a JSON schema and we ask Ollama
     to constrain generation to it, so parsing is not a regex problem.
  3. Responses are cached on disk keyed by (model, task, prompt_version, key).
     Scans are recurring and mostly re-see the same postings.
  4. Temperature 0 everywhere. This is a classifier, not a writer.

Env:
  OLLAMA_HOST    default http://127.0.0.1:11434
  OLLAMA_MODEL   default from llm-config.json

CLI:
  python3 llm_client.py --probe            list models the host has
  python3 llm_client.py --smoke            one round trip through a real model
"""
import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request

DEFAULT_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
DEFAULT_TIMEOUT = 90
HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "llm-cache")


# --------------------------------------------------------------------------
# Transport seam. Tests replace this with a fake so the suite needs no network
# and no Ollama install. Production code never calls urllib directly.
# --------------------------------------------------------------------------
def _http_post(url, payload, timeout):
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_get(url, timeout):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


TRANSPORT = {"post": _http_post, "get": _http_get}


class Stats(object):
    """Per-run counters. The eval harness reports these."""

    def __init__(self):
        self.calls = 0
        self.cache_hits = 0
        self.failures = 0
        self.seconds = 0.0

    def as_dict(self):
        return {"calls": self.calls, "cache_hits": self.cache_hits,
                "failures": self.failures, "seconds": round(self.seconds, 2),
                "avg_seconds": round(self.seconds / self.calls, 2) if self.calls else 0.0}


STATS = Stats()


# --------------------------------------------------------------------------
# Disk cache
# --------------------------------------------------------------------------
def _cache_path(model, task, prompt_version, key):
    raw = "|".join([model or "", task or "", str(prompt_version), key or ""])
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    return os.path.join(CACHE_DIR, task or "misc", digest + ".json")


def cache_get(model, task, prompt_version, key):
    path = _cache_path(model, task, prompt_version, key)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh).get("value")
    except Exception:
        return None


def cache_put(model, task, prompt_version, key, value):
    path = _cache_path(model, task, prompt_version, key)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"model": model, "task": task, "pv": prompt_version,
                       "key": key, "ts": int(time.time()), "value": value},
                      fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------
def probe(host=None, timeout=5):
    """Return the list of model names the host serves, or None if unreachable."""
    host = host or DEFAULT_HOST
    try:
        data = TRANSPORT["get"](host.rstrip("/") + "/api/tags", timeout)
        return [m.get("name") for m in (data.get("models") or [])]
    except Exception:
        return None


def chat_json(system, user, schema, *, model, host=None, timeout=DEFAULT_TIMEOUT,
              task=None, prompt_version=0, cache_key=None, num_ctx=8192,
              use_cache=True):
    """One constrained-JSON round trip.

    Returns the parsed object, or None on any failure (unreachable host, model
    missing, timeout, malformed output). Callers treat None as "no opinion"
    and fall back to the deterministic filter.
    """
    if use_cache and cache_key:
        hit = cache_get(model, task, prompt_version, cache_key)
        if hit is not None:
            STATS.cache_hits += 1
            return hit

    payload = {
        "model": model,
        "stream": False,
        "format": schema,
        "options": {"temperature": 0, "num_ctx": num_ctx},
        "messages": [],
    }
    if system:
        payload["messages"].append({"role": "system", "content": system})
    payload["messages"].append({"role": "user", "content": user})

    url = (host or DEFAULT_HOST).rstrip("/") + "/api/chat"
    started = time.time()
    try:
        data = TRANSPORT["post"](url, payload, timeout)
    except Exception:
        STATS.failures += 1
        STATS.seconds += time.time() - started
        return None
    STATS.calls += 1
    STATS.seconds += time.time() - started

    content = ((data or {}).get("message") or {}).get("content")
    if not content:
        STATS.failures += 1
        return None
    try:
        value = json.loads(content)
    except Exception:
        STATS.failures += 1
        return None

    if use_cache and cache_key:
        cache_put(model, task, prompt_version, cache_key, value)
    return value


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description="Ollama client for the screening layer")
    p.add_argument("--probe", action="store_true", help="list models on the host")
    p.add_argument("--smoke", action="store_true", help="one real round trip")
    p.add_argument("--model", default=os.environ.get("OLLAMA_MODEL", "qwen3-coder"))
    p.add_argument("--host", default=DEFAULT_HOST)
    args = p.parse_args()

    if args.probe:
        models = probe(args.host)
        if models is None:
            print("UNREACHABLE: %s" % args.host)
            print("Start Ollama, or set OLLAMA_HOST.")
            return 1
        print("host %s serves %d model(s):" % (args.host, len(models)))
        for m in models:
            print("  " + str(m))
        return 0

    if args.smoke:
        schema = {"type": "object",
                  "properties": {"ok": {"type": "boolean"},
                                 "level": {"type": "string",
                                           "enum": ["entry", "senior", "unclear"]}},
                  "required": ["ok", "level"]}
        out = chat_json(
            "You classify job titles. Answer with JSON only.",
            "Title: Senior Staff Software Engineer. Is this entry level?",
            schema, model=args.model, host=args.host, use_cache=False)
        if out is None:
            print("SMOKE FAILED: no usable response from %s (%s)" % (args.host, args.model))
            return 1
        print("SMOKE OK: %s" % json.dumps(out))
        print("stats: %s" % json.dumps(STATS.as_dict()))
        return 0

    p.error("pass --probe or --smoke")


if __name__ == "__main__":
    sys.exit(main())
