import json

from media_review.agents.reviewer_agents import ReviewerAgent
from media_review.models import Observation, ReviewArtifact
from media_review.preprocess import build_pre
from media_review.trace import build_trace, capture_attempt, input_candidates
from test_reviewers_v2 import ScriptedLlm, _obs
from v2_stub import make_paper


def test_trace_preserves_rejected_raw_and_unraised_source_candidates():
    paper = make_paper()
    pre = build_pre(paper)
    reply = {"observations": [_obs("methods", "실제 방법 확인", 3, "N = 412", refs=["S2"]),
                              _obs("methods", "없는 구절 지적", 3, "invented quote")]}
    agent = ReviewerAgent(ScriptedLlm(reply), "B", profile="full")
    outcome = agent.review(paper, pre, {"map": {}, "claims": []})
    reviews = agent.artifacts(outcome)
    trace = build_trace(reviews, reviews, {"status": "completed", "audit": []}, [])
    assert outcome["llm_calls"] == 1
    good, bad = trace["candidates"]
    assert good["validation"]["status"] == "kept"
    assert good["final"]["observation_ids"]
    assert bad["raw"]["evidence_quote"] == "invented quote"
    assert bad["validation"]["status"] == "rejected"
    assert "인용문" in bad["validation"]["reasons"][0]
    assert not bad["input"]["quote_in_input"]
    source = next(r for r in trace["inputs"][0]["candidates"] if r["source_id"] == "S2")
    assert source["generated_candidate_ids"] == [good["candidate_id"]]
    assert any(not r["generated_candidate_ids"] for r in trace["inputs"][0]["candidates"])
    # Metadata is cache-safe and recreates exactly the same lineage.
    cached = [ReviewArtifact(r.agent_id, r.title, r.content, json.loads(json.dumps(r.metadata)), r.observations)
              for r in reviews]
    assert build_trace(cached, cached, {"status": "completed", "audit": []}, []) == trace


def test_trace_separates_reference_presence_from_source_coverage():
    pre = {"numeric_consistency_candidates": [{"id": "NC1", "pages": [1, 2], "evidence": [
        {"page": 1, "quote": "12 runs"}, {"page": 2, "quote": "14 runs"}]}]}
    source = input_candidates(pre, {}, "NC1 supplied", "[p.1] 12 runs", [1])[0]
    assert source["reference_in_prompt"]
    assert source["coverage"] == "partial" and source["evidence_in_input"] == [True, False]


def test_trace_repair_keeps_malformed_attempt():
    paper = make_paper()
    agent = ReviewerAgent(ScriptedLlm("not json", {"observations": [
        _obs("methods", "설계 확인", 3, "N = 412", refs=["S2"])]}), "B", profile="full")
    outcome = agent.review(paper, build_pre(paper), {"map": {}, "claims": []})
    rows = outcome["trace"]["candidates"]
    assert rows[0]["raw"] == "not json" and rows[0]["superseded_by_repair"]
    assert rows[1]["candidate_id"].endswith("repair:O1")
    assert rows[1]["validation"]["status"] == "kept"


def test_trace_merge_audit_drop_and_revision_links():
    paper = make_paper()
    obs = _obs("methods", "분석 집합 설명 확인", 3, "N = 412", refs=["S2"])
    agent = ReviewerAgent(ScriptedLlm({"observations": [obs, dict(obs)]}), "B", profile="full")
    outcome = agent.review(paper, build_pre(paper), {"map": {}, "claims": []})
    reviews = agent.artifacts(outcome)
    oid = outcome["rows"][0][1].observation_id
    trace = build_trace(reviews, reviews, {"status": "completed"},
                        [{"id": "rev1", "linked_observation_ids": [oid]}])
    assert len(trace["candidates"]) == 2
    assert all(r["merge"]["representative_ids"] == [oid] and r["merge"]["records"]
               for r in trace["candidates"])
    assert all(r["final"]["revision_ids"] == ["rev1"] for r in trace["candidates"])
    dropped = build_trace(reviews, [], {"status": "completed", "audit": [
        {"observation_id": oid, "action": "drop", "reason": "근거 부족"}]}, [])
    assert all(r["final"]["status"] == "audit_drop" for r in dropped["candidates"])


def test_trace_links_verified_observation_new_id():
    original = Observation("verify", "설정 확인", [1], "source", "impact", "action", "medium")
    verified = Observation("minor", original.claim, [1], "source", "checked", "action", "medium")
    record = {"candidate_id": "B:1:first:O1", "raw": {"claim": original.claim},
              "validation": {"status": "kept", "reasons": [], "observation_ids": [original.observation_id]}}
    review = ReviewArtifact("methods", "B", "", {"trace": {"reviewer": "B", "candidates": [record]}}, [original])
    final = ReviewArtifact("verification_round", "editorial", "", {}, [verified])
    trace = build_trace([review], [final], {"verdicts": [{"observation_id": original.observation_id,
                                                       "verdict": "minor"}]}, [])
    assert trace["candidates"][0]["final"]["observation_ids"] == [verified.observation_id]


def test_source_recheck_prompt_has_parser_compatible_example():
    from media_review.prompts import SOURCE_RECHECK_PROMPT
    prompt = SOURCE_RECHECK_PROMPT.format(items='[]', source='[p.1] source')
    example = json.loads(prompt.split("형식: ", 1)[1].split("<항목>", 1)[0].strip())
    assert set(example["items"][0]) >= {"id", "verdict", "pages", "evidence_quote", "reason"}
    assert "[p.1] source" in prompt


def test_diagnostic_handles_malformed_refs_without_crashing():
    paper = make_paper()
    obs = _obs("methods", "설계 확인", 3, "문항을 번안하여 사용하였다")
    obs["refs"] = 123
    agent = ReviewerAgent(ScriptedLlm({"observations": [obs]}), "B", profile="full")
    outcome = agent.review(paper, build_pre(paper), {"map": {}, "claims": []})
    reviews = agent.artifacts(outcome)
    trace = build_trace(reviews, reviews, {}, [])
    assert trace["candidates"][0]["raw"]["refs"] == 123
    assert trace["candidates"][0]["final"]["status"] == "retained"


ZH = "这项研究的样本量不足以支持因果推断的结论"


def _zh(obs):
    return dict(obs, claim=ZH, impact=ZH, action=ZH)


def test_language_gate_retries_once_and_normal_calls_stay_one():
    paper = make_paper()
    good = _obs("methods", "설계 확인", 3, "N = 412", refs=["S2"])
    clean = ReviewerAgent(ScriptedLlm({"observations": [good]}), "B", profile="full")
    assert clean.review(paper, build_pre(paper), {"map": {}, "claims": []})["llm_calls"] == 1
    llm = ScriptedLlm({"observations": [_zh(good)]}, {"observations": [good]})
    agent = ReviewerAgent(llm, "B", profile="full")
    outcome = agent.review(paper, build_pre(paper), {"map": {}, "claims": []})
    assert outcome["llm_calls"] == 2 and len(outcome["rows"]) == 1
    assert "Korean" in llm.calls[-1]["user"]
    rows = outcome["trace"]["candidates"]
    assert rows[0]["superseded_by_language_retry"]
    assert rows[-1]["candidate_id"].endswith("language_retry:O1")
    assert rows[-1]["validation"]["status"] == "kept"


def test_language_gate_marks_persistent_failures_and_drops_them():
    paper = make_paper()
    good = _obs("methods", "설계 확인", 3, "N = 412", refs=["S2"])
    bad = {"observations": [_zh(good)]}
    agent = ReviewerAgent(ScriptedLlm(bad, bad, bad), "B", profile="full")
    outcome = agent.review(paper, build_pre(paper), {"map": {}, "claims": []})
    assert outcome["llm_calls"] == 2 and outcome["rows"] == []
    last = outcome["trace"]["candidates"][-1]
    assert last["validation"]["status"] == "language_error"
    assert last["validation"]["observation_ids"]
    assert any(f["category"] == "output_language_error" for f in agent.validation_failures)


def test_language_gate_ignores_hanja_in_evidence_quote():
    from media_review.models import Observation
    from media_review.observations import observation_has_chinese
    obs = Observation("minor", "한국어 주장", [1], "大韓民國 憲法 第一條", "한국어 영향", "한국어 조치", "high")
    assert not observation_has_chinese(obs)
    assert observation_has_chinese(Observation("minor", ZH, [1], "q", "영향", "조치", "high"))
