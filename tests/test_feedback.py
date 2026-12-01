import json

from media_review.feedback import (
    dismissed_ids, feedback_digest, load_feedback, record,
    render_feedback_section,
)
from media_review.models import Observation, ReviewArtifact
from media_review.rules import deterministic_decision


def _major(claim):
    return Observation(
        severity="major", claim=claim, pages=[1],
        evidence_quote="근거 문장", impact="영향", action="조치",
        confidence="high",
    )


def test_observation_id_is_stable_and_content_derived():
    first, second = _major("동일한 지적"), _major("동일한 지적")
    assert first.observation_id == second.observation_id
    assert first.observation_id != _major("다른 지적").observation_id
    # as_dict must stay constructor-compatible for cached-run reloads.
    assert Observation(**first.as_dict()).observation_id == first.observation_id


def test_disputed_observation_stops_driving_the_verdict(tmp_path):
    rows = [_major("문제 1"), _major("문제 2"), _major("문제 3")]
    review = ReviewArtifact("argument", "구조·논증 분석가", "내용", observations=rows)
    majors, decision = deterministic_decision([review])
    assert len(majors) == 3 and decision == "재검토 권고"

    record(tmp_path, rows[0].observation_id, "disputed", note="측정 오해")
    assert dismissed_ids(tmp_path) == {rows[0].observation_id}
    majors, decision = deterministic_decision(
        [review], dismissed_ids=dismissed_ids(tmp_path)
    )
    assert len(majors) == 2 and decision == "대폭 수정"


def test_accepted_feedback_does_not_dismiss(tmp_path):
    row = _major("문제")
    record(tmp_path, row.observation_id, "accepted", note="동의함")
    assert dismissed_ids(tmp_path) == set()
    assert load_feedback(tmp_path)[row.observation_id]["status"] == "accepted"


def test_digest_changes_with_feedback_so_completed_runs_resynthesize(tmp_path):
    row = _major("문제")
    assert feedback_digest(tmp_path) == "none"
    record(tmp_path, row.observation_id, "disputed")
    changed = feedback_digest(tmp_path)
    assert changed != "none"
    record(tmp_path, row.observation_id, "accepted")
    assert feedback_digest(tmp_path) != changed


def test_corrupt_feedback_file_is_ignored_not_fatal(tmp_path):
    (tmp_path / "human_feedback.json").write_text("{ broken", encoding="utf-8")
    assert load_feedback(tmp_path) == {}
    assert dismissed_ids(tmp_path) == set()


def test_feedback_section_renders_recorded_notes(tmp_path):
    row = _major("표본 설명 누락")
    record(tmp_path, row.observation_id, "disputed", note="부록에 있음")
    index = json.loads(json.dumps(
        [dict(observation_id=row.observation_id, **row.as_dict())]
    ))
    rendered = render_feedback_section(tmp_path, index)
    assert "부록에 있음" in rendered
    assert "표본 설명 누락" in rendered
