from media_review.agents.editorial_agent import context_fit
from media_review.cli import _config_from_args, build_parser
from media_review.config import ReviewConfig
from media_review.models import Chunk, Observation, Paper
from media_review.pipeline import _cache_key, _effective_prompt_version


def _case(limitation_rows=()):
    quote1 = "이 결과는 모든 한국 이용자에게 적용된다."
    quote2 = "이 결과는 모든 독자에게 보편적으로 적용된다."
    pages = {
        1: "결론\n%s\n%s" % (quote1, quote2),
        2: "방법\nWe recruited 80 participants from one university (n = 80).",
    }
    paper = Paper("scope-test", "synthetic.pdf", 2,
                  [Chunk("C1", [1, 2], "\n".join(pages.values()), pages)], pages)
    rows = [
        Observation("minor", "표본 범위를 넘어 일반화합니다", [1], quote1,
                    "대학생 표본 결과를 전체 한국 이용자로 확대", "범위를 제한", "medium"),
        Observation("minor", "대표성 및 일반화 범위를 과장합니다", [1], quote2,
                    "한 대학 표본으로 전체 독자 결론", "적용 범위를 조정", "medium"),
    ]
    numbered = [("O%d" % i, None, row) for i, row in enumerate(rows, 1)]
    pre = {"limitations": list(limitation_rows)}
    return paper, numbered, pre


def test_scope_guard_defaults_off_and_cli_flag_is_versioned():
    assert ReviewConfig(full_input=False, referee_mode=False).scope_guard is False
    assert _config_from_args(build_parser().parse_args(["paper.pdf"])).scope_guard is False
    assert _config_from_args(build_parser().parse_args(["paper.pdf", "--scope-guard"])).scope_guard is True
    base, enabled = ReviewConfig(full_input=False, referee_mode=False), ReviewConfig(full_input=False, referee_mode=False, scope_guard=True)
    assert not _effective_prompt_version(base).endswith("-scope-v1")
    assert _effective_prompt_version(enabled).endswith("-scope-v1")
    assert _cache_key(base) != _cache_key(enabled)


def test_scope_guard_requires_quote_plus_concrete_broad_claim_and_bounded_sample():
    paper, numbered, pre = _case()
    off, _ = context_fit(numbered, pre, paper)
    assert off == {}
    decisions, _ = context_fit(numbered, {**pre, "scope_guard": True}, paper)
    assert len(decisions) == 1
    assert list(decisions.values())[0]["rule"] == "scope_duplicate_type_limit"
    assert list(decisions.values())[0]["action"] == "drop"

    unsupported = Observation("minor", "일반화가 과도합니다", [2],
                              "We recruited 80 participants from one university (n = 80).", "대표성 부족",
                              "일반화 범위 축소", "medium")
    only = [("O1", None, unsupported)]
    decisions, _ = context_fit(only, {"scope_guard": True, "limitations": []}, paper)
    assert decisions["O1"]["rule"] == "scope_overreach_not_demonstrated"


def test_scope_guard_drops_issue_already_acknowledged_in_limitations():
    paper, numbered, pre = _case([{"id": "L1", "page": 3,
                                    "text": "대학생 표본을 사용해 대표성이 제한된다."}])
    decisions, _ = context_fit(numbered[:1], {**pre, "scope_guard": True}, paper)
    assert decisions["O1"]["rule"] == "scope_already_acknowledged"
    assert "p.3" in decisions["O1"]["reason"]
