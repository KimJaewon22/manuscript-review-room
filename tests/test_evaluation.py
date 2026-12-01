import json

from media_review.evaluation import cited_pages, evaluate_review


def test_citation_and_review_metrics(tmp_path):
    assert cited_pages("근거 [p.2]와 [pp.4-6]") == {2, 4, 5, 6}
    run = tmp_path / "run"
    run.mkdir()
    (run / "manifest.json").write_text(
        json.dumps({"document_id": "doc", "page_count": 5}), encoding="utf-8"
    )
    (run / "final_review.md").write_text(
        "\n\n".join("# %s\n근거가 있는 평가입니다 [p.2]." % section for section in (
            "총평", "논문 전체 논지와 기여", "연구질문-이론-방법-결과-결론 정합성",
            "주요 강점", "중대 수정 사항", "판정", "검토 범위 및 한계",
        )) + "\n오류 [p.99]",
        encoding="utf-8",
    )
    result = evaluate_review(run / "final_review.md", run / "manifest.json")
    assert result["invalid_cited_pages"] == [99]
    assert result["section_completeness"] == 1.0


def test_evidence_quote_support_ratio_uses_saved_source_chunks(tmp_path):
    run = tmp_path / "run"
    chunks = run / "chunks"
    chunks.mkdir(parents=True)
    (run / "manifest.json").write_text(
        json.dumps({"document_id": "doc", "page_count": 2}), encoding="utf-8"
    )
    (chunks / "C1.txt").write_text(
        "실제 원문에 있는 충분히 긴 근거 문장입니다.", encoding="utf-8"
    )
    (run / "final_review.md").write_text(
        '“실제 원문에 있는 충분히 긴 근거 문장입니다.” [p.1]\n\n'
        '“원문에는 존재하지 않는 충분히 긴 인용문입니다.” [p.2]',
        encoding="utf-8",
    )
    result = evaluate_review(run / "final_review.md", run / "manifest.json")
    assert result["evidence_quote_count"] == 2
    assert result["evidence_quote_support_ratio"] == 0.5
