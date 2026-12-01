import json

from media_review.agents import ArgumentAgent
from media_review.evaluation import (
    DEFAULT_QUALITY_THRESHOLDS, quality_flags, render_quality_section,
)
from media_review.models import Chunk
from media_review.observations import classify_validation_error


def test_quality_flags_fire_only_below_threshold():
    passing = dict(DEFAULT_QUALITY_THRESHOLDS)
    assert quality_flags(passing) == []
    failing = dict(passing, citation_validity=0.5)
    flags = quality_flags(failing)
    assert [flag["metric"] for flag in flags] == ["citation_validity"]
    assert flags[0]["threshold"] == DEFAULT_QUALITY_THRESHOLDS["citation_validity"]


def test_thresholds_are_overridable():
    result = dict(DEFAULT_QUALITY_THRESHOLDS, citation_validity=0.5)
    assert quality_flags(result, {"citation_validity": 0.4}) == []


def test_missing_metric_does_not_flag():
    assert quality_flags({}) == []


def test_quality_section_lists_invalid_pages():
    result = dict(
        DEFAULT_QUALITY_THRESHOLDS,
        citation_validity=0.5, invalid_cited_pages=[99], page_count=10,
        valid_cited_pages=[1, 2],
    )
    rendered = render_quality_section(result, quality_flags(result))
    assert "99" in rendered
    assert "사람 확인이 필요한 항목" in rendered


def test_error_categories_are_distinguishable():
    assert classify_validation_error("유효한 JSON 객체가 아님") == "json_invalid"
    assert classify_validation_error("1번 페이지 오류") == "page_invalid"
    assert (
        classify_validation_error("1번 근거 인용문이 입력에 없음") == "quote_not_found"
    )
    assert (
        classify_validation_error("1번 근거 인용문이 지정 페이지에 없음")
        == "quote_page_mismatch"
    )


def test_specialist_records_categorised_validation_failures():
    fabricated = (
        '{"observations":[{"severity":"major","claim":"없는 근거","pages":[1],'
        '"evidence_quote":"원문에 없는 문장","impact":"영향","action":"조치",'
        '"confidence":"high"}]}'
    )

    class AlwaysFabricatingLlm:
        def chat(self, *_args, **_kwargs):
            return fabricated

    chunk = Chunk("C1", [1], "실제 근거 문장", {1: "실제 근거 문장"})
    agent = ArgumentAgent(AlwaysFabricatingLlm())
    artifact = agent.review("지도 [p.1]\n실제 근거 문장", [chunk], mode="fast")
    failures = artifact.metadata["validation_failures"]
    assert artifact.observations == []
    # One rejection from the first attempt, one from the failed repair.
    assert len(failures) == 2
    assert {failure["category"] for failure in failures} == {"quote_not_found"}
    assert [failure["attempt"] for failure in failures] == ["first", "repair"]
    assert not any(failure["recovered"] for failure in failures)


def test_successful_repair_is_marked_recovered():
    invalid = (
        '{"observations":[{"severity":"major","claim":"없는 근거","pages":[1],'
        '"evidence_quote":"원문에 없는 문장","impact":"영향","action":"조치",'
        '"confidence":"high"}]}'
    )
    valid = (
        '{"observations":[{"severity":"major","claim":"검증된 오류","pages":[1],'
        '"evidence_quote":"실제 근거 문장","impact":"영향","action":"조치",'
        '"confidence":"high"}]}'
    )

    class RepairingLlm:
        def __init__(self):
            self.calls = 0

        def chat(self, *_args, **_kwargs):
            self.calls += 1
            return invalid if self.calls == 1 else valid

    chunk = Chunk("C1", [1], "실제 근거 문장", {1: "실제 근거 문장"})
    artifact = ArgumentAgent(RepairingLlm()).review(
        "지도 [p.1]\n실제 근거 문장", [chunk], mode="fast"
    )
    failures = artifact.metadata["validation_failures"]
    assert len(artifact.observations) == 1
    assert len(failures) == 1 and failures[0]["recovered"] is True


def test_evidence_trace_exposes_stable_ids(tmp_path):
    from media_review.models import Observation, ReviewArtifact
    from media_review.observations import render_evidence_trace

    row = Observation(
        "major", "지적", [1], "근거", "영향", "조치", "high"
    )
    rendered = render_evidence_trace(
        [ReviewArtifact("argument", "구조·논증 분석가", "내용", observations=[row])]
    )
    assert row.observation_id in rendered
    assert rendered.startswith("| ID |")
    # Header, separator, one data row.
    assert len(rendered.splitlines()) == 3
    json.dumps(row.as_dict())  # stays serialisable for the run cache
