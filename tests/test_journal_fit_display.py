import json
from pathlib import Path

from media_review.agents.journal_agent import JournalRecommendationAgent
from media_review.journals import JournalCatalog


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/journal_fit/display_cases.json"


class NoLLM:
    def __getattr__(self, name):
        raise AssertionError("journal recommendation rendering must be deterministic")


def test_scope_and_profile_overlap_are_distinguished_and_constraints_are_readable():
    case = json.loads(FIXTURE.read_text(encoding="utf-8"))
    profile = JournalCatalog(ROOT / "journal_catalog.json").load()[0]
    profile.scope = ""
    profile.constraints = case["constraint_values"]
    text = JournalRecommendationAgent._render_profile(
        1, profile, field_matches=["media-effects-journalism"],
        topic_overlaps=[], profile_fit={"terms": case["scope_empty_profile_terms"]})

    assert "범위 문구 겹침 없음" in text
    assert "프로파일 기준 일치: news trust, survey" in text
    assert "제출 조건 · 원고 분량 제한: 미확인" in text
    assert "media-effects-journalism" not in text
    assert "투고 안내, 초록 분량 제한" in text
    assert "submission_url" not in text and "abstract_limit" not in text
    assert "원고와 겹치는 주제어 0개: 없음" not in text


def test_recommendation_explains_topic_weight_and_weak_method_basis():
    catalog = JournalCatalog(ROOT / "journal_catalog.json")
    agent = JournalRecommendationAgent(NoLLM(), catalog)
    text = agent.review("뉴스 미디어 설문 분석").content
    assert "순위 점수는 주로 주제 적합도로 정해집니다" in text

    row = catalog.rank_details_for_dossier(catalog.load(), "설문 뉴스 미디어")[0]
    row["method_score"] = 0
    row["confidence"] = "낮음: 프로파일 미확인"
    detail = agent._basis_lines(row)
    assert "방법 일치 근거 약함" in detail
    assert "표본" in detail and "방법 비중" in detail
    assert "총점" in detail


def test_small_top_score_gap_is_flagged(monkeypatch):
    case = json.loads(FIXTURE.read_text(encoding="utf-8"))
    catalog = JournalCatalog(ROOT / "journal_catalog.json")
    rows = catalog.rank_details_for_dossier(catalog.load(), "news survey")[:2]
    rows[0]["score"] = 6.0
    rows[1]["score"] = 6.0 + case["small_score_gap"]
    monkeypatch.setattr(catalog, "rank_details_for_dossier", lambda *args, **kwargs: rows)
    text = JournalRecommendationAgent(NoLLM(), catalog).review("news survey").content
    assert "점수 차이가 작습니다" in text


def test_internal_catalog_fields_are_localized_and_empty_unverified_is_hidden():
    profile = JournalCatalog(ROOT / "journal_catalog.json").load()[0]
    profile.constraints = {
        "source_note": "kci_status/since/recertification/issn/publisher",
        "unverified": [],
    }
    text = JournalRecommendationAgent._render_profile(1, profile)
    assert "KCI 등재 상태/등재 연도/재인증 연도/국제 표준 연속 간행물 번호/발행처" in text
    assert "제출 조건 · 미확인 항목" not in text
    assert "kci_status" not in text and "recertification" not in text


def test_format_signals_are_localized_and_rendered_as_short_bullets():
    catalog = JournalCatalog(ROOT / "journal_catalog.json")
    row = catalog.rank_details_for_dossier(catalog.load(), "news survey")[0]
    row["format_fit"]["signals"] = ["abstract_ko: check", "abstract_en: check"]
    rendered = JournalRecommendationAgent._basis_lines(row)
    assert "국문 초록: check" in rendered
    assert "영문 초록: check" in rendered
    assert "- 형식 근거: 국문 초록: check\n- 형식 근거: 영문 초록: check" in rendered

