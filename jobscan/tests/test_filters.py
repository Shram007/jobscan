"""pytest suite for the filters package (TD-02).

This is the DEVELOPER-side net. The scan itself must stay stdlib-only, so
`python3 filters.py --selftest` remains the in-scan gate and must keep
passing independently -- never make the pipeline depend on pytest.

Emphasis here is on the three protected invariants (work_auth_reject,
ncg_gate, seniority_direction), which self_improve.py is forbidden from
auto-loosening, plus regressions for bugs this pipeline has actually shipped.

    pytest tests/ -q
"""
import json, os
import pytest

from filters import (normalize_url, work_auth_reject, ncg_gate, seniority_reject,
                     location_reject, title_reject, screen)

HERE = os.path.dirname(os.path.abspath(__file__))


def job(**kw):
    base = {"title": "Software Engineer", "company": "Acme", "location": "San Francisco, CA",
            "url": "https://boards.greenhouse.io/acme/jobs/1", "text": "", "postedDate": "2026-08-01"}
    base.update(kw)
    return base


# ---------------------------------------------------------------- protected: work auth
class TestWorkAuthInvariant:
    @pytest.mark.parametrize("text", [
        "Must be a US Citizen.",
        "This role requires an active TS/SCI security clearance.",
        "Applicants must be able to obtain a Top Secret clearance.",
        "U.S. citizenship is required for this position.",
        "Must be able to pass a polygraph.",
    ])
    def test_rejects_citizenship_and_clearance(self, text):
        assert work_auth_reject(job(text=text)) is not None

    @pytest.mark.parametrize("text", [
        "We sponsor H-1B visas.",
        "Visa sponsorship available for this role.",
        "We are happy to sponsor candidates requiring work authorization.",
    ])
    def test_keeps_sponsoring_employers(self, text):
        assert work_auth_reject(job(text=text)) is None

    def test_export_boilerplate_alone_is_not_a_reject(self):
        # EEO/export-control language appears on almost every large-company ad;
        # treating it as a work-auth signal nuked otherwise-valid roles.
        t = "We are an equal opportunity employer. Export control laws and regulations may apply."
        assert work_auth_reject(job(text=t)) is None

    def test_empty_text_does_not_reject(self):
        # Boards whose list endpoint carries no body (SanDisk) must not be
        # silently rejected -- they should pass through to other stages.
        assert work_auth_reject(job(text="")) is None


# ---------------------------------------------------------------- protected: ncg gate
class TestNcgGateInvariant:
    """ncg_gate returns (ok: bool, note: str). It gates NCG roles on Master's
    eligibility only -- it is NOT a general experience gate."""

    def test_non_ncg_title_passes_untouched(self):
        assert ncg_gate("Software Engineer", "Requires 8+ years of experience.") == (True, "")

    @pytest.mark.parametrize("body", [
        "Must be currently pursuing a Bachelor's degree in Computer Science.",
        "Currently enrolled in a Bachelor's program.",
        "This role is open only to undergraduate students.",
        "Must be an undergraduate at time of hire.",
        "PhD required.",
        "Graduating with a BS in 2027.",
    ])
    def test_ncg_role_closed_to_masters_is_rejected(self, body):
        ok, note = ncg_gate("New College Grad Software Engineer", body)
        assert ok is False
        assert "NCG closed" in note

    def test_reject_beats_accept_when_both_appear(self):
        # "Bachelor" matches an ACCEPT pattern too; the reject scan runs first
        # and must win, or undergrad-only reqs leak through.
        ok, _ = ncg_gate("New College Grad Software Engineer",
                         "Must be currently pursuing a Bachelor's degree. BS or MS preferred.")
        assert ok is False

    def test_ncg_role_explicitly_open_to_masters_passes_clean(self):
        ok, note = ncg_gate("New College Grad Software Engineer",
                            "Currently pursuing a Bachelor's or Master's degree in Computer Science.")
        assert ok is True

    def test_empty_body_keeps_but_flags_unverified(self):
        # Text-starved boards must not be silently dropped; they are kept and
        # flagged so the run report shows the coverage gap.
        ok, note = ncg_gate("New College Grad Software Engineer", "")
        assert ok is True
        assert note == "degree requirement unverified"

    def test_unreadable_requirement_keeps_but_flags(self):
        ok, note = ncg_gate("New College Grad Software Engineer",
                            "Join our team and do great things.")
        assert ok is True
        assert note == "degree requirement unverified"


# ---------------------------------------------------------------- protected: seniority
class TestSeniorityInvariant:
    """Two distinct stages: senior TITLES are dropped by title_reject, while
    seniority_reject only fires on YOE parsed out of the ad BODY."""

    @pytest.mark.parametrize("title", ["Staff Software Engineer", "Principal Engineer",
                                       "Senior Staff Engineer", "Director of Engineering",
                                       "VP of Engineering", "Senior Software Engineer"])
    def test_senior_titles_dropped_at_title_stage(self, title):
        assert title_reject(title) is not None

    @pytest.mark.parametrize("title", ["Software Engineer", "Software Engineer II",
                                       "AI Engineer", "Machine Learning Engineer"])
    def test_early_career_titles_survive_both_stages(self, title):
        assert title_reject(title) is None
        assert seniority_reject(title, "") is None

    def test_yoe_over_cap_rejected_when_title_signals_seniority(self):
        assert seniority_reject("Staff Software Engineer",
                                "Minimum qualifications: 10+ years of experience.") is not None

    def test_plain_title_with_high_yoe_needs_strict_mode(self):
        # Deliberate: a plain-titled role stating 10 YOE passes normally and is
        # only caught under --strict-seniority (used for Zoox, whose reqs skew
        # 3-5+ YOE). Locking this so the strict path cannot silently become the
        # default, which would over-reject every other board.
        t = "Minimum qualifications: 10+ years of experience."
        assert seniority_reject("Software Engineer", t) is None
        assert seniority_reject("Software Engineer", t, strict=True) is not None

    def test_yoe_in_preferred_section_is_ignored(self):
        # YOE under "Preferred" is aspirational, not a bar.
        t = ("Minimum qualifications: BS in CS.\n"
             "Preferred qualifications: 10+ years of experience.")
        assert seniority_reject("Staff Software Engineer", t, strict=True) is None

    def test_no_text_means_no_seniority_verdict(self):
        # Why sr_twopass.py exists: a list-only board carries no body, so the
        # seniority stage cannot fire at all and screening silently degrades.
        assert seniority_reject("Staff Software Engineer", "", strict=True) is None

    def test_direction_is_one_way(self):
        # seniority_direction invariant: may only reject roles that are too
        # SENIOR, never ones that are too junior.
        assert seniority_reject("Junior Software Engineer", "0-1 years experience") is None
        assert seniority_reject("Software Engineer", "Minimum qualifications: 2 years.") is None


# ---------------------------------------------------------------- TD-01 regression
class TestNormalizeUrlGhJid:
    def test_gh_jid_preserved(self):
        u = "https://databricks.com/company/careers/open-positions/job?gh_jid=8434341002"
        assert "gh_jid=8434341002" in normalize_url(u)

    def test_distinct_gh_jids_do_not_collapse(self):
        # The 2026-08-28 bug: every Databricks URL normalized to one string, so
        # all new Databricks jobs matched dedup and were never screened.
        a = normalize_url("https://databricks.com/company/careers/open-positions/job?gh_jid=111")
        b = normalize_url("https://databricks.com/company/careers/open-positions/job?gh_jid=222")
        assert a != b

    def test_tracking_params_still_stripped(self):
        a = normalize_url("https://x.com/j/1?utm_source=li&utm_campaign=q3")
        b = normalize_url("https://x.com/j/1")
        assert a == b

    def test_gh_jid_survives_alongside_tracking_params(self):
        a = normalize_url("https://d.com/job?gh_jid=99&utm_source=li")
        b = normalize_url("https://d.com/job?gh_jid=99")
        assert a == b

    @pytest.mark.parametrize("variant", [
        "https://WWW.Boards.Greenhouse.io/acme/jobs/7/apply",
        "http://boards.greenhouse.io/acme/jobs/7/",
        "https://boards.greenhouse.io/acme/jobs/7#content",
    ])
    def test_equivalent_forms_collapse(self, variant):
        assert normalize_url(variant) == normalize_url("https://boards.greenhouse.io/acme/jobs/7")

    def test_empty_is_safe(self):
        assert normalize_url("") == ""
        assert normalize_url(None) == ""


# ---------------------------------------------------------------- location
class TestLocation:
    @pytest.mark.parametrize("loc", ["San Francisco, CA", "Remote - US", "New York, NY",
                                     "United States", "Austin, TX"])
    def test_us_kept(self, loc):
        assert location_reject(loc) is None

    @pytest.mark.parametrize("loc", ["London, UK", "Bengaluru, India", "Amsterdam, Netherlands"])
    def test_non_us_rejected(self, loc):
        assert location_reject(loc) is not None

    def test_any_us_option_in_a_multi_segment_string_qualifies(self):
        assert location_reject("London, UK / San Francisco, CA") is None


# ---------------------------------------------------------------- screen order
class TestScreenOrdering:
    def test_work_auth_precedes_title(self):
        # A clearance-required role with an off-target title must be attributed
        # to work-auth, not title -- the audit trail depends on this order.
        v = screen(job(title="Diesel Mechanic", text="Must be a US Citizen with TS/SCI clearance."))
        assert v["keep"] is False
        assert v["stage"] == "work-auth"

    def test_dedup_precedes_work_auth(self):
        seen = {normalize_url("https://boards.greenhouse.io/acme/jobs/1")}
        v = screen(job(text="Must be a US Citizen."), seen=seen)
        assert v["stage"] == "dedup"

    def test_clean_job_is_kept(self):
        assert screen(job(title="AI Engineer", text="We sponsor visas."))["keep"] is True


# ---------------------------------------------------------------- golden corpus
class TestGoldenCorpus:
    def test_corpus_screens_to_a_stable_keep_count(self):
        path = os.path.join(HERE, "fixtures", "corpus.json")
        corpus = json.load(open(path, encoding="utf-8"))
        assert len(corpus) == 1556
        kept = [j for j in corpus if screen(j, "2026-01-01")["keep"]]
        # Locked against the pre-split baseline (before referral/dup capping).
        # 2026-11-30: 63 -> 62. The Madrid marker (filters_location.py) now rejects
        # Databricks "Solutions Architect (Portuguese Speaking) Madrid Spain".
        assert len(kept) == 62

    def test_every_stage_label_is_known(self):
        path = os.path.join(HERE, "fixtures", "corpus.json")
        corpus = json.load(open(path, encoding="utf-8"))
        valid = {"excluded", "dedup", "work-auth", "title", "ncg-gate",
                 "location", "date", "seniority", ""}  # "" == kept
        for j in corpus:
            assert screen(j, "2026-01-01")["stage"] in valid
