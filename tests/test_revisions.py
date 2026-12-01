import json

import pytest

from media_review.agents.revision_suggestion_agent import RevisionSuggestionAgent
from media_review.feedback import dismissed_ids, load_feedback, record
from media_review.models import Observation
from media_review.observations import render_revisions, validate_revisions


def observation(severity="major"):
    return Observation(severity, "과장된 결론", [1], "원문 근거 문장", "영향", "수정", "high")


def candidate(obs, **changes):
    row = {
        "target": {"page": 1, "quote": "원문 근거 문장"},
        "problem_type": "overclaim", "domain": "effects_journalism",
        "reason": "결론 과장", "revision_type": "rewrite",
        "proposed_text": "결론을 관련성으로 낮춘다", "priority": "critical",
        "needs_human_judgment": False,
        "evidence": [{"page": 1, "quote": "원문 근거 문장", "citation": "[p.999]"}],
        "needs_verification": False,
        "linked_observation_ids": [obs.observation_id, "unknown"],
    }
    row.update(changes)
    return row


def validate(rows, obs=None):
    obs = obs or observation()
    return validate_revisions(json.dumps({"revisions": rows}, ensure_ascii=False),
                              {1: "원문 근거 문장과 추가 설명"}, [obs])


def test_valid_revision_has_deterministic_citation_id_and_filtered_links():
    obs = observation()
    first, errors = validate([candidate(obs)])
    second, _ = validate([candidate(obs)])
    assert errors == {} and first[0]["id"] == second[0]["id"]
    assert first[0]["evidence"][0]["citation"] == "[p.1]"
    assert first[0]["linked_observation_ids"] == [obs.observation_id]


@pytest.mark.parametrize("change,category", [
    ({"evidence": []}, "revision_no_evidence"),
    ({"evidence": [{"page": 2, "quote": "원문 근거 문장"}]}, "revision_quote_mismatch"),
    ({"target": {"page": 1, "quote": "없는 문장"}}, "revision_target_mismatch"),
    ({"problem_type": "invented"}, "revision_schema_invalid"),
    ({"needs_verification": True}, "revision_schema_invalid"),
])
def test_invalid_revision_is_rejected(change, category):
    obs = observation()
    rows, errors = validate([candidate(obs, **change)], obs)
    assert rows == [] and errors == {category: 1}


def test_critical_requires_linked_major_observation():
    obs = observation("minor")
    rows, errors = validate([candidate(obs)], obs)
    assert rows == [] and errors == {"revision_priority_invalid": 1}


def test_agent_makes_at_most_one_call_and_skips_empty_observations():
    class LLM:
        calls = 0

        def chat(self, system, user, **kwargs):
            self.calls += 1
            assert "[p.1]" in user and "원문 근거 문장" in user
            return json.dumps({"revisions": [candidate(observation())]}, ensure_ascii=False)

    llm = LLM()
    agent = RevisionSuggestionAgent(llm)
    assert agent.suggest([], {1: "원문 근거 문장"}) == ([], {})
    assert llm.calls == 0
    rows, errors = agent.suggest([observation()], {1: "원문 근거 문장"})
    assert len(rows) == 1 and errors == {} and llm.calls == 1


def test_version_two_feedback_marks_disputed_revision_in_markdown(tmp_path):
    row = validate([candidate(observation())])[0][0]
    record(tmp_path, row["id"], "disputed", "not suitable", item_type="revision")
    assert json.loads((tmp_path / "human_feedback.json").read_text(encoding="utf-8"))["version"] == 2
    assert dismissed_ids(tmp_path) == set()
    assert "(이의)" in render_revisions([row], load_feedback(tmp_path))
    assert "[p.1]" in render_revisions([row])
