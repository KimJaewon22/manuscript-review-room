"""'총괄 편집장' (agents/chief_agent.py): whitelisted plan, one targeted
re-review, evidence-checked letter, retries and the call budget."""

import json
import re
from contextlib import contextmanager

import pytest

import v2_stub
from media_review import cross
from media_review.agents import chief_agent
from media_review.agents.chief_agent import (
    ChiefOrchestrator, default_plan, rereview_candidate, validate_letter, validate_plan,
)
from media_review.budget import SKIPPED, call_limit
from media_review.models import Observation, ReviewArtifact
from media_review.preprocess import build_pre
from test_cross_models import FakeCross, run_cross
from test_editorial_v2 import FindingsStub, run_pipeline

P5 = "유튜브와 네이버 뉴스 플랫폼 이용자의 신뢰 차이는 저널리즘 실무에 시사점을 준다"


class Scripted:
    """Replies in order; an Exception instance is raised instead."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    @contextmanager
    def stage(self, _name):
        yield

    def chat(self, system, user, max_tokens=None, json_mode=False, **_kwargs):
        self.prompts.append(user)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def paper():
    return v2_stub.make_paper()


@pytest.fixture
def pre(paper):
    return build_pre(paper)


# -- 1. plan -------------------------------------------------------------------
def test_plan_whitelist_substitutes_each_bad_field(pre):
    default = default_plan("fast", pre, ["platform-algorithm"])
    assert default["reviewers"] == ["A", "B"] and default["design_criteria"]["B"] == ["survey"]
    plan, subs = validate_plan({
        "reviewers": ["A", "B", "C"],             # C does not exist in fast
        "focus": {"A": ["methods"], "B": ["evidence"]},  # methods is not A's lens
        "design_criteria": {"B": ["survey", "experiment", "qualitative"]},  # > 2
        "fields": ["platform-algorithm", "politics"],  # politics not a field
        "rebuttal": "yes",
        "priority_sections": ["method", "appendix"],
        "reason": "x" * 999,
    }, "fast", default)
    fields = {row["field"] for row in subs}
    assert fields == {"reviewers", "focus.A", "design_criteria.B", "fields", "rebuttal",
                      "priority_sections"}
    assert plan["reviewers"] == ["A", "B"]
    assert plan["focus"] == {"A": default["focus"]["A"], "B": ["evidence"]}
    assert plan["design_criteria"]["B"] == ["survey"]
    assert plan["fields"] == ["platform-algorithm"] and plan["rebuttal"] is False
    assert plan["priority_sections"] == [] and len(plan["reason"]) == 300


def test_plan_cannot_drop_a_or_b_but_may_drop_c(pre):
    default = default_plan("balanced", pre, [])
    plan, subs = validate_plan({"reviewers": ["A", "C"]}, "balanced", default)
    assert plan["reviewers"] == ["A", "B", "C"] and subs[0]["field"] == "reviewers"
    plan, subs = validate_plan({"reviewers": ["B", "A"], "rebuttal": True}, "balanced", default)
    assert plan["reviewers"] == ["A", "B"] and "C" not in plan["focus"] and not subs
    assert plan["rebuttal"] is True
    plan, subs = validate_plan("not json", "balanced", default)
    assert plan == default and subs[0]["field"] == "*"


def test_directive_is_empty_for_the_plain_default(pre):
    plan = default_plan("balanced", pre, [])
    assert chief_agent.directive(plan, "A", "balanced") == ""
    assert "설문 기준" in chief_agent.directive(plan, "B", "balanced")
    plan["priority_sections"] = ["method"]
    assert "연구 방법(method)" in chief_agent.directive(plan, "A", "balanced")


def test_plan_retries_once_then_falls_back_to_default(tmp_path, paper, pre):
    good = json.dumps({"reviewers": ["A", "B"], "rebuttal": True})
    chief = ChiefOrchestrator(Scripted(RuntimeError("cli"), good), "balanced", "full")
    record = chief.plan(pre, v2_stub.READER_REPLY, [], paper, tmp_path / "p.json")
    assert record["status"] == "completed" and record["attempts"] == 2
    assert record["adopted"]["reviewers"] == ["A", "B"] and not chief.skipped
    chief = ChiefOrchestrator(Scripted(RuntimeError("a"), RuntimeError("b")), "fast", "full")
    record = chief.plan(pre, v2_stub.READER_REPLY, [], paper, tmp_path / "q.json")
    assert record["status"] == SKIPPED and record["adopted"] == record["default"]
    assert chief.skipped[0]["stage"] == "chief_plan"
    assert chief.skipped[0]["reason"] == "stage_failure"
    assert not (tmp_path / "q.json").exists()  # a skipped plan is never cached


# -- 2. re-review ----------------------------------------------------------------
def _weak_reviews():
    weak = Observation("major", "결론이 결과 범위를 넘는다", [5], P5, "영향", "조치", "low")
    other = Observation("minor", "가설 표현이 모호하다", [2], "RQ1: 플랫폼별 차이는 어떠한가?",
                        "영향", "조치", "medium")
    return [ReviewArtifact("argument", "이론·신규성 심사위원", "", metadata={"reviewer": "A"},
                           observations=[weak, other])], weak


def test_rereview_one_call_validated_and_replaces_the_weak_target(tmp_path, paper, pre):
    reviews, weak = _weak_reviews()
    plan = default_plan("balanced", pre, [])
    candidate = rereview_candidate(reviews, pre, plan, paper)
    assert candidate["kind"] == "weak_important" and candidate["reviewer"] == "A"
    assert candidate["target_id"] == weak.observation_id and candidate["pages"] == [5]
    rows = [{"lens": "argument", "severity": "major", "claim": "결론이 결과 범위를 넘는다",
             "pages": [5], "evidence_quote": P5, "impact": "영향", "action": "조치",
             "confidence": "high", "refs": []},
            {"lens": "argument", "severity": "major", "claim": "없는 인용",
             "pages": [5], "evidence_quote": "원고에 없는 문장", "impact": "영향",
             "action": "조치", "confidence": "high", "refs": []}]
    llm = Scripted(json.dumps({"observations": rows}, ensure_ascii=False))
    chief = ChiefOrchestrator(llm, "balanced", "local")
    reviews, record = chief.rereview(reviews, paper, pre, v2_stub.READER_REPLY, plan, [],
                                     tmp_path / "r.json")
    assert len(llm.prompts) == 1 and "총괄 편집장 재검토 지시" in llm.prompts[0]
    source = llm.prompts[0].split("<원고 (총괄 편집장 재검토 페이지)>")[1]
    assert "[p.5]" in source and "[p.2]" not in source
    assert record["status"] == "completed" and record["calls"] == 1
    assert record["validation_failures"]  # the invented quote was rejected
    kept = reviews[0].observations
    assert [row.confidence for row in kept if row.claim == weak.claim] == ["high"]
    assert record["result"]["replaced"][0]["from"] == weak.observation_id


def test_rereview_has_no_repair_call_and_none_without_candidate(tmp_path, paper, pre):
    reviews, _ = _weak_reviews()
    plan = default_plan("balanced", pre, [])
    llm = Scripted("not json")  # a second call would pop an empty list
    chief = ChiefOrchestrator(llm, "balanced", "local")
    _, record = chief.rereview(reviews, paper, pre, v2_stub.READER_REPLY, plan, [],
                               tmp_path / "r.json")
    assert len(llm.prompts) == 1 and record["status"] == "completed"
    clean = [ReviewArtifact("argument", "A", "", metadata={"reviewer": "A"}, observations=[])]
    pre_no_design = dict(pre, designs=[])
    assert rereview_candidate(clean, pre_no_design, plan, paper) is None


# -- 3. letter -----------------------------------------------------------------
def test_letter_removes_unsupported_sentences_numbers_and_literature(paper):
    obs = Observation("major", "결론이 결과 범위를 넘는다", [5], P5, "영향", "조치", "high")
    known = {obs.observation_id: obs}
    oid = obs.observation_id
    letter, removed = validate_letter({
        "summary": [{"text": "결론의 과장이 판정을 정했다.", "refs": [oid]},
                    {"text": "근거가 없는 문장이다.", "refs": []},
                    {"text": "첫 문장은 근거가 있다. 둘째 문장은 없다.", "refs": [oid]}],
        "top_revisions": [{"text": "결론을 결과 범위로 한정한다 [p.5].", "refs": []},
                          {"text": "표본 999명을 다시 보고한다 [p.3].", "refs": []},
                          {"text": "Smith(2021)를 들어 보완한다 [p.5].", "refs": []},
                          {"text": "없는 쪽을 고친다 [p.40].", "refs": []},
                          {"text": "넷째 항목 [p.5].", "refs": []}],
        "proposed_decision": {"decision": "재검토 권고", "reason": "핵심 결론이 흔들린다.",
                              "refs": [oid]},
    }, "대폭 수정", known, paper)
    assert [row["text"] for row in letter["summary"]] == [
        "결론의 과장이 판정을 정했다.", "첫 문장은 근거가 있다."]
    assert [row["text"] for row in letter["top_revisions"]] == [
        "결론을 결과 범위로 한정한다 [p.5].", "넷째 항목 [p.5]."]
    reasons = " ".join(row["reason"] for row in removed)
    for expected in ("근거([p.N] 또는 관찰 ID) 없음", "근거에 없는 수치: 999",
                     "원고에 없는 문헌: Smith(2021)", "원고에 없는 페이지 인용"):
        assert expected in reasons
    assert letter["proposed_decision"]["decision"] == "재검토 권고"
    letter, removed = validate_letter({"proposed_decision": {
        "decision": "게재 불가", "reason": "x [p.5]", "refs": [oid]}}, "대폭 수정", known, paper)
    assert letter["proposed_decision"] is None and removed[0]["reason"] == "허용 판정이 아님"


def test_letter_keeps_supported_numbers_and_real_citations(paper):
    obs = Observation("minor", "표본 수 보고", [3], "응답자는 N = 412이다", "영향", "조치", "high")
    letter, removed = validate_letter({"summary": [
        {"text": "표본 412명과 Kohring(2007) 척도는 원고 그대로다 [p.3].", "refs": []}]},
        "소폭 수정", {obs.observation_id: obs}, paper)
    assert len(letter["summary"]) == 1 and not removed


# -- pipeline ------------------------------------------------------------------
class ChiefStub(FindingsStub):
    def chat(self, system, user, max_tokens=None, json_mode=False, **kwargs):
        if json_mode and "'총괄 편집장'" in user and "검토 계획" in user:
            self.prompts.append(user)
            return json.dumps({"reviewers": ["A", "B"], "focus": {"B": ["evidence"]},
                               "design_criteria": {"B": ["survey"]},
                               "fields": ["platform-algorithm"], "rebuttal": True,
                               "priority_sections": ["method", "results"],
                               "reason": "설문 원고"})
        if json_mode and "'총괄 편집장'" in user and "편집장 총평" in user:
            self.prompts.append(user)
            oid = re.search(r"^([0-9a-f]{12}) \|", user, re.M).group(1)
            return json.dumps({
                "summary": [{"text": "결론의 과장이 판정을 정했다.", "refs": [oid]},
                            {"text": "근거 없는 문장이다.", "refs": []}],
                "top_revisions": [{"text": "결론을 결과 범위로 한정한다 [p.5].", "refs": [oid]},
                                  {"text": "표본 999명을 보고한다 [p.3].", "refs": []}],
                "disagreements": [],
                "proposed_decision": {"decision": "재검토 권고",
                                      "reason": "핵심 결론이 흔들린다.", "refs": [oid]}},
                ensure_ascii=False)
        return super().chat(system, user, max_tokens=max_tokens, json_mode=json_mode, **kwargs)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_pipeline_chief_plan_rereview_letter(tmp_path, monkeypatch):
    llm = ChiefStub()
    v2_stub.setup_library(tmp_path, lambda fake: monkeypatch.setattr(
        "media_review.literature.database.load_pdf", lambda *a, **k: fake))
    v2_stub.write_catalog(tmp_path / "catalog.json")
    pipeline, run_dir, _ = run_pipeline(tmp_path, monkeypatch, "balanced", llm=llm,
                                        chief=True)
    # reader 1 + plan 1 + A, B 2 (C dropped by the plan) + editorial 1 +
    # re-review 1 (survey checks absent and unraised) + letter 1
    assert pipeline.llm_calls == 7
    plan = read(run_dir / "plan.json")
    assert plan["status"] == "completed" and plan["adopted"]["reviewers"] == ["A", "B"]
    assert plan["llm_draft"]["rebuttal"] is True and not plan["substitutions"]
    assert not (run_dir / "specialists" / "industry.md").exists()
    b_prompt = next(p for p in llm.prompts if "'방법론·통계 심사위원'" in p
                    and "총괄 편집장 지시" in p)
    assert "설문 기준" in b_prompt and "연구 방법(method)" in b_prompt
    rereview = read(run_dir / "chief_rereview.json")
    assert rereview["candidate"]["kind"] == "missed_design" and rereview["calls"] == 1
    letter = read(run_dir / "chief_letter.json")
    assert letter["decision"] == "대폭 수정"
    assert len(letter["letter"]["summary"]) == 1 and len(letter["letter"]["top_revisions"]) == 1
    assert len(letter["removed"]) == 2
    final = (run_dir / "final_review.md").read_text(encoding="utf-8")
    assert final.startswith("# 편집장 총평")
    assert "## 편집장 조정 제안" in final and "'재검토 권고'" in final
    assert re.search(r"^# 판정\n대폭 수정", final, re.M)  # verdict not overwritten
    result = read(run_dir / "result.json")
    assert result["meta"]["llm_calls"] == 7
    state = read(run_dir / "run_state.json")
    assert state["chief"] is True and state["status"] == "completed"
    calls = [row["stage"] for row in read(run_dir / "call_log.json")]
    assert calls.count("chief_plan") == calls.count("chief_letter") == 1
    assert calls.count("chief_rereview") == 1


@pytest.mark.parametrize("mode,plain,with_chief", [
    ("fast", 3, 5), ("balanced", 4, 6), ("precise", 4, 6)])
def test_chief_calls_without_findings(tmp_path, monkeypatch, mode, plain,
                                                        with_chief):
    calls, run_dir, _ = v2_stub.run(
        tmp_path, mode,
        lambda factory: monkeypatch.setattr("media_review.pipeline.create_backend", factory),
        lambda fake: monkeypatch.setattr(
            "media_review.literature.database.load_pdf", lambda *a, **k: fake),
        chief=True)
    # plan 1 + re-review 1 (the stub paper's survey checks are absent and no
    # reviewer raised them); no observations, so no letter call.
    assert calls == with_chief and with_chief == plain + 2
    assert read(run_dir / "plan.json")["status"] == "completed"
    assert read(run_dir / "chief_letter.json")["status"] == "not_needed"
    rereview = read(run_dir / "chief_rereview.json")
    assert rereview["candidate"]["kind"] == "missed_design" and rereview["calls"] == 1


def test_no_chief_leaves_no_chief_artifacts(tmp_path, monkeypatch):
    pipeline, run_dir, _ = run_pipeline(tmp_path, monkeypatch, "fast")
    for name in ("plan.json", "chief_letter.json", "chief_rereview.json"):
        assert not (run_dir / name).exists()
    assert "편집장 총평" not in (run_dir / "final_review.md").read_text(encoding="utf-8")


def test_chief_budget_adds_three_calls():
    assert call_limit("balanced", "local", chief=True) == call_limit("balanced", "local") + 3
    assert call_limit("precise", "full", chief=True) == 11
    assert call_limit("fast", "full", 5, chief=True) == 5  # an explicit cap wins
    assert call_limit("balanced", "local", rebuttal=True, chief=True) == (
        call_limit("balanced", "local") + 2 + 3)


def test_cli_chief_flag():
    from media_review.cli import _config_from_args, build_parser
    for argv, expected in ((["paper.pdf"], False), (["paper.pdf", "--chief"], True),
                           (["paper.pdf", "--no-chief"], False)):
        assert _config_from_args(build_parser().parse_args(argv)).chief is expected
    from media_review.config import ReviewConfig
    assert ReviewConfig().chief is False


# -- cross ---------------------------------------------------------------------
class ChiefCross(FakeCross):
    def chat_with(self, model, system, user, max_tokens=None, json_mode=False):
        if "'총괄 편집장'" in user and "총괄 편집장 재검토 지시" not in user:
            role = "chief_plan" if "검토 계획" in user else "chief_letter"
            self.calls.append((role, model))
            return json.dumps({"reviewers": ["A", "B", "C"]} if role == "chief_plan"
                              else {"summary": []})
        return super().chat_with(model, system, user, max_tokens, json_mode)


@pytest.mark.parametrize("counts,auditor", [
    ({"claude": 2, "codex": 1}, "codex"), ({"claude": 1, "codex": 2}, "claude")])
def test_cross_chief_never_shares_the_auditor_model(tmp_path, monkeypatch, counts, auditor):
    fake = ChiefCross(counts)
    pipeline, fake, run_dir = run_cross(tmp_path, monkeypatch, "balanced", fake=fake,
                                        chief=True)
    models = dict(fake.calls)
    assert models["editorial"] != models["chief_letter"]
    assert models["chief_letter"] == cross.chief_model(models["editorial"])
    assert models["chief_plan"] == cross.CHIEF_PLAN_MODEL
    stages = read(run_dir / "cross_models.json")["stages"]
    assert stages["chief_letter"] == models["chief_letter"]


# -- rebuttal wiring -----------------------------------------------------------
class RebuttalChiefStub(ChiefStub):
    """The editor drops O1 for weak evidence and the reviewer contests it;
    the chief's plan sets rebuttal to `plan_rebuttal`."""

    def __init__(self, plan_rebuttal):
        super().__init__()
        self.plan_rebuttal = plan_rebuttal
        self.rebuttal_prompts = []

    def chat(self, system, user, max_tokens=None, json_mode=False, **kwargs):
        if json_mode and "'총괄 편집장'" in user and "검토 계획" in user:
            self.prompts.append(user)
            return json.dumps({"reviewers": ["A", "B"], "rebuttal": self.plan_rebuttal})
        if json_mode and "한 번만 소명한다" in user:
            self.rebuttal_prompts.append(user)
            return json.dumps({"rebuttals": [{"obs_id": "O1", "stance": "accept",
                                              "reason": "수용"}]}, ensure_ascii=False)
        if json_mode and "'편집 감수자'" in user:
            self.prompts.append(user)
            return json.dumps({"audit": [
                {"obs_id": "O1", "action": "drop", "reason": "인용이 판단을 받치지 않음 [p.5]"},
                {"obs_id": "O2", "action": "keep", "reason": "인용이 받침 [p.3]"}],
                "verify": [], "disagreement": [], "revisions": []}, ensure_ascii=False)
        return super().chat(system, user, max_tokens=max_tokens, json_mode=json_mode, **kwargs)


@pytest.mark.parametrize("chief,setting,plan_rebuttal,on,calls,limit", [
    # chief on: reader, plan, A, B, editor, re-review, letter = 7; cap 9+3
    (True, None, True, True, 8, 14),
    (True, None, False, False, 7, 12),
    (True, True, False, True, 8, 14),
    (True, False, True, False, 7, 12),
    # chief off: reader, A, B, C, editor = 5; cap 9
    (False, None, True, False, 5, 9),
    (False, True, True, True, 6, 11),
    (False, False, True, False, 5, 9),
])
def test_rebuttal_follows_config_then_chief_plan(tmp_path, monkeypatch, chief, setting,
                                                 plan_rebuttal, on, calls, limit):
    import test_editorial_v2 as base
    original = base.ReviewConfig
    monkeypatch.setattr(base, "ReviewConfig",
                        lambda **kwargs: original(rebuttal=setting, **kwargs))
    v2_stub.setup_library(tmp_path, lambda fake: monkeypatch.setattr(
        "media_review.literature.database.load_pdf", lambda *a, **k: fake))
    v2_stub.write_catalog(tmp_path / "catalog.json")
    llm = RebuttalChiefStub(plan_rebuttal)
    pipeline, run_dir, _ = run_pipeline(tmp_path, monkeypatch, "balanced", llm=llm,
                                        chief=chief)
    assert (run_dir / "rebuttal.json").exists() is on
    assert len(llm.rebuttal_prompts) == (1 if on else 0)
    budget = read(run_dir / "call_budget.json")
    assert (pipeline.llm_calls, budget["limit"]) == (calls, limit)
    assert budget["skipped_stages"] == []
    if on and chief:  # order: editor, rebuttal, re-review, letter
        names = [row["stage"] for row in pipeline.call_log]
        rebut = next(i for i, name in enumerate(names) if name.startswith("rebuttal"))
        assert names.index("editorial") < rebut < names.index("chief_letter")
