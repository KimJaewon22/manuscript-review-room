import pytest

from media_review.agents.reviewer_agents import REVIEWERS, ReviewerAgent
from media_review.prompts import (
    PROMPT_VERSION, READER_PROMPT, REVIEWER_COVERAGE_SWEEPS,
    REVIEWER_PROMPT, REVIEWER_REQUEST_CHECKLIST, REVIEWER_PRIORITY_ARGUMENT,
    REVIEWER_PRIORITY_THEORY, REVIEWER_PRIORITY_B, SOURCE_SCOPE_NOTE,
    SPECIALIST_PROMPT,
)


def _prompt(key, kind):
    pre = {"article_type": {"type": kind}} if kind else {}
    return ReviewerAgent(None, key).__class__(None, key)._prompt(pre, {}, "본문", "test")


@pytest.mark.parametrize("kind", sorted(REVIEWER_COVERAGE_SWEEPS))
def test_ab_get_type_sweep_and_concrete_request_rules(kind):
    for key in ("A", "B"):
        out = _prompt(key, kind)
        assert "<구체적 요구 점검>" in out
        assert REVIEWER_COVERAGE_SWEEPS[kind] in out
        assert "action" in out and "pages" in out


def test_unknown_type_gets_neutral_sweep_and_c_unchanged():
    assert "유형 미확정" in _prompt("A", None)
    assert "<구체적 요구 점검>" not in _prompt("C", "review")


def test_review_sweep_does_not_demand_participants():
    assert "요구하지 않는다" in REVIEWER_COVERAGE_SWEEPS["review"]


def test_ownership_split_and_version():
    assert "제목·초록" in REVIEWERS["A"]["ownership"]
    b = REVIEWERS["B"]["ownership"]
    assert "IRB" in b and "major" in b and "데이터·코드" in b
    assert PROMPT_VERSION.endswith("-absence-v3-bfill-v1-recall2-v1")


def test_reader_and_reviewers_warn_against_absence_claims_from_excerpts():
    assert SOURCE_SCOPE_NOTE in READER_PROMPT
    assert SOURCE_SCOPE_NOTE in REVIEWER_REQUEST_CHECKLIST
    assert SOURCE_SCOPE_NOTE in REVIEWER_PROMPT
    assert SOURCE_SCOPE_NOTE in SPECIALIST_PROMPT
    assert SOURCE_SCOPE_NOTE in _prompt("A", "empirical")
    assert "\uc804\uccb4 \ud398\uc774\uc9c0" in SOURCE_SCOPE_NOTE


def test_reviewer_prompts_include_targeted_recall_checks_without_extra_calls():
    assert "\ud575\uc2ec \uc8fc\uc7a5\ub9c8\ub2e4" in REVIEWER_PRIORITY_THEORY
    assert "\uc81c\ubaa9\u00b7\ucd08\ub85d\u00b7\ud575\uc2ec \uc6a9\uc5b4" in REVIEWER_PRIORITY_ARGUMENT
    assert "\uc0ac\uc804\ub4f1\ub85d" in REVIEWER_PRIORITY_B
    assert "\uc6d0\ubb38 \uc804\uccb4\uc5d0\uc11c" in REVIEWER_PRIORITY_B
    assert REVIEWER_PRIORITY_ARGUMENT in _prompt("A", "empirical")
    assert REVIEWER_PRIORITY_THEORY in _prompt("A", "empirical")
    assert REVIEWER_PRIORITY_B in _prompt("B", "empirical")
    assert PROMPT_VERSION.endswith("-recall2-v1")

