import json

from media_review.graph import chief_gate, dialogue
from media_review.budget import call_limit
from media_review.models import Observation, ReviewArtifact


SOURCE = {9: "첫 번째 문장.\n처치 문구에 출처 안내가 포함되었다.", 25: "추가 확인 문장."}
QUOTE = "처치 문구에 출처 안내가 포함되었다."


def target():
    obs = Observation("major", "처치 문구의 효과를 분리할 수 없다", [9], QUOTE,
                      "추정 해석이 달라진다", "자극물 차이를 명시하라", "high")
    review = ReviewArtifact("methods", "방법", "", {"reviewer": "B"}, [obs])
    return dialogue.make_target(review, obs, SOURCE)


def challenge(**overrides):
    return {"target": "O1", "stance": "dispute", "reason": "원문을 다시 확인했다",
            "evidence": {"page": 9, "quote": "처치 문구에   출처 안내가 포함되었다."}, **overrides}


def test_challenge_validation():
    rows = [challenge(target="O99"), challenge(evidence={"page": 25, "quote": SOURCE[25]}),
            challenge(evidence={"page": 9, "quote": "허위 근거"}),
            challenge(reason="應該檢查樣本"), challenge()]
    checked = []
    for row in rows:
        checked.extend(dialogue.check_challenges(json.dumps({"challenges": [row]}), {"O1": target()}))
    assert [row["rejected"] for row in checked] == [
        "unknown_target", "page_outside_input", "quote_not_found", "invalid_reason", None]
    assert [row["stance"] for row in checked] == ["unclear"] * 4 + ["dispute"]
    assert checked[-1]["evidence"]["quote"] == QUOTE
    assert dialogue.record(checked)[-1]["evidence"] == {"page": 9}


def test_challenge_cap_and_duplicate():
    targets = {"O%d" % i: target() for i in range(1, 14)}
    data = {"challenges": [challenge(target=oid) for oid in targets]}
    checked = dialogue.check_challenges(json.dumps(data), targets)
    assert sum(row["stance"] == "dispute" for row in checked) == 12
    assert checked[-1]["rejected"] == "item_limit"
    data["challenges"][1]["target"] = "O1"
    assert dialogue.check_challenges(json.dumps(data), targets)[1]["rejected"] == "duplicate_target"


def test_final_state():
    targets = {"O%d" % i: target() for i in range(1, 7)}
    challenges = [challenge(target=oid) for oid in targets]
    challenges[-1]["stance"] = "support"
    responses, revisions = dialogue.check_responses(json.dumps({"responses": [
        {"target": "O1", "action": "withdraw", "reason": "지적을 철회한다"},
        {"target": "O2", "action": "revise", "reason": "범위를 좁혔다",
         "revised_claim": "처치에 출처 안내가 함께 제시됐다", "evidence": {"page": 9, "quote": QUOTE}},
        {"target": "O3", "action": "maintain", "reason": "의견을 유지한다"},
        {"target": "O5", "action": "revise", "reason": "문구를 바꿨다",
         "revised_claim": "목적이 달라졌다", "evidence": {"page": 9, "quote": "위조 문구"}},
    ]}), targets, SOURCE, {})
    updated, statuses = dialogue.final_state(targets, challenges, responses, revisions)
    assert [row["status"] for row in statuses.values()] == [
        "withdrawn", "revised", "disputed", "disputed", "disputed", "unchanged"]
    assert updated["O1"] is None
    assert updated["O2"].claim == "처치에 출처 안내가 함께 제시됐다"
    assert responses[-1]["rejected"] == "quote_not_found"
    assert updated["O3"].confidence == "low"
    assert updated["O3"].observation_id == targets["O3"].observation.observation_id
    assert targets["O3"].observation.confidence == "high"


def test_chief_whitelist():
    def row(question, reviewer="B", pages=None):
        return {"reviewer": reviewer, "pages": pages or [9, 25], "question": question}

    raw = json.dumps({"decision": "followup", "followups": [
        row("다른 심사위원", reviewer="C"), row("목록 형태 심사위원", reviewer=["B"]),
        row("없는 쪽", pages=[10]),
        row("참과 일의 구별", pages=[True]), row("가" * 301),
        row("같은 질문"), row("같은  질문", reviewer="A", pages=[25, 9]),
        row("둘째 질문"), row("셋째 질문"), row("넷째 질문"),
    ]})
    accepted, rejected = chief_gate.check_plan(raw, {"A": (), "B": ()}, SOURCE)
    assert len(accepted) == 3
    assert [row["reason"] for row in rejected] == [
        "inactive_reviewer", "inactive_reviewer", "invalid_pages", "invalid_pages", "invalid_question",
        "duplicate_followup", "followup_limit"]
    accepted, rejected = chief_gate.check_plan(raw, ("A", "B"), SOURCE, accepted)
    assert [row["question"] for row in accepted] == ["넷째 질문"]


def test_chief_coverage_uses_section_ranges_and_report_check_ids():
    item = target()
    item.observation.check_id = "R1"
    pre = {
        "sections": [{"name": "연구 방법", "start_page": 8, "end_page": 10},
                     {"name": "논의", "start_page": 25, "end_page": 25}],
        "designs": [{"design": "experiment"}],
        "concern_checklist": [
            {"type": "처치 문구", "check_questions": ["처치 문구를 확인하라"]},
            {"type": "제외 흐름", "check_questions": ["제외 인원을 확인하라"]}],
        "report_checks": [{"id": "R1", "label": "무작위 배정", "status": "absent"},
                          {"id": "R2", "label": "제외 기준", "status": "absent"}],
    }
    summary = chief_gate.coverage([item.review], pre, SOURCE, [])
    assert [row["count"] for row in summary["sections"]] == [1, 0]
    assert summary["designs"] == ["experiment"]
    assert [row["type"] for row in summary["uncovered_concerns"]] == ["제외 흐름"]
    assert [row["id"] for row in summary["uncovered_report_checks"]] == ["R2"]


def test_budget_adds_a_second_pass_and_keeps_explicit_override():
    assert call_limit("balanced", "local") == 9
    # base + (challenge 3 + response 3) x 2 passes + gate x 2 + follow-up 3 + arbiter 1
    assert call_limit("balanced", "local", graph=True) == 27
    assert call_limit("precise", "cross_full", graph=True) == 32
    # With no follow-up loop the gate is not asked: base + challenge + response + arbiter
    assert call_limit("balanced", "local", graph=True, graph_max_loops=0) == 9 + 3 + 3 + 1
    assert call_limit("balanced", "local", override=5, graph=True) == 5
