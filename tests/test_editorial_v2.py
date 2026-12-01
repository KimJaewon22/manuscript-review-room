"""v2 stage 4: the editorial reviewer ('편집 감수자') replaces audit,
verification, disagreement and revision-suggestion calls; the call cap
turns overflow into '미수행' stages instead of a failed run; the revision
specificity gate counts generic suggestions as revision_generic."""

import json

import pytest

import v2_stub
from media_review.agents.editorial_agent import (
    EditorialAgent, _label_prior_limitation, decide_targets, default_priority,
    mechanical_audit, resolution_content,
)
from media_review.budget import CallBudgetExceeded, call_limit
from media_review.config import ReviewConfig
from media_review.models import Observation, ReviewArtifact
from media_review.observations import (
    has_chinese_language, revision_is_specific, validate_revisions,
)
from media_review.pipeline import ReviewPipeline
from media_review.preprocess import build_pre
from media_review.rules import (
    collect_verification_targets, detect_disagreements, unresolved_disagreement_count,
)
from v2_stub import READER_REPLY, make_paper

PAGE4 = "분석 결과 알고리즘 이용은 뉴스 신뢰에 유의한 영향을 미쳤다"
PAGE4_CLAIM = "이는 추천이 신뢰를 높인다는 것을 보여준다"
PAGES = {1: "본문에 표 2와 '뉴스 신뢰' 변수가 나온다.", 4: PAGE4 + ". " + PAGE4_CLAIM + "."}


def revision(**changes):
    row = {
        "target": {"page": 4, "quote": PAGE4_CLAIM},
        "problem_type": "overclaim", "domain": "platform_algorithm",
        "reason": "상관 결과를 인과로 서술", "revision_type": "rewrite",
        "proposed_text": "이는 추천 이용과 뉴스 신뢰가 정적으로 관련됨을 보여준다.",
        "priority": "important", "needs_human_judgment": False,
        "evidence": [{"page": 4, "quote": PAGE4}],
        "needs_verification": False, "linked_observation_ids": [],
    }
    row.update(changes)
    return row


# -- specificity gate ----------------------------------------------------------
@pytest.mark.parametrize("changes,specific", [
    ({}, True),
    ({"proposed_text": PAGE4_CLAIM}, False),                       # same as target
    ({"proposed_text": "인과적 표현을 완화하라."}, False),          # directive only
    ({"proposed_text": "표본 한계를 명시할 것. 결론을 수정해야 한다."}, False),
    ({"proposed_text": "Revise the causal claim."}, False),
    ({"proposed_text": "“이는 추천 이용과 신뢰의 관련성을 보여준다”로 고쳐라."}, True),
    ({"revision_type": "supplementary_analysis",
      "proposed_text": "플랫폼별 하위집단 분석을 추가한다."}, False),  # no reference
    ({"revision_type": "supplementary_analysis",
      "proposed_text": "S2의 표본으로 플랫폼별 하위집단 분석을 한다."}, True),
    ({"revision_type": "supplementary_analysis",
      "proposed_text": "S99로 분석한다."}, False),                 # unknown S* id
    ({"revision_type": "supplementary_analysis",
      "proposed_text": "표 2의 회귀에 통제변수를 넣는다."}, True),
    ({"revision_type": "supplementary_analysis",
      "proposed_text": "표 7의 회귀를 다시 본다."}, False),        # no such table
    ({"revision_type": "supplementary_analysis",
      "proposed_text": "'뉴스 신뢰'를 종속변수로 플랫폼 상호작용을 본다."}, True),
])
def test_revision_specificity_gate(changes, specific):
    assert revision_is_specific(revision(**changes), PAGES, ["S1", "S2"]) is specific


def test_generic_revision_is_counted_not_returned():
    text = json.dumps({"revisions": [
        revision(), revision(proposed_text="인과 표현을 완화하라.")]}, ensure_ascii=False)
    rows, counts = validate_revisions(text, PAGES, [], stat_ids=["S1"])
    assert len(rows) == 1 and counts == {"revision_generic": 1}


def test_chinese_revision_reason_is_rejected_as_language_error():
    chinese = "\u8fd9\u9879\u7ed3\u679c\u9700\u8981\u8865\u5145\u89e3\u91ca"
    assert has_chinese_language(chinese)
    assert not has_chinese_language("한국어 문장과 occasional Hanja 棺 기호")
    rows, counts = validate_revisions(
        json.dumps({"revisions": [revision(reason=chinese)]}, ensure_ascii=False),
        PAGES, [], stat_ids=["S1"],
    )
    assert rows == []
    assert counts == {"revision_language_error": 1}


def test_chinese_verification_note_is_excluded_as_language_error():
    chinese = "\u8fd9\u4e2a\u7ed3\u679c\u9700\u8981\u4fee\u6539"
    targets = [{"observation_id": "O1", "claim": "claim",
                "pages": [4], "evidence_quote": PAGE4_CLAIM,
                "action": "Check the claim."}]
    rows, errors, verdicts = EditorialAgent.apply_verify(
        targets, {"verify": [{"target_id": "V1", "verdict": "major",
                              "note": chinese}]},
        paper=None, seen_pages={4}, source_text=PAGE4,
    )
    assert rows == [] and verdicts == []
    assert errors == ["output_language_error"]


# -- editorial agent -------------------------------------------------------------
class Scripted:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def chat(self, system, user, **kwargs):
        self.calls.append(user)
        return self.replies.pop(0)


def obs(severity, claim, page, quote, confidence="high"):
    return Observation(severity, claim, [page], quote, "영향", "조치", confidence)


@pytest.fixture
def paper():
    return make_paper()


@pytest.fixture
def pre(paper):
    return build_pre(paper)


@pytest.fixture
def reviews():
    a = ReviewArtifact("argument", "이론·신규성 심사위원", "", {"reviewer": "A", "lens": "argument"}, [
        obs("major", "상관 결과를 인과로 해석", 4, "추천이 신뢰를 높인다"),
        obs("minor", "결론이 넓다", 5, "저널리즘 실무에 시사점을 준다"),
    ])
    b = ReviewArtifact("evidence", "방법론·통계 심사위원", "", {"reviewer": "B", "lens": "evidence"}, [
        obs("strength", "효과 보고가 명확", 4, "β = .21"),
        obs("verify", "신뢰도 보고 확인 필요", 3, "Cronbach's α = .87", "medium"),
    ])
    return [a, b]


def reply(**parts):
    payload = {"audit": [], "verify": [], "disagreement": [], "revisions": []}
    payload.update(parts)
    return json.dumps(payload, ensure_ascii=False)


def test_editorial_one_call_applies_every_part(paper, pre, reviews):
    targets = collect_verification_targets(reviews)
    clusters = detect_disagreements(reviews)
    assert len(targets) == 1 and len(clusters) == 1
    stat = next(row["id"] for row in pre["stats"] if row["page"] == 4)
    llm = Scripted(reply(
        audit=[{"obs_id": "O1", "action": "keep", "reason": "인용이 받침 [p.4]"},
               {"obs_id": "O2", "action": "drop", "reason": "한 문장으로 일반화 [p.5]"},
               {"obs_id": "O3", "action": "downgrade", "reason": "근거가 짧음"},
               {"obs_id": "O9", "action": "drop", "reason": "없는 ID"}],
        verify=[{"target_id": "V1", "verdict": "minor", "pages": [3],
                 "evidence_quote": "Cronbach's α = .87", "note": "번안 척도 타당도 미보고"}],
        disagreement=[{"cluster_id": "D1", "resolution": "first", "reason": "인과 서술 [p.4]"}],
        revisions=[
            {**revision(priority="critical", linked_observation_ids=["O1"]),
             "target": {"page": 4, "quote": "이는 추천이 신뢰를 높인다는 것을 보여준다"},
             "evidence": [{"page": 4, "quote": "유의한 영향을 미쳤다"}]},
            {**revision(revision_type="supplementary_analysis",
                        proposed_text="%s의 계수로 플랫폼별 분석을 한다." % stat),
             "target": {"page": 4, "quote": "유의한 영향을 미쳤다"},
             "evidence": [{"page": 4, "quote": "유의한 영향을 미쳤다"}]},
            {**revision(proposed_text="표현을 완화하라."),
             "target": {"page": 4, "quote": "유의한 영향을 미쳤다"},
             "evidence": [{"page": 4, "quote": "유의한 영향을 미쳤다"}]},
        ],
    ))
    agent = EditorialAgent(llm, profile="full")
    outcome = agent.review(paper, pre, READER_REPLY, reviews, targets, clusters)
    assert len(llm.calls) == 1 and outcome["llm_calls"] == 1
    prompt = llm.calls[0]
    assert "'편집 감수자'" in prompt and "V1 (O4)" in prompt and "D1 [p.4]" in prompt
    kept = {o.claim: o for r in outcome["reviews"] for o in r.observations}
    assert "결론이 넓다" not in kept                         # dropped
    assert kept["효과 보고가 명확"].confidence == "low"        # downgraded, same id
    assert kept["효과 보고가 명확"].observation_id == reviews[1].observations[0].observation_id
    assert [o.severity for o in outcome["verification"]] == ["minor"]
    assert len(outcome["revisions"]) == 2
    assert outcome["revisions"][0]["linked_observation_ids"] == [
        reviews[0].observations[0].observation_id]
    assert outcome["rejections"] == {"revision_generic": 1}
    content = resolution_content(clusters, outcome["resolved"])
    assert "A 리뷰어 판단 지지" in content and unresolved_disagreement_count(content) == 0
    assert "제외 1" in agent.audit_content(outcome)


def test_local_compact_revision_is_expanded_from_verified_observation(paper, pre):
    source = obs("major", "인과 결과를 과장해 해석", 4, PAGE4_CLAIM)
    review = ReviewArtifact("argument", "이론·신규성 심사위원", "",
                            {"lens": "argument"}, [source])
    compact = {"revisions": [{
        "obs_id": "O1", "priority": "critical",
        "proposed_text": "이는 추천 이용과 뉴스 신뢰의 관련성을 보여준다.",
    }]}
    rows, rejected = EditorialAgent.revisions(
        compact, EditorialAgent.number([review]), [source], paper, pre,
        profile="local")
    assert len(rows) == 1 and rejected == {}
    row = rows[0]
    assert row["target"] == {"page": 4, "quote": PAGE4_CLAIM}
    assert row["evidence"] == [{
        "page": 4, "quote": PAGE4_CLAIM, "citation": "[p.4]"}]
    assert row["linked_observation_ids"] == [source.observation_id]
    assert row["priority"] == "critical" and row["problem_type"] == "overclaim"
    assert set(row) == {
        "id", "target", "problem_type", "domain", "reason", "revision_type",
        "proposed_text", "priority", "needs_human_judgment", "evidence",
        "needs_verification", "linked_observation_ids", "user_reaction",
    }


def test_local_compact_revision_does_not_bypass_specificity_gate(paper, pre):
    source = obs("major", "인과 결과를 과장해 해석", 4, PAGE4_CLAIM)
    review = ReviewArtifact("argument", "이론·신규성 심사위원", "",
                            {"lens": "argument"}, [source])
    rows, rejected = EditorialAgent.revisions(
        {"revisions": [{"obs_id": "O1", "priority": "important",
                        "proposed_text": "표현을 완화하라."}]},
        EditorialAgent.number([review]), [source], paper, pre, profile="local")
    assert rows == [] and rejected == {"revision_generic": 1}


def test_local_compact_absence_revision_uses_check_and_real_section_quote(paper, pre):
    page = 4
    quote = "표본 선정 기준과 분석 절차를 본문에 기술하였다."
    paper.page_texts[page] = "방법\n" + quote
    pre["sections"] = [{"name": "method", "start_page": page, "end_page": page}]
    pre["report_checks"] = [{"id": "R4", "check": "factor_analysis",
                             "label": "요인분석과 타당도", "status": "absent",
                             "pages": []}]
    source = Observation("minor", "요인분석과 타당도가 보고되지 않았다", [],
                         "논고 전체에서 요인분석과 타당도 보고 없음(자동 점검 R4)",
                         "타당도를 판단할 수 없다", "요인분석 결과를 보고한다", "medium",
                         "absence", "R4", True)
    review = ReviewArtifact("methods", "방법 심사위원", "",
                            {"lens": "methods"}, [source])
    rows, rejected = EditorialAgent.revisions(
        {"revisions": [{"obs_id": "O1", "priority": "critical",
                        "proposed_text": "요인분석 결과와 적합도 지수를 함께 보고하였다."}]},
        EditorialAgent.number([review]), [source], paper, pre, profile="local")
    assert rejected == {} and len(rows) == 1
    row = rows[0]
    assert row["target"] == {"page": page, "quote": quote}
    assert row["evidence"][0]["kind"] == "absence"
    assert row["evidence"][0]["check_id"] == "R4"
    assert "page" not in row["evidence"][0]
    assert row["priority"] == "important"
    assert row["needs_verification"] is True and row["needs_human_judgment"] is True
    assert row["request"] == "저자에게 R4 보고 여부 확인 요청"


def test_local_editorial_prompt_uses_compact_revision_schema(paper, pre, reviews):
    pre["limitations"] = [{"id": "L1", "page": 5, "text": "표본 규모가 제한되었다."}]
    local = EditorialAgent(Scripted(), profile="local")
    full = EditorialAgent(Scripted(), profile="full")
    args = (EditorialAgent.number(reviews), [], [], pre, READER_REPLY, "[p.4] test", [])
    local_prompt = local.prompt(*args)
    full_prompt = full.prompt(*args)
    assert '"obs_id":"O1"' in local_prompt
    assert '"domain":"effects_journalism' not in local_prompt
    assert '"target":{"page":1,"quote":"원문 구절"}' in full_prompt
    assert "L1 [p.5] 표본 규모가 제한되었다." in local_prompt
    assert "limitation_assessments" in local_prompt


def test_editorial_compact_prompt_keeps_verified_quotes_and_drops_page_body(paper, pre, reviews):
    paper.page_texts[4] = "FULL SOURCE PAGE BODY MUST NOT BE REPEATED " * 1000
    numbered = EditorialAgent.number(reviews)
    page_text = "[p.4] " + paper.page_texts[4]
    args = (numbered, [], [], pre, READER_REPLY, page_text, [])
    compact = EditorialAgent(None, profile="full").prompt(*args)
    expanded = EditorialAgent(None, profile="full", compact_prompt=False).prompt(*args)
    obs = numbered[0][2]
    assert obs.evidence_quote in compact
    assert "[p.%d]" % obs.pages[0] in compact
    assert "FULL SOURCE PAGE BODY" not in compact
    assert "FULL SOURCE PAGE BODY" in expanded
    assert len(compact) < len(expanded)
    assert len(compact) < len(expanded) * 0.2


def test_editorial_prompt_includes_existing_limits_and_classifies_them_in_same_call(paper, pre, reviews):
    pre["limitations"] = [{"id": "L1", "page": 5, "text": "표본 규모가 제한되었다."}]
    llm = Scripted(reply())
    outcome = EditorialAgent(llm, profile="full").review(
        paper, pre, READER_REPLY, reviews, [], [])
    assert len(llm.calls) == outcome["llm_calls"] == 1
    assert "L1 [p.5] 표본 규모가 제한되었다." in llm.calls[0]
    assert "limitation_assessments" in llm.calls[0]
    assert outcome["limitation_assessments"][0]["classification"] == "now"


def test_revision_can_mark_additional_action_for_already_reported_limit():
    row = _label_prior_limitation(
        {"limitation_id": "L1", "reason": "표본 분석을 추가한다."},
        {"limitations": [{"id": "L1", "page": 5, "text": "표본 규모가 제한되었다."}]},
    )
    assert "limitation_id" not in row
    assert row["reason"] == "원고 p.5 한계에 이미 언급됨; 추가 조치: 표본 분석을 추가한다."


def test_editorial_rejects_invented_verify_quote_and_missing_cluster(paper, pre, reviews):
    targets = collect_verification_targets(reviews)
    clusters = detect_disagreements(reviews)
    llm = Scripted(reply(verify=[{"target_id": "V1", "verdict": "major", "pages": [3],
                                  "evidence_quote": "원고에 없는 문장"}]))
    outcome = EditorialAgent(llm).review(paper, pre, READER_REPLY, reviews, targets, clusters)
    assert outcome["verification"] == []
    assert any(row["agent_id"] == "verification_round" for row in outcome["failures"])
    content = resolution_content(clusters, outcome["resolved"])
    assert unresolved_disagreement_count(content) == 1   # undecided keeps the Iron Rule


def test_editorial_repairs_once_then_keeps_reviews(paper, pre, reviews):
    llm = Scripted("not json", "still not json")
    outcome = EditorialAgent(llm).review(paper, pre, READER_REPLY, reviews, [], [])
    assert len(llm.calls) == 2 and outcome["status"] == "invalid"
    assert "검증에 실패했다" in llm.calls[1]
    assert outcome["reviews"] == reviews and outcome["revisions"] == []


def test_editorial_skips_without_observations(paper, pre):
    llm = Scripted()
    outcome = EditorialAgent(llm).review(paper, pre, READER_REPLY, [], [], [])
    assert outcome["status"] == "no_observations" and llm.calls == []


def test_editorial_budget_exceeded_is_skipped_not_raised(paper, pre, reviews):
    class Capped:
        def chat(self, *args, **kwargs):
            raise CallBudgetExceeded("cap")

    outcome = EditorialAgent(Capped()).review(paper, pre, READER_REPLY, reviews, [], [])
    assert outcome["status"] == "skipped" and outcome["reviews"] == reviews
    assert "미수행" in EditorialAgent.audit_content(outcome)


# -- call cap ------------------------------------------------------------------
def test_counted_backend_enforces_the_cap(tmp_path):
    pipeline = ReviewPipeline(ReviewConfig(output_root=tmp_path))

    class Backend:
        def chat(self, *args, **kwargs):
            return "{}"

    llm = pipeline._counted_backend(Backend(), limit=2)
    llm.chat("s", "u")
    llm.chat("s", "u")
    with pytest.raises(CallBudgetExceeded):
        llm.chat("s", "u")
    assert pipeline.llm_calls == 2
    assert call_limit("fast", "local") == 6 and call_limit("precise", "full") == 8
    assert call_limit("balanced", "local", 3) == 3


class FindingsStub(v2_stub.StubLLM):
    """Base stub plus one finding per reviewer and an editorial reply."""

    def chat(self, system, user, max_tokens=None, json_mode=False, **kwargs):
        def finding(lens, severity, claim, page, quote, refs):
            return json.dumps({"observations": [{
                "lens": lens, "severity": severity, "claim": claim, "pages": [page],
                "evidence_quote": quote, "impact": "영향", "action": "조치",
                "confidence": "high", "refs": refs}]}, ensure_ascii=False)
        if json_mode and "'이론·신규성 심사위원'" in user:
            self.prompts.append(user)
            # A reads the discussion page in the local profile, not results.
            return finding("argument", "major", "결론이 결과 범위를 넘는다", 5,
                           "저널리즘 실무에 시사점을 준다", [])
        if json_mode and "'방법론·통계 심사위원'" in user:
            self.prompts.append(user)
            return finding("evidence", "strength", "표본 수가 일관되게 보고됨", 3,
                           "N = 412", ["S2"])
        if json_mode and "'편집 감수자'" in user:
            self.prompts.append(user)
            return reply(
                audit=[{"obs_id": "O1", "action": "keep", "reason": "인용이 받침 [p.4]"}],
                revisions=[{"obs_id": "O1", "priority": "critical",
                            "proposed_text": "결론은 분석한 기사 결과의 범위에 한정된다."},
                           {"obs_id": "O2", "priority": "important",
                            "proposed_text": "인과 표현을 완화하라."}])
        return super().chat(system, user, max_tokens=max_tokens, json_mode=json_mode, **kwargs)


def run_pipeline(tmp_path, monkeypatch, mode="fast", max_calls=0, llm=None, chief=False):
    if llm is None:  # first run: build the library and catalog once
        v2_stub.setup_library(tmp_path, lambda fake: monkeypatch.setattr(
            "media_review.literature.database.load_pdf", lambda *a, **k: fake))
        v2_stub.write_catalog(tmp_path / "catalog.json")
    llm = llm or FindingsStub()
    monkeypatch.setattr("media_review.pipeline.create_backend", lambda _config: llm)
    config = ReviewConfig(
        output_root=tmp_path / "runs", library_root=tmp_path / "library",
        journal_catalog=tmp_path / "catalog.json", review_mode=mode,
        specialist_workers=1, fact_card_workers=1, max_llm_calls=max_calls,
        chief=chief)
    config.output_root.mkdir(exist_ok=True)
    pipeline = ReviewPipeline(config)
    paper = make_paper()
    run_dir = config.output_root / paper.document_id
    run_dir.mkdir(exist_ok=True)
    (run_dir / "manifest.json").write_text(json.dumps({"page_count": paper.page_count}),
                                           encoding="utf-8")
    pipeline._review(paper, run_dir)
    return pipeline, run_dir / (mode + "-ollama"), llm


@pytest.mark.parametrize("mode,expected", [("fast", 4), ("balanced", 5), ("precise", 5)])
def test_pipeline_editorial_replaces_four_calls(tmp_path, monkeypatch, mode, expected):
    pipeline, run_dir, llm = run_pipeline(tmp_path, monkeypatch, mode)
    # reader 1 + reviewers 2/3 + editorial 1; stage 3 was 5/6/6 with findings.
    assert pipeline.llm_calls == expected
    prompts = "\n".join(llm.prompts)
    for legacy in ("반대심문 감사자다", "확인 요청 해소 에이전트다", "불일치 조정자다",
                   "수정안을 제안하라"):
        assert legacy not in prompts
    revisions = json.loads((run_dir / "revisions.json").read_text(encoding="utf-8"))
    assert len(revisions) == 1 and revisions[0]["priority"] == "critical"
    quality = json.loads((run_dir / "revision_quality.json").read_text(encoding="utf-8"))
    assert quality["rejection_categories"] == {"revision_generic": 1}
    result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    assert result["quality"]["rejection_categories"]["revision_generic"] == 1
    assert result["meta"]["llm_calls"] == expected
    assert (run_dir / "adversarial_audit.md").read_text(encoding="utf-8").startswith("관찰 2건")
    assert list(run_dir.glob("cache/*/%s/adversarial_audit.md" % mode))
    final = (run_dir / "final_review.md").read_text(encoding="utf-8")
    assert "미수행 단계" not in final
    budget = json.loads((run_dir / "call_budget.json").read_text(encoding="utf-8"))
    assert budget["skipped_stages"] == [] and budget["used"] == expected


def test_pipeline_cap_records_skipped_stages_and_rerun_completes(tmp_path, monkeypatch):
    pipeline, run_dir, llm = run_pipeline(tmp_path, monkeypatch, "fast", max_calls=2)
    assert pipeline.llm_calls == 2                      # reader + A; B and editorial cut
    state = json.loads((run_dir / "run_state.json").read_text(encoding="utf-8"))
    assert state["status"] == "completed"
    assert [row["stage"] for row in state["skipped_stages"]] == ["reviewer_B", "editorial"]
    assert all(row["status"] == "미수행" for row in state["skipped_stages"])
    final = (run_dir / "final_review.md").read_text(encoding="utf-8")
    assert "# 미수행 단계 (호출 상한 2회)" in final and "# 판정\n" in final
    assert "편집 감수 미수행" in (run_dir / "adversarial_audit.md").read_text(encoding="utf-8")
    assert json.loads((run_dir / "result.json").read_text(encoding="utf-8"))["meta"]["llm_calls"] == 2
    # Partial results are not cached as final: a rerun under the default cap
    # finishes only the missing stages (reader and A come from cache).
    again, _, _ = run_pipeline(tmp_path, monkeypatch, "fast", llm=llm)
    assert again.llm_calls == 2
    state = json.loads((run_dir / "run_state.json").read_text(encoding="utf-8"))
    assert state["skipped_stages"] == []


# -- hardcoded rules (code decides, model judges) ----------------------------------
def test_decide_targets_resolves_consistent_n_and_flags_nonsignificant_support(pre):
    targets = [
        {"observation_id": "a", "agent": "x", "claim": "표본 수 확인 필요", "pages": [3],
         "evidence_quote": "응답자는 N = 412이다", "action": "N 확인"},
        {"observation_id": "b", "agent": "x", "claim": "표본 수 확인 필요", "pages": [3],
         "evidence_quote": "응답자는 N = 300이다", "action": "N 확인"},
        {"observation_id": "c", "agent": "x", "claim": "가설 지지 확인", "pages": [4],
         "evidence_quote": "가설이 지지되었다(p = .12)", "action": "확인"},
        {"observation_id": "d", "agent": "x", "claim": "가설 지지 확인", "pages": [4],
         "evidence_quote": "가설이 지지되었다(p < .01)", "action": "확인"},
    ]
    decided = decide_targets(targets, pre)
    assert decided["V1"]["verdict"] == "resolved" and "V2" not in decided
    assert decided["V3"]["verdict"] == "minor" and "V4" not in decided


def test_default_priority_follows_severity():
    assert default_priority(obs("major", "a", 4, "q")) == "critical"
    assert default_priority(obs("major", "a", 4, "q", "low")) == "important"
    assert default_priority(obs("minor", "a", 4, "q")) == "important"
    assert default_priority(obs("strength", "a", 4, "q")) == "optional"
    assert default_priority(None) == "important"


def test_missing_priority_gets_default_and_model_can_override(paper, pre):
    source = obs("major", "인과 결과를 과장해 해석", 4, PAGE4_CLAIM)
    review = ReviewArtifact("argument", "심사위원", "", {"lens": "argument"}, [source])
    text = "이는 추천 이용과 뉴스 신뢰의 관련성을 보여준다."
    rows, _ = EditorialAgent.revisions(
        {"revisions": [{"obs_id": "O1", "proposed_text": text},
                       {"obs_id": "O1", "priority": "optional", "proposed_text": text + " "}]},
        EditorialAgent.number([review]), [source], paper, pre, profile="local")
    assert [row["priority"] for row in rows] == ["critical", "optional"]
    full, _ = EditorialAgent.revisions(
        {"revisions": [{k: v for k, v in revision(linked_observation_ids=["O1"]).items()
                        if k != "priority"}]},
        EditorialAgent.number([review]), [source], paper, pre)
    assert full[0]["priority"] == "critical"


def test_mechanical_audit_drops_pageless_quote_observation(paper):
    review = ReviewArtifact("argument", "A", "", {"lens": "argument"},
                            [obs("major", "인과 과장", 4, "추천이 신뢰를 높인다"),
                             obs("minor", "없는 쪽", 99, "x")])
    assert list(mechanical_audit(EditorialAgent.number([review]), paper)) == ["O2"]


def test_editorial_prompt_omits_auto_decided_and_narrows_pages(paper, pre, reviews):
    paper.page_texts[4] = "앞 문장. " * 400 + PAGE4 + " β = .21. " + PAGE4_CLAIM + ". " + "뒤 문장. " * 400
    targets = collect_verification_targets(reviews)
    llm = Scripted(reply())
    agent = EditorialAgent(llm, profile="full")
    outcome = agent.review(paper, pre, READER_REPLY, reviews, targets, [])
    whole = len(agent.pages(paper, {3, 4, 5})[1])
    assert outcome["input"]["page_chars"] < whole
    assert outcome["input"]["prompt_page_chars"] == 0
    assert "앞 문장. " * 300 not in llm.calls[0]
    assert "[p.4]" in llm.calls[0]


def test_auto_audit_and_auto_verdict_skip_model(paper, pre):
    review = ReviewArtifact("argument", "A", "", {"lens": "argument"}, [
        obs("major", "인과 과장", 4, PAGE4_CLAIM), obs("minor", "없는 쪽", 99, "x"),
        obs("verify", "표본 수 확인", 3, "응답자는 N = 412이다")])
    targets = collect_verification_targets([review])
    llm = Scripted(reply())
    outcome = EditorialAgent(llm, profile="full").review(
        paper, pre, READER_REPLY, [review], targets, [])
    assert [row["action"] for row in outcome["audit"]] == ["drop"]
    assert [v["verdict"] for v in outcome["verdicts"]] == ["resolved"]
    listed = llm.calls[0].split("<관찰 목록>")[1].split("</관찰 목록>")[0]
    assert "O2" not in listed and "V1" not in llm.calls[0].split("<확인 요청>")[1].split("</확인 요청>")[0]
