import pytest

from media_review.knowledge import load_knowledge
from media_review.knowledge.prompt_context import (
    MAX_CONTEXT_CHARS, editorial_context, reporting_items, reviewer_context,
)
from media_review.report_checks import detect_designs
from media_review.agents.reviewer_agents import ReviewerAgent
from media_review.agents.editorial_agent import EditorialAgent
from media_review.config import ReviewConfig
from media_review.pipeline import _cache_key


@pytest.mark.parametrize("design,prefix", [
    ("survey", "RS-SVY"), ("experiment", "RS-EXP"),
    ("content_analysis", "RS-CA"), ("platform_data", "RS-CSS"),
    ("mediation_moderation", "RS-MED"), ("cfa_measurement", "RS-MEAS"),
])
def test_design_specific_selection(design, prefix):
    rows = reporting_items({"designs": [{"design": design}]})
    assert any(row["id"].startswith(prefix) for row in rows)
    assert len(rows) <= 12
    if design not in {"mediation_moderation", "cfa_measurement"}:
        assert not any(row["id"].startswith(("RS-MED", "RS-MEAS")) for row in rows)


def test_verified_checks_replace_equivalent_fallback_checks():
    rows = reporting_items({"designs": [{"design": "experiment"}]})
    ids = {row["id"] for row in rows}
    assert {"RS-EXP-02", "RS-EXP-04"} <= ids
    assert not {"RS-QUANT-02", "RS-QUANT-06"}.intersection(ids)
    assert "RS-QUANT-04" in ids  # no fetched effect-size check covers it
    assert rows[0]["verification"] == "fetched"
    assert reporting_items({}) == []


def test_detection_in_preprocessor_covers_additional_methods():
    rows = detect_designs({1: "mediation moderation CFA measurement model algorithm audit bots"})
    assert {"mediation_moderation", "cfa_measurement", "platform_data"} <= {r["design"] for r in rows}


@pytest.mark.parametrize("profile", ["local", "full"])
def test_actual_prompt_increases_are_bounded(profile, monkeypatch):
    from media_review.agents import reviewer_agents, editorial_agent
    text = " ".join(row["en"] + " " + row["ko"] for row in load_knowledge("terminology_ko_en"))
    pre = {"designs": [{"design": d} for d in (
        "survey", "experiment", "content_analysis", "platform_data",
        "mediation_moderation", "cfa_measurement")]}
    for key in ("A", "B", "C"):
        agent = ReviewerAgent(None, key, profile=profile)
        actual = agent._prompt(pre, {}, text, "test")
        with monkeypatch.context() as m:
            m.setattr(reviewer_agents, "reviewer_context", lambda *a, **k: "")
            baseline = agent._prompt(pre, {}, text, "test")
        assert 0 < len(actual) - len(baseline) <= MAX_CONTEXT_CHARS
        assert "원문 인용·evidence_quote·target.quote는 번역·수정하지 않는다" in actual
        assert ("RS-SVY" in actual) == (key == "B")
    agent = EditorialAgent(None, profile=profile)
    for journal in load_knowledge("journal_requirements"):
        pre["target_journal"] = journal["journal_id"]
        actual = agent.prompt([], [], [], pre, {}, text, [])
        with monkeypatch.context() as m:
            m.setattr(editorial_agent, "editorial_context", lambda *a: "")
            baseline = agent.prompt([], [], [], pre, {}, text, [])
        assert 0 < len(actual) - len(baseline) <= MAX_CONTEXT_CHARS
        assert journal["items"][0]["id"] in actual


def test_journal_requires_explicit_selection_and_changes_cache():
    assert editorial_context({}, "") == ""
    assert editorial_context({"target_journal": "unknown"}, "") == ""
    assert "JR-KJJCS" in editorial_context({"target_journal": "kjjcs"}, "")
    assert "JR-KJBTS" not in editorial_context({"target_journal": "kjjcs"}, "")
    assert _cache_key(ReviewConfig()) != _cache_key(ReviewConfig(target_journal="kjjcs"))
    from media_review.cli import build_parser, _config_from_args
    args = build_parser().parse_args(["--target-journal", "kjjcs"])
    assert _config_from_args(args).target_journal == "kjjcs"


def test_fallbacks_labelled_and_no_quote_postprocessing():
    context = reviewer_context({"designs": [{"design": "mediation_moderation"}]}, "mediation", True)
    assert "미검증 문헌 요약·보조" in context and "RS-MED" in context
    assert "[p.N]·S*·R*" in context
    assert len(context) <= MAX_CONTEXT_CHARS
