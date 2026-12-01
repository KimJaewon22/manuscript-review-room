"""v2 stage 3: reviewers A/B/C replace the five specialists, the literature
synthesis and the novelty call."""

import json

import pytest

import v2_stub
from media_review.agents import reviewer_agents
from media_review.agents.reviewer_agents import (
    ReviewerAgent, chunk_pages, novelty_artifact, reviewer_keys, select_pages,
)
from media_review.models import Observation, ReviewArtifact
from media_review.preprocess import build_pre
from media_review.rules import detect_disagreements
from v2_stub import READER_REPLY, make_paper, run

LEGACY_IDS = {"argument", "theory", "methods", "evidence", "industry"}


@pytest.fixture
def paper():
    return make_paper()


@pytest.fixture
def pre(paper):
    value = build_pre(paper)
    value["lit_hits"] = [{"id": "L1", "document_id": "lib1", "title": "뉴스 신뢰 연구",
                          "year": 2024, "chunk_id": "C001", "pages": "p.1", "score": 1.0,
                          "snippet": "알고리즘 추천과 뉴스 신뢰"}]
    return value


@pytest.fixture
def reading():
    return {"map": dict(READER_REPLY["map"]), "summary": READER_REPLY["summary"],
            "claims": [{"id": "K1", "text": "알고리즘 추천 이용은 뉴스 신뢰를 높인다",
                        "pages": [4], "support": ["S5"]}]}


def _obs(lens, claim, page, quote, severity="major", refs=()):
    return {"lens": lens, "severity": severity, "claim": claim, "pages": [page],
            "evidence_quote": quote, "impact": "결론 범위", "action": "서술 수정",
            "confidence": "high", "refs": list(refs)}


class ScriptedLlm:
    def __init__(self, *replies):
        self.replies = [r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)
                        for r in replies]
        self.calls = []

    def chat(self, system, user, max_tokens=None, json_mode=False, **_kwargs):
        self.calls.append({"user": user, "max_tokens": max_tokens, "json_mode": json_mode})
        return self.replies.pop(0) if self.replies else '{"observations": []}'


def test_fast_runs_two_reviewers_and_folds_c_into_a(pre, paper, reading):
    assert reviewer_keys("fast") == ("A", "B")
    assert reviewer_keys("balanced") == reviewer_keys("precise") == ("A", "B", "C")
    llm = ScriptedLlm()
    agent = ReviewerAgent(llm, "A", mode="fast", fields=("platform-algorithm",))
    assert agent.lenses == ("argument", "theory", "industry")
    agent.review(paper, pre, reading)
    prompt = llm.calls[0]["user"]
    assert "<분야 루브릭>" in prompt and "플랫폼·알고리즘" in prompt
    assert "L1 문헌ID=lib1" in prompt          # lit_hits feed A (novelty absorbed)
    assert "K1 알고리즘 추천" in prompt         # reader claim cards
    balanced_a = ReviewerAgent(ScriptedLlm(), "A", mode="balanced")
    assert balanced_a.lenses == ("argument", "theory")


def test_local_profile_reads_deterministic_pages_only(pre, paper, reading):
    assert select_pages(paper, pre, reviewer_agents.REVIEWERS["B"]["sections"]) == [3, 4]
    llm = ScriptedLlm()
    outcome = ReviewerAgent(llm, "B", mode="fast").review(paper, pre, reading)
    prompt = llm.calls[0]["user"]
    assert "\n[p.3]\n" in prompt and "\n[p.4]\n" in prompt and "\n[p.2]\n" in prompt
    assert set(outcome["input"]["pages"]) == {1, 2, 3, 4, 5} and llm.calls[0]["max_tokens"] == 600
    assert "S5 [p.4] beta" in prompt and "R1 " in prompt   # stats + report checks
    full = ScriptedLlm()
    ReviewerAgent(full, "B", mode="fast", profile="full").review(paper, pre, reading)
    assert "\n[p.2]\n" in full.calls[0]["user"] and full.calls[0]["max_tokens"] == 2000


def test_reviewer_b_includes_appendix_and_count_candidates(paper, reading):
    paper.page_texts[7] = "Appendix\nTable A2: supplementary count of 14 runs."
    paper.page_count = 7
    pre = build_pre(paper)
    pre["numeric_consistency_candidates"] = [{
        "id": "NC1", "unit": "runs", "pages": [4, 7],
        "main_text": [{"value": 12, "page": 4}],
        "table_figure_appendix": [{"value": 14, "page": 7}],
    }]
    assert 7 in select_pages(paper, pre, reviewer_agents.REVIEWERS["B"]["sections"])
    llm = ScriptedLlm({"observations": []})
    ReviewerAgent(llm, "B", mode="fast", profile="full").review(paper, pre, reading)
    prompt = llm.calls[0]["user"]
    assert "[p.7]" in prompt and "NC1 candidate: runs" in prompt
    assert "table/figure/appendix" in prompt


def test_reviewer_b_local_chunk_keeps_appendix_pages_under_input_cap(paper, reading):
    paper.page_texts[3] = "Methods\n" + ("method detail " * 500)
    paper.page_texts[4] = "Results\n" + ("result detail " * 500)
    paper.page_texts[7] = "Appendix\nTable A2: supplementary run details."
    paper.page_count = 7
    pre = build_pre(paper)
    llm = ScriptedLlm({"observations": []})
    outcome = ReviewerAgent(llm, "B", mode="fast", profile="local").review(
        paper, pre, reading
    )
    assert 7 in outcome["input"]["pages"]
    assert "[p.7]" in llm.calls[0]["user"]


def test_reviewer_b_includes_supplement_table_after_reference_section():
    pages = {1: "Methods\nA local method description.",
             2: "References\nCitation entry.",
             3: "Table 1: Supplementary run details."}
    paper = v2_stub.make_paper()
    paper.page_texts = pages
    paper.page_count = 3
    pre = {"sections": [
        {"name": "method", "start_page": 1, "end_page": 1},
        {"name": "references", "start_page": 2, "end_page": 3},
    ]}
    selected = select_pages(paper, pre, reviewer_agents.REVIEWERS["B"]["sections"])
    assert selected == [1, 3]


def test_chunk_caps_bound_local_calls_and_record_cuts(paper, monkeypatch):
    pages = sorted(paper.page_texts)
    chunks, cuts = chunk_pages(paper, pages, 160, 2)
    assert len(chunks) == 2 and cuts                # overflow reported, not hidden
    for _pages, text in chunks:
        assert len(text) <= 160
    monkeypatch.setattr(reviewer_agents, "LOCAL_CHUNK_CHARS", 160)
    pre = build_pre(paper)
    reading = {"map": {}, "claims": []}
    calls = {}
    for mode in ("fast", "balanced", "precise"):
        llm = ScriptedLlm()
        outcome = ReviewerAgent(llm, "B", mode=mode).review(paper, pre, reading)
        calls[mode] = len(llm.calls)
        assert outcome["llm_calls"] == len(llm.calls)
    assert calls["fast"] == 1 and 1 < calls["balanced"] <= 3 and calls["precise"] <= 4


def test_b_statistical_findings_must_cite_s_ids(pre, paper, reading):
    reply = {"observations": [
        _obs("evidence", "β 값과 결론의 방향이 맞는지 대조 필요", 4, "β = .21, p < .01"),
        _obs("evidence", "표본 수 보고가 일치함", 3, "N = 412", "strength", ["S2", "S99"]),
        _obs("methods", "번안 척도의 타당도 보고가 없음", 3, "문항을 번안하여 사용하였다", "minor", ["R1"]),
    ]}
    agent = ReviewerAgent(ScriptedLlm(reply), "B", mode="fast")
    outcome = agent.review(paper, pre, reading)
    claims = [obs.claim for _lens, obs, _refs in outcome["rows"]]
    assert claims == ["표본 수 보고가 일치함", "번안 척도의 타당도 보고가 없음"]
    assert outcome["rows"][0][2] == ["S2"]       # unknown id dropped
    assert any("S* 참조 없음" in f["message"] for f in agent.validation_failures)


def test_causal_criticism_is_preserved_and_routed_to_a(pre, paper, reading):
    causal = "인과적 해석은 설계가 받치지 못하는 과장이다"
    quote = "이는 추천이 신뢰를 높인다는 것을 보여준다."
    b = ReviewerAgent(ScriptedLlm({"observations": [
        _obs("evidence", causal, 4, quote, refs=["S5"])]}), "B", mode="fast")
    outcome = b.review(paper, pre, reading)
    assert len(outcome["rows"]) == 1
    assert outcome["llm_calls"] == 1
    routes = [r for a in b.artifacts(outcome) for r in a.metadata["routing"]]
    assert routes[0]["to"] == "A" and routes[0]["status"] == "pending"
    assert not b.validation_failures
    a = ReviewerAgent(ScriptedLlm({"observations": [
        _obs("argument", causal, 5, "저널리즘 실무에 시사점을 준다")]}), "A", mode="fast")
    assert len(a.review(paper, pre, reading)["rows"]) == 1


def test_lens_artifacts_keep_legacy_agent_ids_and_novelty(pre, paper, reading):
    reply = {
        "observations": [
            _obs("argument", "결론이 결과 범위를 넘는다", 5, "저널리즘 실무에 시사점을 준다"),
            _obs("theory", "이론에서 가설이 도출된다", 2, "선택적 노출 이론", "strength"),
            _obs("bogus", "플랫폼 범위가 결론에 없다", 5, "유튜브와 네이버 뉴스 플랫폼", "minor"),
        ],
        "novelty": [{"hit_id": "L1", "relation": "extends", "note": "플랫폼 비교로 확장 [p.5]"},
                    {"hit_id": "L9", "relation": "similar", "note": "없는 문헌"}],
    }
    agent = ReviewerAgent(ScriptedLlm(reply), "A", mode="fast")
    outcome = agent.review(paper, pre, reading)
    artifacts = agent.artifacts(outcome)
    assert [item.agent_id for item in artifacts] == ["argument", "theory", "industry"]
    assert all(item.title == "이론·신규성 심사위원" for item in artifacts)
    assert all(item.metadata["reviewer"] == "A" for item in artifacts)
    assert [len(item.observations) for item in artifacts] == [2, 1, 0]  # bogus lens -> first
    assert outcome["novelty"] == [{"hit_id": "L1", "document_id": "lib1",
                                   "relation": "extends", "note": "플랫폼 비교로 확장 [p.5]"}]
    content = novelty_artifact(pre, outcome["novelty"]).content
    assert "확장 [lib1, p.1]" in content
    assert "근거가 없어" in novelty_artifact({"lit_hits": []}, []).content


def test_repair_once_per_reviewer(pre, paper, reading):
    llm = ScriptedLlm("not json", "still not json")
    agent = ReviewerAgent(llm, "B", mode="fast")
    outcome = agent.review(paper, pre, reading)
    assert len(llm.calls) == 2 and outcome["llm_calls"] == 2
    assert "검증에 실패했다" in llm.calls[1]["user"]


def test_disagreement_needs_two_different_reviewer_calls():
    row_pos = Observation("strength", "좋다", [4], "q", "i", "a", "high")
    row_neg = Observation("major", "나쁘다", [4], "q", "i", "a", "high")
    same = [ReviewArtifact("methods", "B", "", {"reviewer": "B"}, [row_pos]),
            ReviewArtifact("evidence", "B", "", {"reviewer": "B"}, [row_neg])]
    assert detect_disagreements(same) == []
    split = [ReviewArtifact("argument", "A", "", {"reviewer": "A"}, [row_pos]),
             ReviewArtifact("evidence", "B", "", {"reviewer": "B"}, [row_neg])]
    assert len(detect_disagreements(split)) == 1


class ReviewerStub(v2_stub.StubLLM):
    """Base stub plus one valid finding per reviewer."""

    def chat(self, system, user, max_tokens=None, json_mode=False, **kwargs):
        if json_mode and "'이론·신규성 심사위원'" in user:
            self.prompts.append(user)
            return json.dumps({"observations": [_obs(
                "argument", "결론이 결과 범위를 넘는다", 5, "저널리즘 실무에 시사점을 준다")],
                "novelty": [{"hit_id": "L1", "relation": "similar", "note": "유사 [p.2]"}]},
                ensure_ascii=False)
        if json_mode and "'방법론·통계 심사위원'" in user:
            self.prompts.append(user)
            return json.dumps({"observations": [_obs(
                "evidence", "표본 수가 일관되게 보고됨", 3, "N = 412", "strength", ["S2"])]},
                ensure_ascii=False)
        return super().chat(system, user, max_tokens=max_tokens, json_mode=json_mode, **kwargs)


# Reader 1 + reviewers 2 (fast) or 3 + editorial reviewer 1 (stage 4 merged
# audit, verification, disagreement and revision suggestions; stage 3 was
# 5 / 6 / 6 with this stub).
@pytest.mark.parametrize("mode,expected", [("fast", 4), ("balanced", 5), ("precise", 5)])
def test_pipeline_reviewer_calls_and_legacy_outputs(tmp_path, monkeypatch, mode, expected):
    monkeypatch.setattr(v2_stub, "StubLLM", ReviewerStub)
    calls, run_dir, llm = run(
        tmp_path, mode,
        lambda fn: monkeypatch.setattr("media_review.pipeline.create_backend", fn),
        lambda fake: monkeypatch.setattr(
            "media_review.literature.database.load_pdf", lambda *a, **k: fake),
        target_journal="kjjcs",
    )
    # Stub run: stage 2 had fast 9 / balanced 24 / precise 39.
    assert calls == expected
    trace = json.loads((run_dir / "trace.json").read_text(encoding="utf-8"))
    assert trace["version"] == 1 and trace["candidates"]
    assert any(row["final"]["observation_ids"] for row in trace["candidates"])
    prompts = "\n".join(llm.prompts)
    assert "RS-SVY-01" in prompts and "JR-KJJCS-01" in prompts
    assert "당신은 신규성·차별성 분석 에이전트다" not in prompts
    assert "당신은 선행연구 검색 에이전트다" not in prompts
    assert sum("'미디어 분야 심사위원'" in p for p in llm.prompts) == (mode != "fast")
    observations = json.loads((run_dir / "observations.json").read_text(encoding="utf-8"))
    assert {row["agent_id"] for row in observations} == {"argument", "evidence"}
    result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    assert {row["agent_id"] for row in result["observations"]} <= LEGACY_IDS
    input_metrics = json.loads(
        (run_dir / "reviewer_input_metrics.json").read_text(encoding="utf-8"))
    assert input_metrics["reviewers"]
    assert all(0 <= row["reduction_rate"] <= 1 for row in input_metrics["reviewers"])
    for agent_id in LEGACY_IDS:
        assert (run_dir / "specialists" / (agent_id + ".md")).exists()
    assert "merges" in json.loads((run_dir / "dedup.json").read_text(encoding="utf-8"))
    assert "유사 [lib1" in (run_dir / "novelty_review.md").read_text(encoding="utf-8")
    assert "L1 [lib1" in (run_dir / "literature_search.md").read_text(encoding="utf-8")


def test_reviewer_schema_is_valid_json():
    for key in ("A", "B", "C"):
        schema = json.loads(ReviewerAgent(ScriptedLlm(), key)._schema())
        assert isinstance(schema["observations"], list)


def test_comparison_quotes_must_match_their_pages(pre, paper, reading):
    obs = _obs("methods", "설계 해석 확인", 3, "N = 412", refs=["S2"])
    obs["comparison_evidence"] = [{"page": 4, "quote": "존재하지 않는 구절"}]
    agent = ReviewerAgent(ScriptedLlm({"observations": [obs]}), "B", profile="full")
    result = agent.review(paper, pre, reading, allow_repair=False)
    assert not result["rows"]
    assert any("대조 근거" in f["message"] for f in agent.validation_failures)


def test_present_report_can_raise_quote_backed_sufficiency_verify(pre, paper, reading):
    pre["report_checks"] = [{"id": "R1", "label": "척도", "status": "present", "pages": [3]}]
    reply = {"observations": [_obs("methods", "척도 검증 세부 절차 확인 필요", 3,
                                  "문항을 번안하여 사용하였다", "verify", ["R1"])]}
    llm = ScriptedLlm(reply)
    result = ReviewerAgent(llm, "B", profile="full").review(paper, pre, reading)
    assert len(result["rows"]) == 1
    assert result["rows"][0][1].severity == "verify"
    assert len(llm.calls) == 1
    assert "present는 언급 존재이지 보고 충분성이 아니다" in llm.calls[0]["user"]


def test_sufficiency_questions_are_design_specific():
    from media_review.report_checks import sufficiency_questions
    assert sufficiency_questions({}, "ordinary theoretical argument") == ""
    platform = sufficiency_questions({}, "recommendation bots mediation")
    assert all(word in platform for word in ("복합 처치", "영상 제외", "변화점", "간접효과 차이"))
    survey = sufficiency_questions({"designs": [{"design": "survey"}]}, "survey")
    assert "척도 타당도" in survey and "변화점" not in survey


def test_nc_reference_survives_validation_without_s_id():
    paper = make_paper()
    paper.page_texts = {1: "Methods\nN = 12 participants.", 2: "Results\nTable 1: N = 14 participants."}
    paper.page_count = 2
    pre = build_pre(paper)
    reply = {"observations": [_obs("evidence", "N = 12와 N = 14의 분석집합 확인", 1,
                                  "N = 12 participants.", "verify", ["NC1"])]}
    llm = ScriptedLlm(reply)
    result = ReviewerAgent(llm, "B", profile="full").review(paper, pre, {"map": {}, "claims": []})
    assert len(result["rows"]) == 1
    assert result["rows"][0][2] == ["NC1"]
    assert len(llm.calls) == 1
