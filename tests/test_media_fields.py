from dataclasses import replace

import pytest

from media_review.agents.industry_agent import IndustryAgent
from media_review.cli import _config_from_args, build_parser
from media_review.config import ReviewConfig
from media_review.fields import FIELDS, classify_fields, normalize_fields
from media_review.pipeline import _cache_key
from media_review.prompts import DOSSIER_PROMPT


def test_dossier_requests_at_most_two_of_four_fields():
    assert "연구 분야" in DOSSIER_PROMPT
    assert "최대 두 개" in DOSSIER_PROMPT
    assert len(FIELDS) == 4


def test_classification_uses_dossier_line_and_caps_two():
    dossier = "- 연구 분야: 플랫폼·알고리즘, 광고·마케팅 커뮤니케이션, 커뮤니케이션 이론\n"
    assert classify_fields(dossier) == ("platform-algorithm", "advertising-marketing")


def test_classification_fallback_uses_dossier_text_without_extra_call():
    assert classify_fields("광고 브랜드 구매 의도와 플랫폼 알고리즘") == (
        "advertising-marketing", "platform-algorithm")
    assert classify_fields("분야를 판단할 정보가 없다") == ()


def test_cli_field_override_and_limit():
    args = build_parser().parse_args([
        "paper.pdf", "--field", "platform-algorithm",
        "--field", "advertising-marketing",
    ])
    assert _config_from_args(args).media_fields == (
        "platform-algorithm", "advertising-marketing")
    assert normalize_fields(["platform-algorithm", "platform-algorithm"]) == (
        "platform-algorithm",)
    with pytest.raises(ValueError, match="at most two"):
        normalize_fields(tuple(FIELDS)[:3])


def test_pdf_parser_defaults_to_pypdf_and_can_select_odl():
    assert ReviewConfig().pdf_parser == "pypdf"
    assert _config_from_args(build_parser().parse_args(["paper.pdf"])).pdf_parser == "pypdf"
    args = build_parser().parse_args(["paper.pdf", "--pdf-parser", "odl"])
    assert _config_from_args(args).pdf_parser == "odl"


def test_industry_focus_adds_only_selected_questions():
    agent = IndustryAgent(object(), fields=("platform-algorithm",))
    assert "알고리즘은 직접 측정했는가" in agent.focus
    assert "광고 자극물" not in agent.focus
    assert "[p.N]" in agent.focus
    assert "확인 필요" in agent.focus


def test_manual_field_changes_cache_key():
    base = ReviewConfig()
    overridden = replace(base, media_fields=("platform-algorithm",))
    assert _cache_key(base) != _cache_key(overridden)
