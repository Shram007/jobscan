"""Tests for the local-model screening layer.

Runs with no network and no Ollama install: llm_client.TRANSPORT is replaced
with a fake. What these lock down is the safety contract, not model quality:

  * mode "off" is a byte-identical passthrough
  * mode "shadow" never changes a verdict, however wrong the model is
  * the model can never loosen a reject, and never gets a vote at all on the
    protected stages (excluded, dedup, work-auth)
  * a dead Ollama degrades to the deterministic result instead of raising

    pytest tests/test_llm_screen.py -q
"""
import json
import pytest

import filters
import llm_client
import llm_screen


def job(**kw):
    base = {"title": "Software Engineer", "company": "Acme",
            "location": "San Francisco, CA",
            "url": "https://boards.greenhouse.io/acme/jobs/1",
            "text": "", "postedDate": "2026-08-01"}
    base.update(kw)
    return base


class FakeTransport(object):
    """Returns a canned object for every task, and counts round trips."""

    def __init__(self, responses=None, fail=False):
        self.responses = responses or {}
        self.calls = []
        self.fail = fail

    def post(self, url, payload, timeout):
        self.calls.append(payload)
        if self.fail:
            raise IOError("connection refused")
        # Pick the canned response by the schema's property set, which is what
        # distinguishes the tasks from the transport's point of view.
        props = set((payload.get("format") or {}).get("properties", {}).keys())
        for body in self.responses.values():
            if set(body.keys()) <= props:
                return {"message": {"content": json.dumps(body)}}
        return {"message": {"content": "{}"}}

    def get(self, url, timeout):
        return {"models": [{"name": "qwen3-coder"}]}


@pytest.fixture
def wired(monkeypatch, tmp_path):
    """Install a fake transport and an isolated cache dir."""
    monkeypatch.setattr(llm_client, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(llm_client, "STATS", llm_client.Stats())

    def install(responses=None, fail=False):
        fake = FakeTransport(responses, fail)
        monkeypatch.setattr(llm_client, "TRANSPORT", {"post": fake.post, "get": fake.get})
        return fake
    return install


def cfg(mode="shadow", tmp_path=None, **over):
    c = dict(llm_screen.DEFAULT_CONFIG)
    c["mode"] = mode
    c["tasks"] = dict(c["tasks"])
    c["assist_actions"] = dict(c["assist_actions"])
    c["shadow_log"] = str(tmp_path / "shadow.jsonl") if tmp_path else None
    c["action_log"] = str(tmp_path / "actions.jsonl") if tmp_path else None
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(c.get(k), dict):
            c[k].update(v)
        else:
            c[k] = v
    return c


SENIOR_SAYS_ENTRY = {
    "title_class": {"level": "new_grad", "is_software_role": True, "function": "engineering"},
}
MODEL_SAYS_SPONSORED = {
    "sponsorship": {"status": "offered", "evidence": "We sponsor visas."},
}


# ------------------------------------------------------------------ mode: off
class TestOffMode:
    def test_off_is_passthrough(self, wired, tmp_path):
        wired(SENIOR_SAYS_ENTRY)
        j = job(title="Senior Software Engineer")
        base = filters.screen(j, "2026-01-01", None)
        got = llm_screen.screen_hybrid(j, "2026-01-01", None, cfg("off", tmp_path))
        for k in ("keep", "reason", "stage", "flags", "referral"):
            assert got[k] == base[k]

    def test_off_makes_no_model_calls(self, wired, tmp_path):
        fake = wired(SENIOR_SAYS_ENTRY)
        llm_screen.screen_hybrid(job(), "2026-01-01", None, cfg("off", tmp_path))
        assert fake.calls == []


# --------------------------------------------------------------- mode: shadow
class TestShadowMode:
    def test_shadow_never_changes_the_verdict(self, wired, tmp_path):
        wired(SENIOR_SAYS_ENTRY)
        j = job(title="Senior Software Engineer")
        base = filters.screen(j, "2026-01-01", None)
        got = llm_screen.screen_hybrid(j, "2026-01-01", None, cfg("shadow", tmp_path))
        assert got["keep"] == base["keep"] is False
        assert got["stage"] == base["stage"]
        assert got["reason"] == base["reason"]

    def test_shadow_logs_the_disagreement(self, wired, tmp_path):
        wired(SENIOR_SAYS_ENTRY)
        llm_screen.screen_hybrid(job(title="Staff Software Engineer"),
                                 "2026-01-01", None, cfg("shadow", tmp_path))
        log = tmp_path / "shadow.jsonl"
        assert log.exists()
        row = json.loads(log.read_text().strip().splitlines()[0])
        assert row["det_keep"] is False
        assert any(d["task"] == "title_class" for d in row["diffs"])


# --------------------------------------------------- structural safety rules
class TestCannotLoosen:
    def test_model_cannot_rescue_a_work_auth_reject(self, wired, tmp_path):
        wired(MODEL_SAYS_SPONSORED)
        j = job(text="U.S. citizenship is required for this position.")
        assert filters.work_auth_reject(j) is not None
        got = llm_screen.screen_hybrid(
            j, "2026-01-01", None,
            cfg("assist", tmp_path, assist_actions={"reject_on_yoe": True,
                                                    "reject_on_degree": True}))
        assert got["keep"] is False
        assert got["stage"] == "work-auth"

    def test_protected_stage_spends_no_model_call(self, wired, tmp_path):
        fake = wired(MODEL_SAYS_SPONSORED)
        j = job(company="ExcludedCo",
                url="https://job-boards.greenhouse.io/excludedco/jobs/1")
        got = llm_screen.screen_hybrid(j, "2026-01-01", None, cfg("assist", tmp_path))
        assert got["stage"] == "excluded"
        assert fake.calls == []

    def test_model_cannot_flip_any_reject_to_keep(self, wired, tmp_path):
        wired(SENIOR_SAYS_ENTRY)
        j = job(title="Principal Engineer")
        got = llm_screen.screen_hybrid(j, "2026-01-01", None, cfg("assist", tmp_path))
        assert got["keep"] is False


# --------------------------------------------------------------- mode: assist
class TestAssistTightening:
    def test_disabled_action_does_nothing(self, wired, tmp_path):
        wired({"yoe_extract": {"min_years": 9, "scope": "minimum",
                               "evidence": "nine years required"}})
        j = job(text="You will need nine years of professional experience.")
        assert filters.extract_yoe(j["text"]) is None
        got = llm_screen.screen_hybrid(j, "2026-01-01", None, cfg("assist", tmp_path))
        assert got["keep"] is True

    def test_enabled_action_tightens_and_logs_evidence(self, wired, tmp_path):
        wired({"yoe_extract": {"min_years": 9, "scope": "minimum",
                               "evidence": "nine years required"}})
        j = job(text="You will need nine years of professional experience.")
        got = llm_screen.screen_hybrid(
            j, "2026-01-01", None,
            cfg("assist", tmp_path, assist_actions={"reject_on_yoe": True}))
        assert got["keep"] is False
        assert got["stage"] == "seniority (llm)"
        assert "nine years" in got["llmNote"]
        row = json.loads((tmp_path / "actions.jsonl").read_text().strip().splitlines()[0])
        assert row["action"] == "reject_on_yoe"

    def test_deterministic_yoe_wins_when_it_has_a_number(self, wired, tmp_path):
        wired({"yoe_extract": {"min_years": 9, "scope": "minimum", "evidence": "x"}})
        j = job(text="Minimum qualifications: 2 years of experience with Python.")
        assert filters.extract_yoe(j["text"]) == 2
        got = llm_screen.screen_hybrid(
            j, "2026-01-01", None,
            cfg("assist", tmp_path, assist_actions={"reject_on_yoe": True}))
        assert got["keep"] is True

    def test_preferred_scope_is_ignored(self, wired, tmp_path):
        wired({"yoe_extract": {"min_years": 9, "scope": "preferred",
                               "evidence": "nine years preferred"}})
        j = job(text="It would be nice to have nine years of experience.")
        got = llm_screen.screen_hybrid(
            j, "2026-01-01", None,
            cfg("assist", tmp_path, assist_actions={"reject_on_yoe": True}))
        assert got["keep"] is True


# --------------------------------------------------------------- degradation
class TestDegradation:
    def test_dead_ollama_falls_back_to_the_filter(self, wired, tmp_path):
        wired({}, fail=True)
        j = job(title="Software Engineer", text="Minimum qualifications: 2 years.")
        base = filters.screen(j, "2026-01-01", None)
        got = llm_screen.screen_hybrid(
            j, "2026-01-01", None,
            cfg("assist", tmp_path, assist_actions={"reject_on_yoe": True}))
        assert got["keep"] == base["keep"]
        assert got["llm"] == {}

    def test_malformed_json_is_no_opinion(self, wired, tmp_path, monkeypatch):
        fake = wired({})
        monkeypatch.setattr(
            llm_client, "TRANSPORT",
            {"post": lambda u, p, t: {"message": {"content": "not json"}},
             "get": fake.get})
        out = llm_client.chat_json("s", "u", {"type": "object"}, model="m",
                                   task="t", cache_key="k")
        assert out is None

    def test_probe_returns_none_when_unreachable(self, wired):
        wired({}, fail=True)
        import llm_client as c
        c.TRANSPORT["get"] = lambda u, t: (_ for _ in ()).throw(IOError("nope"))
        assert c.probe("http://127.0.0.1:1") is None


# --------------------------------------------------------------------- cache
class TestCache:
    def test_second_call_is_a_cache_hit(self, wired, tmp_path):
        fake = wired(SENIOR_SAYS_ENTRY)
        c = cfg("shadow", tmp_path, tasks={"title_class": True, "yoe_extract": False,
                                           "degree_req": False, "sponsorship": False,
                                           "jd_digest": False})
        j = job(title="Software Engineer")
        llm_screen.screen_hybrid(j, "2026-01-01", None, c)
        n = len(fake.calls)
        llm_screen.screen_hybrid(j, "2026-01-01", None, c)
        assert len(fake.calls) == n
        assert llm_client.STATS.cache_hits >= 1
