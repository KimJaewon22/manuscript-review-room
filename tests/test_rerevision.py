import json

from media_review.agents.revision_agent import RevisionAgent
from media_review.rerevision import (
    OriginalIssue, load_original_issues, render_issues,
    render_traceability_matrix, rerevision_summary, validate_resolutions,
)


def _write_cache(run_dir, cache_key, mode, agent_id, observations):
    cache_dir = run_dir / "cache" / cache_key / mode / "specialists"
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / (agent_id + ".json")).write_text(
        json.dumps({"content": "content", "observations": observations}, ensure_ascii=False),
        encoding="utf-8",
    )


def test_load_original_issues_skips_strength_and_verify(tmp_path):
    run_dir = tmp_path / "runA"
    _write_cache(run_dir, "key1", "balanced", "methods", [
        {"severity": "major", "claim": "표본 편향", "pages": [3],
         "evidence_quote": "표본은 편의표집이다", "impact": "i", "action": "a",
         "confidence": "high"},
        {"severity": "strength", "claim": "설계 우수", "pages": [4],
         "evidence_quote": "무작위 배정했다", "impact": "i", "action": "a",
         "confidence": "high"},
        {"severity": "minor", "claim": "표기 오류", "pages": [5],
         "evidence_quote": "오타가 있다", "impact": "i", "action": "a",
         "confidence": "medium"},
    ])

    issues = load_original_issues(run_dir)

    assert [issue.severity for issue in issues] == ["major", "minor"]
    assert issues[0].issue_id == "methods-01"
    assert issues[1].issue_id == "methods-02"
    assert issues[0].source_agent == "방법·통계 분석가"


def test_load_original_issues_uses_most_recently_modified_cache(tmp_path):
    import time

    run_dir = tmp_path / "runA"
    _write_cache(run_dir, "old", "balanced", "methods", [
        {"severity": "major", "claim": "구버전 지적", "pages": [1],
         "evidence_quote": "q", "impact": "i", "action": "a", "confidence": "high"},
    ])
    time.sleep(0.01)
    _write_cache(run_dir, "new", "balanced", "methods", [
        {"severity": "major", "claim": "신버전 지적", "pages": [1],
         "evidence_quote": "q", "impact": "i", "action": "a", "confidence": "high"},
    ])

    issues = load_original_issues(run_dir)
    assert len(issues) == 1
    assert issues[0].claim == "신버전 지적"


def test_render_issues_and_traceability_matrix_handle_empty():
    assert render_issues([]) == "지적 사항 없음"
    assert "추적된 항목 없음" in render_traceability_matrix([])
    assert rerevision_summary([]) == "추적된 이전 지적 사항이 없습니다."


def test_validate_resolutions_accepts_quote_present_in_new_dossier():
    issue = OriginalIssue("methods-01", "방법·통계 분석가", "major", "표본 편향", "표본은 편의표집이다")
    new_dossier = "수정본에서는 무작위 표집으로 전환했다."
    raw = json.dumps({
        "resolutions": [{
            "issue_id": "methods-01", "status": "resolved",
            "evidence_quote": "무작위 표집으로 전환했다", "rationale": "표집 방식을 개선함",
        }]
    }, ensure_ascii=False)

    rows, errors = validate_resolutions(raw, [issue], new_dossier)

    assert not errors
    assert rows[0].status == "resolved"
    assert rows[0].original_claim == "표본 편향"


def test_validate_resolutions_rejects_quote_not_in_new_dossier_and_unknown_id():
    issue = OriginalIssue("methods-01", "방법", "major", "claim", "quote")
    raw = json.dumps({
        "resolutions": [{
            "issue_id": "methods-01", "status": "resolved",
            "evidence_quote": "새 지도에 없는 문장", "rationale": "이유",
        }]
    }, ensure_ascii=False)
    rows, errors = validate_resolutions(raw, [issue], "관련 없는 지도 내용")
    assert not rows and "근거 인용문이 새 지도에 없음" in errors[0]

    raw_unknown = json.dumps({
        "resolutions": [{
            "issue_id": "nope-01", "status": "resolved",
            "evidence_quote": "", "rationale": "이유",
        }]
    }, ensure_ascii=False)
    rows, errors = validate_resolutions(raw_unknown, [issue], "아무 지도")
    assert "issue_id 불일치" in errors[0]
    # "methods-01" was never actually referenced (only the unknown "nope-01"
    # was), so it must still surface as a cannot_determine fallback row
    # instead of silently vanishing from the traceability matrix.
    assert len(rows) == 1
    assert rows[0].issue_id == "methods-01" and rows[0].status == "cannot_determine"


def test_validate_resolutions_backfills_issues_the_model_never_mentioned():
    issues = [
        OriginalIssue("methods-01", "방법", "major", "claim1", "q1"),
        OriginalIssue("methods-02", "방법", "minor", "claim2", "q2"),
    ]
    raw = json.dumps({
        "resolutions": [{
            "issue_id": "methods-01", "status": "resolved",
            "evidence_quote": "", "rationale": "이유",
        }]
    }, ensure_ascii=False)

    rows, errors = validate_resolutions(raw, issues, "아무 지도")

    assert not errors
    by_id = {row.issue_id: row for row in rows}
    assert by_id["methods-01"].status == "resolved"
    assert by_id["methods-02"].status == "cannot_determine"


def test_rerevision_summary_flags_unresolved_majors():
    from media_review.rerevision import RevisionResolution

    rows = [
        RevisionResolution("m-01", "방법", "major", "claim", "unresolved", "", "이유"),
        RevisionResolution("m-02", "방법", "minor", "claim2", "resolved", "q", "이유2"),
    ]
    summary = rerevision_summary(rows)
    assert "미해소" in summary
    assert "추가 수정이 필요" in summary


def test_revision_agent_repairs_invalid_output_then_returns_resolutions():
    issue = OriginalIssue("methods-01", "방법", "major", "표본 편향", "편의표집")
    new_dossier = "무작위 표집으로 전환했다."
    invalid = "이것은 JSON이 아닙니다 {broken"
    valid = json.dumps({
        "resolutions": [{
            "issue_id": "methods-01", "status": "resolved",
            "evidence_quote": "무작위 표집으로 전환했다", "rationale": "개선됨",
        }]
    }, ensure_ascii=False)

    class RepairingLlm:
        def __init__(self):
            self.calls = 0

        def chat(self, *_args, **_kwargs):
            self.calls += 1
            return invalid if self.calls == 1 else valid

    llm = RepairingLlm()
    resolutions = RevisionAgent(llm).review(new_dossier, [issue])

    assert llm.calls == 2
    assert len(resolutions) == 1
    assert resolutions[0].status == "resolved"
