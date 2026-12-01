from media_review.agents.disagreement_agent import DisagreementAgent
from media_review.models import Chunk, Observation, ReviewArtifact
from media_review.rules import (
    deterministic_decision, detect_disagreements, render_disagreements,
    unresolved_disagreement_count,
)


def _review(agent_id, title, *rows):
    return ReviewArtifact(agent_id, title, "text", observations=list(rows))


def test_detect_disagreements_finds_overlapping_opposite_valence():
    strength = Observation("strength", "잘 설계됨", [3], "근거1", "영향", "조치", "high")
    major = Observation("major", "설계 결함", [3, 4], "근거2", "영향", "조치", "high")
    reviews = [
        _review("methods", "방법·통계 분석가", strength),
        _review("argument", "구조·논증 분석가", major),
    ]

    clusters = detect_disagreements(reviews)

    assert len(clusters) == 1
    cluster = clusters[0]
    assert cluster["pages"] == [3]
    assert {item["agent"] for item in cluster["items"]} == {
        "방법·통계 분석가", "구조·논증 분석가",
    }


def test_detect_disagreements_ignores_same_valence_and_non_overlapping_pages():
    major_a = Observation("major", "결함1", [1], "근거1", "영향", "조치", "high")
    major_b = Observation("major", "결함2", [1], "근거2", "영향", "조치", "high")
    strength_far = Observation("strength", "강점", [9], "근거3", "영향", "조치", "high")
    reviews = [
        _review("methods", "방법", major_a),
        _review("argument", "논증", major_b, strength_far),
    ]
    assert detect_disagreements(reviews) == []


def test_detect_disagreements_ignores_same_agent_conflicts():
    strength = Observation("strength", "강점", [2], "근거1", "영향", "조치", "high")
    minor = Observation("minor", "문제", [2], "근거2", "영향", "조치", "high")
    reviews = [_review("methods", "방법", strength, minor)]
    assert detect_disagreements(reviews) == []


def test_render_disagreements_formats_clusters_and_handles_empty():
    assert render_disagreements([]) == "발견된 리뷰어 불일치 없음"
    clusters = detect_disagreements([
        _review(
            "methods", "방법",
            Observation("strength", "강점", [5], "근거1", "영향", "조치", "high"),
        ),
        _review(
            "argument", "논증",
            Observation("major", "결함", [5], "근거2", "영향", "조치", "high"),
        ),
    ])
    rendered = render_disagreements(clusters)
    assert "불일치 #1" in rendered and "p.5" in rendered
    assert "방법" in rendered and "논증" in rendered


def test_unresolved_disagreement_count_reads_controlled_phrase():
    content = (
        "### 불일치 #1 조정\n- 판정: 판단 보류\n\n"
        "### 불일치 #2 조정\n- 판정: A 리뷰어 판단 지지\n"
    )
    assert unresolved_disagreement_count(content) == 1
    assert unresolved_disagreement_count("완전히 해결됨") == 0


def test_iron_rule_escalates_decision_when_unresolved():
    reviews = []  # zero majors -> would otherwise be 소폭 수정
    majors, decision = deterministic_decision(reviews, unresolved_disagreements=0)
    assert decision == "소폭 수정"

    majors, decision = deterministic_decision(reviews, unresolved_disagreements=1)
    assert decision == "대폭 수정"
    assert any("불일치 조정 미해결" in item for item in majors)


def test_iron_rule_never_downgrades_an_already_worse_decision():
    many_majors = [
        Observation("major", "문제%d" % i, [1], "근거", "영향", "조치", "high")
        for i in range(3)
    ]
    reviews = [_review("methods", "방법", *many_majors)]
    majors, decision = deterministic_decision(reviews, unresolved_disagreements=5)
    assert decision == "재검토 권고"


def test_disagreement_agent_only_sends_disputed_pages_to_the_llm():
    chunks = [
        Chunk("C001", [3], "page three text", {3: "page three text"}),
        Chunk("C002", [9], "unrelated far page", {9: "unrelated far page"}),
    ]
    clusters = [{
        "pages": [3],
        "agents": ["A", "B"],
        "items": [
            {"agent": "A", "severity": "strength", "claim": "c1", "evidence_quote": "q1"},
            {"agent": "B", "severity": "major", "claim": "c2", "evidence_quote": "q2"},
        ],
    }]

    class RecordingLlm:
        def __init__(self):
            self.last_prompt = None

        def chat(self, _system, prompt, **_kwargs):
            self.last_prompt = prompt
            return "### 불일치 #1 조정\n- 판정: 판단 보류\n"

    llm = RecordingLlm()
    artifact = DisagreementAgent(llm).resolve("dossier", clusters, chunks)

    assert "page three text" in llm.last_prompt
    assert "unrelated far page" not in llm.last_prompt
    assert artifact.agent_id == "disagreement_resolution"
    assert "판단 보류" in artifact.content
