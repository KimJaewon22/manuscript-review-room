from dataclasses import replace
from pathlib import Path

import pytest

from media_review.agents.journal_agent import JournalRecommendationAgent
from media_review.journal_fit import manuscript_pages, score_rows
from media_review.journals import JournalCatalog
from media_review.preprocess import journal_rank_rows

ROOT = Path(__file__).resolve().parents[1]
CATALOG = JournalCatalog(ROOT / "journal_catalog.json")
FIXTURES = ROOT / "tests/fixtures/journal_fit"


class NoLLM:
    def __getattr__(self, name):
        raise AssertionError("journal fitting must make zero model calls")


@pytest.mark.parametrize("name,expected,topic,design", [
    ("news_survey", ["kjjcs", "kjbtr", "media-society"], "뉴스", "survey"),
    ("ad_experiment", ["kjapr", "advertising-research", "practical-ad-pr"], "광고", "experiment"),
    ("youtube_computational", ["jcas", "kjjcs", "comm-theories"], "유튜브", "platform_data"),
])
def test_synthetic_top_three_are_sourced_explainable_and_shared(name, expected, topic, design):
    text = (FIXTURES / (name + ".md")).read_text(encoding="utf-8")
    artifact = JournalRecommendationAgent(NoLLM(), CATALOG).review(text)
    rows = CATALOG.rank_details_for_dossier(CATALOG.load(), text)
    assert artifact.metadata["ranked"][:3] == expected
    assert [r["journal_id"] for r in journal_rank_rows(CATALOG.load(), text)][:3] == expected
    assert topic in artifact.content
    assert any(design in line and "[p.2]" in line for line in artifact.content.splitlines())
    assert "근사" in artifact.content and "출처 https://" in artifact.content
    for row in rows[:3]:
        assert row["score"] == pytest.approx(
            row["topic_score"] + row["method_score"] + row["format_score"], abs=.001)
        assert row["topic_overlaps"] or row["profile_fit"]["terms"]
    assert all(r["profile"].metrics == {} for r in rows)
    assert "JIF:" not in artifact.content and "CiteScore:" not in artifact.content


def test_method_mix_can_change_order_without_topic_or_field_tie_breaker(monkeypatch):
    base = CATALOG.load()[0]
    profiles = [replace(base, journal_id="survey", name="A"),
                replace(base, journal_id="experiment", name="B")]
    knowledge = [{"journal_id": name, "status": "ok", "topic_keywords": [],
                  "method_mix": mix} for name, mix in [
                      ("survey", {"survey": .2, "experiment": 0}),
                      ("experiment", {"survey": 0, "experiment": .2})]]
    monkeypatch.setattr("media_review.journal_fit.load_knowledge",
                        lambda name: knowledge if name == "journal_profiles" else [])
    def rank(design):
        return score_rows(profiles, "뉴스", (), {"뉴스"}, designs=[design])
    assert rank("survey")[0]["profile"].journal_id == "survey"
    assert rank("experiment")[0]["profile"].journal_id == "experiment"


def test_bilingual_keywords_and_korean_particles_match():
    base = replace(CATALOG.load()[0], scope="뉴스 광고 유튜브 인공지능", constraints={})
    ko = CATALOG.rank_details_for_dossier([base], "뉴스를 광고의 유튜브 인공지능", use_profiles=False)[0]
    en = CATALOG.rank_details_for_dossier([base], "News advertising YouTube artificial intelligence", use_profiles=False)[0]
    assert {"뉴스", "광고", "유튜브", "인공지능"} <= set(ko["topic_overlaps"])
    assert {"뉴스", "광고", "유튜브", "인공지능"} <= set(en["topic_overlaps"])
    # No accidental 'ai' inside unrelated words.
    assert CATALOG.rank_details_for_dossier([base], "chair railway", use_profiles=False)[0]["topic_overlaps"] == []
    keywords = CATALOG.rank_details_for_dossier(
        [base], "Untitled manuscript\nKeywords: YouTube, advertising", use_profiles=False)[0]
    assert {"유튜브", "광고"} <= set(keywords["topic_overlaps"])


def test_missing_profile_retained_and_labelled_low_confidence():
    rows = CATALOG.rank_details_for_dossier(CATALOG.load(), "광고 소비자 태도")
    missing = next(row for row in rows if row["profile"].journal_id == "kja")
    assert "낮음" in missing["confidence"] and missing["profile_fit"] is None
    agent = JournalRecommendationAgent(NoLLM(), CATALOG)
    agent.max_journals = len(rows)
    assert "낮음: 프로파일 미확인" in agent.review("광고 소비자 태도").content


def test_known_format_limit_affects_score_and_unknown_does_not_pass():
    profile = next(p for p in CATALOG.load() if p.journal_id == "kja")
    def fit(words):
        text = "광고\n[p.1]\n국문 초록: " + "태도 " * words + "\n서론\n본문"
        return CATALOG.rank_details_for_dossier([profile], text)[0]
    short, long = fit(100), fit(170)
    assert short["format_score"] > long["format_score"]
    assert short["score"] > long["score"]
    assert "[p.1]" in " ".join(long["format_fit"]["signals"])
    unknown = replace(profile, journal_id="no-profile", constraints={})
    row = CATALOG.rank_details_for_dossier([unknown], "広告")[0]
    assert row["format_score"] == 0 and row["format_fit"]["signals"] == []


def test_explicit_catalog_word_limit_penalizes_overlong_manuscript():
    profile = replace(CATALOG.load()[0], journal_id="custom", constraints={"word_limit": 10})
    below = CATALOG.rank_details_for_dossier([profile], "news " * 5)[0]
    over = CATALOG.rank_details_for_dossier([profile], "news " * 20)[0]
    assert below["format_score"] > over["format_score"]


def test_unmarked_text_does_not_invent_page_evidence():
    artifact = JournalRecommendationAgent(NoLLM(), CATALOG).review("뉴스 설문 응답자 설문")
    assert "[p." not in artifact.content


def test_page_parser_preserves_title_and_actual_page_labels():
    assert manuscript_pages("제목\n[p.3]첫 쪽\n[p.7]마지막") == {3: "제목\n\n첫 쪽\n", 7: "마지막"}


def test_cache_digest_tracks_profile_and_requirement_changes(tmp_path, monkeypatch):
    from media_review.pipeline import ReviewPipeline

    catalog = tmp_path / "catalog.json"
    catalog.write_text("{}", encoding="utf-8")
    monkeypatch.setattr("media_review.knowledge.KNOWLEDGE_DIR", tmp_path)
    before = ReviewPipeline._catalog_digest(catalog)
    (tmp_path / "journal_profiles.json").write_text('{"items": []}', encoding="utf-8")
    with_profiles = ReviewPipeline._catalog_digest(catalog)
    (tmp_path / "journal_requirements.json").write_text('{"items": []}', encoding="utf-8")
    assert len({before, with_profiles, ReviewPipeline._catalog_digest(catalog)}) == 3


def test_metrics_are_copied_with_year_and_source_only():
    profile = replace(CATALOG.load()[0], metrics={"JIF": {
        "value": 1.23, "year": 2024, "source_url": "https://example.org/verified"}})
    rendered = JournalRecommendationAgent._render_profile(1, profile)
    assert "JIF: 1.23 (기준연도 2024, 출처 https://example.org/verified)" in rendered
    assert "CiteScore:" not in rendered


def test_explicit_profile_ablation_uses_same_preprocessing_and_report_order():
    text = (FIXTURES / "news_survey.md").read_text(encoding="utf-8")
    artifact = JournalRecommendationAgent(NoLLM(), CATALOG).review(text, use_profiles=False)
    rows = journal_rank_rows(CATALOG.load(), text, use_profiles=False)
    assert artifact.metadata["ranked"] == [r["journal_id"] for r in rows[:5]]
    assert all(row["profile_fit"] is None for row in artifact.metadata["scores"])


def test_dossier_field_hint_does_not_override_manuscript_ranking():
    text = "뉴스 광고"
    artifact = JournalRecommendationAgent(NoLLM(), CATALOG).review(
        "연구 분야: communication-theory", basis_text=text)
    rows = journal_rank_rows(CATALOG.load(), text)
    assert artifact.metadata["ranked"] == [r["journal_id"] for r in rows[:5]]
