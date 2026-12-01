from pathlib import Path

import pytest

from media_review.literature import LiteratureStore
from media_review.models import Chunk, Paper


@pytest.fixture
def sample_pdf(tmp_path: Path) -> Path:
    path = tmp_path / "paper.pdf"
    path.write_bytes(b"%PDF-local-test")
    return path


def test_add_search_duplicate_and_remove(tmp_path, sample_pdf, monkeypatch):
    paper = Paper(
        document_id="abc123",
        source_name="paper.pdf",
        page_count=2,
        chunks=[
            Chunk(
                chunk_id="C001",
                pages=[1, 2],
                text="소셜미디어 뉴스 이용과 정치 참여의 관계를 분석한다.",
            )
        ],
    )
    monkeypatch.setattr(
        "media_review.literature.database.load_pdf",
        lambda *args, **kwargs: paper,
    )
    store = LiteratureStore(tmp_path / "library")
    document_id = store.add(
        str(sample_pdf),
        title="소셜미디어 뉴스 연구",
        authors="홍길동",
        year=2025,
        keywords="소셜미디어 정치참여",
        license_note="test only",
    )
    assert document_id == "abc123"
    assert store.count() == 1
    assert store.version() == 1
    assert store.list_papers()[0]["title"] == "소셜미디어 뉴스 연구"
    profile = store.get_profile("abc123")
    assert profile["profile_status"] == "pending"
    store.set_profile(
        "abc123",
        {
            "research_questions": ["뉴스 이용은 정치 참여와 관련되는가?"],
            "theories": ["선택적 노출"],
            "methods": ["설문조사"],
            "variables": {"dependent": ["정치 참여"]},
            "profile_status": "approved",
        },
    )
    updated = store.get_profile("abc123")
    assert updated["theories"] == ["선택적 노출"]
    assert updated["variables"]["dependent"] == ["정치 참여"]
    assert store.version() == 2
    hits = store.search("소셜미디어 정치 참여")
    assert hits and hits[0].document_id == "abc123"
    assert hits[0].pages == "[pp.1-2]"

    class FakeEmbedder:
        model = "test-embedding"

        def embed(self, texts):
            vectors = []
            for text in texts:
                if "정치" in text or "시민 행동" in text:
                    vectors.append([1.0, 0.0, 0.0])
                else:
                    vectors.append([0.0, 1.0, 0.0])
            return vectors

    embedder = FakeEmbedder()
    assert store.index_embeddings(embedder) == 1
    assert store.index_embeddings(embedder) == 0
    assert store.embedding_count(embedder.model) == 1
    hybrid = store.hybrid_search("시민 행동", embedder)
    assert hybrid[0].document_id == "abc123"
    assert hybrid[0].semantic_score > 0.99
    assert store.hybrid_search("시민 행동", embedder, year_from=2026) == []
    with pytest.raises(ValueError, match="Duplicate"):
        store.add(str(sample_pdf), title="duplicate")
    assert store.remove("abc123")
    assert store.count() == 0
    assert not store.remove("missing")
