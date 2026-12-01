from media_review.models import Chunk, Observation, ReviewArtifact
from media_review.observations import merge_observations
from media_review.rules import (
    deterministic_decision,
    diversify_hits,
    enforce_decision_section,
    normalize_queries,
    observation_support_status,
    page_evidence_index,
)


def test_query_normalization_removes_numbering_and_duplicates():
    assert normalize_queries("1. 의제 설정\n- 프레이밍\n• 의제 설정") == [
        "의제 설정", "프레이밍",
    ]


def test_page_index_and_support_status_use_original_page_text():
    chunks = [
        Chunk("C1", [2], "원문 근거 문장", {2: "원문 근거 문장"}),
    ]
    assert "[p.2] 원문 근거 문장" in page_evidence_index(chunks)
    row = Observation(
        "major", "판단", [2], "원문 근거 문장", "영향", "조치", "high"
    )
    assert observation_support_status(row, {2: "원문 근거 문장"}) == "supported"
    assert observation_support_status(row, {3: "원문 근거 문장"}) == "page_mismatch"
    wrong_quote = Observation(
        "major", "판단", [2], "존재하지 않는 문장", "영향", "조치", "high"
    )
    assert observation_support_status(wrong_quote, {2: "원문 근거 문장"}) == "quote_missing"


def test_decision_is_derived_from_validated_major_observations():
    major = Observation("major", "핵심 오류", [1], "근거", "영향", "조치", "high")
    reviews = [ReviewArtifact("methods", "방법", "text", observations=[major])]
    majors, decision = deterministic_decision(reviews)
    assert majors and decision == "대폭 수정"
    result = enforce_decision_section("# 판정\n게재 가능\n\n# 근거\n내용", decision)
    assert "# 판정\n대폭 수정" in result
    assert "게재 가능" not in result


def test_decision_ignores_low_confidence_major_and_enforces_all_thresholds():
    def review(*rows):
        return ReviewArtifact("methods", "방법", "text", observations=list(rows))

    low = Observation("major", "낮은 확신", [1], "근거", "영향", "조치", "low")
    major = Observation("major", "핵심 오류", [1], "근거", "영향", "조치", "medium")
    assert deterministic_decision([review(low)])[1] == "소폭 수정"
    assert deterministic_decision([review(major, major)])[1] == "대폭 수정"
    assert deterministic_decision([review(major, major, major)])[1] == "재검토 권고"


def test_merge_observations_normalizes_duplicates_and_pages():
    first = Observation(
        "major", " 핵심   오류 ", [2, 1, 2], "같은 근거", "영향1", "조치1", "high"
    )
    duplicate = Observation(
        "major", "핵심 오류", [1, 2], "같은  근거", "영향2", "조치2", "medium"
    )
    merged = merge_observations([first, duplicate])
    assert merged == [first]
    assert merged[0].pages == [1, 2]


def test_hit_diversification_limits_one_document():
    class Hit:
        def __init__(self, document_id, chunk_id):
            self.document_id = document_id
            self.chunk_id = chunk_id

    hits = [Hit("A", str(i)) for i in range(5)] + [Hit("B", "1")]
    selected = diversify_hits(hits, per_document=2)
    assert [(hit.document_id, hit.chunk_id) for hit in selected] == [
        ("A", "0"), ("A", "1"), ("B", "1"),
    ]
