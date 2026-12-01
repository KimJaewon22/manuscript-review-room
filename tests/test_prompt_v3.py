import pytest

from media_review.agents.editorial_agent import EditorialAgent
from media_review.agents.reviewer_agents import ReviewerAgent
from media_review.cli import _config_from_args, build_parser
from media_review.config import ReviewConfig
from media_review.models import Observation, ReviewArtifact
from media_review.pipeline import _cache_key, _effective_prompt_version
from media_review.prompts import (
    EDITORIAL_PROMPT, EDITORIAL_PROMPT_V3, REVIEWER_PROMPT, REVIEWER_PROMPT_V3,
    REVIEWER_REQUEST_CHECKLIST, REVIEWER_REQUEST_CHECKLIST_V3, SOURCE_SCOPE_NOTE,
)


def _reviewer(key, **pre):
    pre = {"article_type": {"type": "empirical"}, **pre}
    return ReviewerAgent(None, key)._prompt(pre, {}, "본문", "test")


def _editorial(**pre):
    review = ReviewArtifact("argument", "reviewer", "", {"reviewer": "A", "lens": "argument"}, [Observation(
        "minor", "표본 보고가 부족하다", [1], "n = 80", "영향", "표본 절 보고", "medium")])
    return EditorialAgent(None, profile="full").prompt(
        EditorialAgent.number([review]), [], [], pre, {}, "[p.1] x", [])


def test_flag_defaults_off_and_cli_is_versioned():
    assert ReviewConfig(full_input=False, referee_mode=False).prompt_v3 is False
    assert _config_from_args(build_parser().parse_args(["p.pdf"])).prompt_v3 is False
    assert _config_from_args(build_parser().parse_args(["p.pdf", "--prompt-v3"])).prompt_v3
    base, on = ReviewConfig(full_input=False, referee_mode=False), ReviewConfig(full_input=False, referee_mode=False, prompt_v3=True)
    assert not _effective_prompt_version(base).endswith("-p3")
    assert _effective_prompt_version(on).endswith("-p3")
    assert _cache_key(base) != _cache_key(on)
    assert _cache_key(base) == _cache_key(ReviewConfig(full_input=False, referee_mode=False, prompt_v3=False))


@pytest.mark.parametrize("key", ["A", "B", "C"])
def test_off_prompts_unchanged_and_v3_differs(key):
    off = _reviewer(key)
    assert off == _reviewer(key, prompt_v3=False)
    on = _reviewer(key, prompt_v3=True)
    assert on != off and "먼저 넓게 찾고" in on and "4~8개" in on
    assert "먼저 넓게" not in off
    assert SOURCE_SCOPE_NOTE in on


def test_v3_checklist_asks_for_missed_types_and_keeps_contract():
    on = _reviewer("A", prompt_v3=True)
    for word in ("투명성·재현", "목적·정당화", "대안설명·비교기준", "결론 강도", "<구체적 요구 점검>"):
        assert word in on
    assert "action" in on and "pages" in on
    assert REVIEWER_REQUEST_CHECKLIST_V3 not in _reviewer("A")


def test_editorial_off_identical_and_v3_rules():
    assert _editorial() == _editorial(prompt_v3=False)
    assert "편집 감수자" in _editorial()
    on = _editorial(prompt_v3=True)
    assert "근거 검증자" in on and "편집 감수자" not in on
    assert "keep(minor)" in on and "인용이 판단을 받치지 않을 때만" in on


def test_v3_prompts_not_longer_and_same_placeholders():
    import string
    for old, new in ((REVIEWER_PROMPT, REVIEWER_PROMPT_V3),
                     (REVIEWER_REQUEST_CHECKLIST, REVIEWER_REQUEST_CHECKLIST_V3),
                     (EDITORIAL_PROMPT, EDITORIAL_PROMPT_V3)):
        assert len(new) <= len(old)
        fields = lambda t: {f[1] for f in string.Formatter().parse(t) if f[1]}
        assert fields(new) == fields(old)
