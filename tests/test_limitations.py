from media_review.limitations import (
    extract_limitations, normalize_assessments, render_limitations,
)
from media_review.models import Chunk, Paper
from media_review.preprocess import build_pre


def test_extracts_explicit_limits_and_limit_paragraph_in_conclusion_with_pages():
    pages = {
        1: "Conclusion\nOne limitation is the small sample. Future research should include a larger panel.\n\n"
           "Limitations and future work\nThe analysis used a single platform.\n\nReferences\nA citation.",
        2: "연구의 한계 및 제언\n표본이 한정되어 결과의 일반화에 주의해야 한다.\n\n참고문헌\n출처",
    }
    rows = extract_limitations(pages)
    assert [(row["id"], row["page"]) for row in rows] == [
        ("L1", 1), ("L2", 1), ("L3", 1), ("L4", 2)]
    assert "larger panel" in rows[1]["text"]
    assert "single platform" in rows[2]["text"]


def test_preprocessing_persists_limit_items_with_page_refs():
    pages = {1: "Limitations\nThe analysis used a single platform."}
    paper = Paper("limits", "limits.pdf", 1,
                  [Chunk("C1", [1], pages[1], pages)], pages)
    pre = build_pre(paper)
    assert pre["limitations"] == [{
        "id": "L1", "page": 1, "text": "The analysis used a single platform.",
        "source": "limitations_section",
    }]


def test_assessment_accepts_model_labels_and_falls_back_conservatively():
    items = [
        {"id": "L1", "page": 2, "text": "문헌 검토의 범위가 제한되었다."},
        {"id": "L2", "page": 3, "text": "후속 연구에서 장기 추적을 해야 한다."},
    ]
    result = normalize_assessments(items, [{
        "id": "L1", "classification": "now", "estimated_duration": "1주 이내",
        "basis": "추가 문헌을 보강하면 현재 원고를 수정할 수 있습니다.",
        "needs": ["literature"],
    }])
    assert result[0]["estimated_duration"] == "1주 이내"
    assert result[1]["classification"] == "follow_up"
    assert result[1]["estimated_duration"] is None
    assert "estimated_duration" not in result[1] or result[1]["estimated_duration"] is None
    markdown = render_limitations(items, result)
    assert "# 한계 항목 점검" in markdown
    assert "예상 소요 기간(추정): 1주 이내" in markdown
    assert "후속 연구로" in markdown and "[p.2]" in markdown


def test_invalid_model_assessment_uses_fallback_without_unbounded_text():
    items = [{"id": "L1", "page": 1, "text": "결론의 일반화 범위를 명시해야 한다."}]
    result = normalize_assessments(items, [{
        "id": "L1", "classification": "now", "estimated_duration": "one day",
        "basis": "bad", "needs": ["not_a_need"],
    }])
    assert result[0]["estimated_duration"] == "1일 이내"
    assert result[0]["needs"] == ["scope_adjustment"]


def test_conclusion_filters_non_limitation_sentences_and_repairs_hyphenation():
    rows = extract_limitations({9: "Conclusion\nOverall, the model explains engagement.\n"
        "A limitation is the interac - tion sample. Future research should test more sites."})
    assert len(rows) == 2
    assert all("Overall" not in row["text"] for row in rows)
    assert "interaction" in rows[0]["text"]


def test_failed_classification_is_unclassified_without_guessed_duration():
    item = [{"id": "L1", "page": 9, "text": "A limitation is the sample."}]
    result = normalize_assessments(item, failure_reason="editorial timeout")
    assert result[0]["classification"] == "unclassified"
    assert result[0]["estimated_duration"] is None
    report = render_limitations(item, result)
    assert "\uBD84\uB958 \uC2E4\uD328(\uBBF8\uD310\uC815)" in report and "editorial timeout" in report
