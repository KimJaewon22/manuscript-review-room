"""The chief proposes merges and rulings; the code decides what may actually happen.
No langgraph needed: these are pure functions, so they also run on Python 3.9."""
import json

from media_review.graph import chief_arbiter as arb
from media_review.models import Observation, ReviewArtifact

PAGES = {2: "표본 제외 기준이 조건별로 보고되지 않았다. 참여자 수는 338명이다.",
         3: "설문은 2023년 5월에 수집하였다. 응답률은 보고되지 않았다.",
         9: "적합성과 신뢰성은 노출 뒤 같은 질문지에서 측정되었다."}


def obs(claim, page=2, severity="major", confidence="high", quote=None):
    return Observation(severity, claim, [page], quote or PAGES[page][:20], "영향", "조치", confidence)


def build(rows, final=None, challenges=None):
    review = ReviewArtifact("theory", "이론 심사위원", "", metadata={"reviewer": "A"}, observations=list(rows))
    return review, arb.make_items([review], {"final": final or {}, "challenges": challenges or []}, PAGES)


def dispute(item_obs, oid="O1", reason="근거가 약하다"):
    final = {oid: {"status": "disputed", "observation_id": item_obs.observation_id,
                   "original_id": item_obs.observation_id, "confidence_before": "high"}}
    return final, [{"target": oid, "stance": "dispute", "reason": reason}]


def decide(items, **payload):
    return arb.check_decisions(json.dumps(payload, ensure_ascii=False), items, PAGES)


def test_strengths_are_not_offered_to_the_chief():
    review, items = build([obs("표본 제외 흐름이 보고되지 않았다"), obs("설계가 좋다", severity="strength")])
    assert [i.id for i in items] == ["F1"]


def test_a_valid_merge_removes_only_the_less_severe_duplicate_and_keeps_the_ids():
    a = obs("표본 제외 흐름이 조건별로 보고되지 않았다")
    b = obs("표본 제외 흐름이 보고되지 않았다", severity="minor", confidence="medium")
    review, items = build([a, b])
    merges, rulings, rejected = decide(
        items, merges=[{"keep": "F1", "merged": ["F2"], "reason": "같은 문제를 두 번 지적했다"}])
    assert merges and not rejected
    arb.apply(merges, rulings, items)
    assert review.observations == [a]                       # kept finding untouched: id, quote, pages
    assert review.metadata["chief_merged"][a.observation_id] == [b.observation_id]


def test_merges_that_could_lose_a_real_finding_are_refused():
    a = obs("표본 제외 흐름이 보고되지 않았다", page=2)
    unrelated = obs("측정 시점이 처치 이후라서 인과 해석이 어렵다", page=9)
    _, items = build([a, unrelated])
    refused = decide(items, merges=[{"keep": "F1", "merged": ["F2"], "reason": "비슷하다"}])[2]
    assert refused[0]["reason"] == "no_shared_page"

    minor = obs("표본 제외 흐름이 보고되지 않았다", severity="minor")
    more_severe = obs("표본 제외 흐름이 조건별로 보고되지 않았다", severity="major")
    _, items = build([minor, more_severe])
    refused = decide(items, merges=[{"keep": "F1", "merged": ["F2"], "reason": "비슷하다"}])[2]
    assert refused[0]["reason"] == "member_more_severe"

    other_topic = obs("조사 시점이 2023년이라 최신 상황을 반영하지 못한다", page=2)
    _, items = build([a, other_topic])
    refused = decide(items, merges=[{"keep": "F1", "merged": ["F2"], "reason": "비슷하다"}])[2]
    assert refused[0]["reason"] == "not_similar"


def test_a_finding_can_be_merged_only_once_and_unknown_ids_are_ignored():
    rows = [obs("표본 제외 흐름이 보고되지 않았다"),
            obs("표본 제외 흐름이 조건별로 보고되지 않았다", severity="minor"),
            obs("표본 제외 흐름이 설명되지 않았다", severity="minor")]
    _, items = build(rows)
    merges, _, rejected = decide(items, merges=[
        {"keep": "F1", "merged": ["F2"], "reason": "중복"},
        {"keep": "F3", "merged": ["F2"], "reason": "중복"},
        {"keep": "F1", "merged": ["F9"], "reason": "없는 지적"}])
    assert len(merges) == 1
    assert [r["reason"] for r in rejected] == ["already_merged", "unknown_or_repeated_member"]


def test_rulings_only_apply_to_findings_that_were_actually_disputed():
    review, items = build([obs("표본 제외 흐름이 보고되지 않았다")])
    _, rulings, rejected = decide(items, rulings=[{
        "target": "F1", "decision": "dismiss", "reason": "틀렸다",
        "evidence": {"page": 2, "quote": "표본 제외 기준이"}}])
    assert not rulings and rejected[0]["reason"] == "not_disputed"


def test_dismissal_and_upholding_need_a_quote_that_really_is_on_the_page():
    target = obs("표본 제외 흐름이 보고되지 않았다")
    final, challenges = dispute(target)
    review, items = build([target], final, challenges)
    bad = [{"target": "F1", "decision": "dismiss", "reason": "틀렸다",
            "evidence": {"page": 2, "quote": "원문에 없는 문장"}},
           {"target": "F1", "decision": "dismiss", "reason": "틀렸다",
            "evidence": {"page": 9, "quote": "적합성과"}}]          # real quote, but not this finding's page
    for row in bad:
        _, rulings, rejected = decide(items, rulings=[row])
        assert not rulings and rejected
    _, rulings, _ = decide(items, rulings=[{
        "target": "F1", "decision": "dismiss", "reason": "틀렸다",
        "evidence": {"page": 2, "quote": "표본 제외 기준이 조건별로"}}])
    assert rulings and rulings[0]["page"] == 2


def test_uphold_restores_the_confidence_the_dispute_had_lowered():
    target = obs("표본 제외 흐름이 보고되지 않았다", confidence="low")      # lowered by the dispute
    final, challenges = dispute(target)
    review, items = build([target], final, challenges)
    _, rulings, _ = decide(items, rulings=[{
        "target": "F1", "decision": "uphold", "reason": "근거가 유효하다",
        "evidence": {"page": 2, "quote": "표본 제외 기준이"}}])
    arb.apply([], rulings, items)
    assert review.observations[0].confidence == "high"
    assert review.observations[0].observation_id == target.observation_id   # verdicts keyed on it still match


def test_dismiss_removes_and_downgrade_leaves_the_finding_low():
    one = obs("표본 제외 흐름이 보고되지 않았다")
    two = obs("응답률이 보고되지 않았다", page=3, confidence="low")
    final, challenges = dispute(one, "O1")
    final2, challenges2 = dispute(two, "O2")
    review, items = build([one, two], {**final, **final2}, challenges + challenges2)
    _, rulings, _ = decide(items, rulings=[
        {"target": "F1", "decision": "dismiss", "reason": "틀렸다",
         "evidence": {"page": 2, "quote": "표본 제외 기준이"}},
        {"target": "F2", "decision": "downgrade", "reason": "근거가 약하다"}])
    removed = arb.apply([], rulings, items)
    assert removed == {"F1"} and review.observations == [two] and two.confidence == "low"


def test_garbage_and_limits_never_raise_and_change_nothing():
    review, items = build([obs("표본 제외 흐름이 보고되지 않았다")])
    for raw in ("not json", "[]", '{"merges": "x", "rulings": 3}', "", "null"):
        merges, rulings, _ = arb.check_decisions(raw, items, PAGES)
        assert merges == [] and rulings == []
    assert len(review.observations) == 1


def test_the_record_keeps_ids_and_reasons_but_no_source_quotes():
    a = obs("표본 제외 흐름이 조건별로 보고되지 않았다")
    b = obs("표본 제외 흐름이 보고되지 않았다", severity="minor")
    _, items = build([a, b])
    merges, rulings, rejected = decide(items, merges=[{"keep": "F1", "merged": ["F2"], "reason": "같은 문제"}])
    text = json.dumps(arb.record(merges, rulings, rejected, items), ensure_ascii=False)
    assert a.observation_id in text and "같은 문제" in text
    assert a.evidence_quote not in text and PAGES[2][:15] not in text


def test_the_prompt_sends_excerpts_only_for_disputed_findings():
    target = obs("표본 제외 흐름이 보고되지 않았다")
    other = obs("응답률이 보고되지 않았다", page=3)
    final, challenges = dispute(target)
    _, items = build([target, other], final, challenges)
    rows = json.loads(arb.prompt(items).splitlines()[-1])
    assert rows[0]["excerpts"] and rows[0]["dispute_reasons"] == ["근거가 약하다"]
    assert rows[1]["excerpts"] == {} and rows[1]["disputed"] is False
