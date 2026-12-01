import json
from datetime import date
from pathlib import Path

import pytest

from media_review.fields import FIELDS
from media_review.journals import JournalCatalog, JournalProfile


def _profile():
    return {
        "journal_id": "j1", "name": "Journal", "publisher": "Publisher",
        "scope": "Media", "indexing": ["SSCI", "SCOPUS"],
        "metrics": {
            "JIF": {
                "value": 2.1, "year": date.today().year - 1,
                "source_url": "https://example.org/jif",
            }
        },
        "constraints": {"word_limit": 8000},
        "recent_articles": [],
        "source_url": "https://example.org/journal",
        "checked_at": date.today().isoformat(),
    }


def test_catalog_requires_metric_provenance(tmp_path):
    path = tmp_path / "journals.json"
    path.write_text(json.dumps({"journals": [_profile()]}), encoding="utf-8")
    assert JournalCatalog(path).load()[0].indexing == ["SSCI", "SCOPUS"]
    data = _profile()
    del data["metrics"]["JIF"]["source_url"]
    path.write_text(json.dumps({"journals": [data]}), encoding="utf-8")
    with pytest.raises(ValueError, match="provenance"):
        JournalCatalog(path).load()


CATALOG = Path(__file__).resolve().parents[1] / "journal_catalog.json"


VERIFIED_2026_11_30 = {
    "jcr-snu", "jcas", "culture-contents", "media-gender-culture", "media-law",
    "health-communication", "information-society-media", "moving-image-technology",
    "culture-policy", "advertising-research", "kjbtr", "speech-media", "cultural-economics", "korea-game",
    "broadcasting-communication", "broadcasting-culture", "media-convergence", "media-personality-rights",
    "asian-communication-research", "media-policy", "trans", "contents-industry", "informatization-policy",
    "entertainment-industry", "cartoon-animation", "webtoon-studies", "ooh-advertising",
    "publishing-studies", "asian-public-opinion-research",
}


def test_shipped_catalog_loads_with_no_metrics():
    profiles = JournalCatalog(CATALOG).load()
    assert len(profiles) >= 12
    for profile in profiles:
        assert profile.indexing == ["KCI"]
        assert profile.metrics == {}
        assert set(profile.constraints["fields"]) <= set(FIELDS)
        if profile.journal_id in {"kjjcs", "kjbts", "media-society", "kjci"}:
            expected_date = "2026-10-20"
        elif profile.journal_id in VERIFIED_2026_11_30:
            expected_date = "2026-11-30"
        else:
            expected_date = "2026-11-27"
        assert profile.checked_at == expected_date
        assert "kci.go.kr" in profile.source_url


@pytest.mark.parametrize(
    "sample_id,expected_fields,expected_top3",
    [
        (1, ("media-effects-journalism", "platform-algorithm"),
         ["locality-comm", "kjbtr", "kjjcs"]),
        (2, ("advertising-marketing", "platform-algorithm"),
         ["kjapr", "advertising-research", "kja"]),
        (3, ("platform-algorithm", "media-effects-journalism"),
         ["kjci", "media-society", "kjjcs"]),
    ],
)
def test_rank_combines_topic_method_format_and_freezes_synthetic_top_three(
    sample_id, expected_fields, expected_top3
):
    from media_review.fields import classify_fields

    sample = Path(__file__).resolve().parent / "fixtures" / "synthetic" / ("sample_%02d.md" % sample_id)
    dossier = sample.read_text(encoding="utf-8")
    profiles = JournalCatalog(CATALOG).load()
    fields = classify_fields(dossier, dossier)
    assert fields == expected_fields

    ranked = JournalCatalog.rank_for_dossier(profiles, dossier, field_selection=fields)
    assert len(ranked) == len(profiles)
    assert [profile.journal_id for profile in ranked[:3]] == expected_top3
    assert set(fields).intersection(ranked[0].constraints["fields"])
    again = JournalCatalog.rank_for_dossier(profiles, dossier, field_selection=fields)
    assert [profile.journal_id for profile in again[:3]] == expected_top3


def test_empty_scope_does_not_get_topical_overlap():
    profile = JournalProfile(
        journal_id="blank", name="뉴스 소셜미디어", publisher="",
        scope="", indexing=["KCI"], metrics={},
        constraints={"fields": ["media-effects-journalism"]},
        recent_articles=[], source_url="https://example.org/journal",
        checked_at=date.today().isoformat(),
    )
    details = JournalCatalog.rank_details_for_dossier(
        [profile], "뉴스 소셜미디어", field_selection=("media-effects-journalism",)
    )
    assert details[0]["field_matches"] == ["media-effects-journalism"]
    assert details[0]["topic_overlaps"] == []


def test_report_includes_deterministic_reasons_and_unknown_scope():
    from media_review.agents.journal_agent import JournalRecommendationAgent

    class NoLLM:
        def chat(self, *args, **kwargs):
            raise AssertionError("journal recommendations must not call an LLM")

    artifact = JournalRecommendationAgent(NoLLM(), JournalCatalog(CATALOG)).review(
        "뉴스 소셜미디어 저널리즘", field_selection=("media-effects-journalism",)
    )
    assert "추천 사유" in artifact.content
    assert "분야 일치" in artifact.content
    assert "투고 범위 미확인" in artifact.content
