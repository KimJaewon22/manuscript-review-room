"""v2 rebuttal: a reviewer may contest an editorial drop/downgrade once.
Selection and resolution are deterministic; a restore needs a new quote
that passes validate_observations and an editor reason of weak evidence."""

import json

import pytest

import v2_stub
from media_review import rebuttal
from media_review.agents.editorial_agent import EditorialAgent
from media_review.budget import call_limit
from media_review.config import ReviewConfig
from media_review.models import Observation, ReviewArtifact
from test_editorial_v2 import FindingsStub, run_pipeline

OLD = "저널리즘 실무에 시사점을 준다"
NEW = "유튜브와 네이버 뉴스 플랫폼 이용자의 신뢰 차이"


def obs(quote=OLD, severity="major", page=5):
    return Observation(severity, "결론이 결과 범위를 넘는다", [page], quote, "영향", "조치", "high")


def review_of(*rows, reviewer="A", title="이론·신규성 심사위원", model=None):
    meta = {"reviewer": reviewer, "reviewer_title": title, "lens": "argument"}
    if model:
        meta["model"] = model
    return ReviewArtifact("argument", title, "", meta, list(rows))


def decision(observation, action="drop", reason="인용이 판단을 받치지 않음 [p.5]"):
    return {"obs_id": "O1", "observation_id": observation.observation_id,
            "action": action, "reason": reason}


def selected(row_obs, **kwargs):
    review = review_of(row_obs)
    numbered = EditorialAgent.number([review])
    return rebuttal.select([decision(row_obs, **kwargs)], numbered)[0]


def test_enabled_is_opt_in():
    assert not rebuttal.enabled(ReviewConfig(review_mode="precise"))
    assert not rebuttal.enabled(ReviewConfig(review_mode="balanced"))
    assert rebuttal.enabled(ReviewConfig(review_mode="balanced", rebuttal=True))
    assert not rebuttal.enabled(ReviewConfig(review_mode="precise", rebuttal=False))


def test_budget_adds_two_calls():
    assert call_limit("precise", "full", rebuttal=True) == call_limit("precise", "full") + 2
    assert call_limit("balanced", "local", 3, rebuttal=True) == 3


def test_select_skips_mechanical_and_keeps_and_groups_by_reviewer():
    a, b, c = obs(), obs("다른 구절 하나 더 있음", page=4), obs("세 번째 구절 하나 더", page=4)
    reviews = [review_of(a), review_of(b, reviewer="B", title="방법론"),
               review_of(c, reviewer="C", title="분야")]
    numbered = EditorialAgent.number(reviews)
    audit = [decision(a), decision(b, "downgrade"),
             decision(c, "drop", "근거 페이지가 원고에 없음 [자동]"),
             {**decision(a), "action": "keep", "observation_id": "zzz"}]
    rows = rebuttal.select(audit, numbered)
    assert [row["reviewer"] for row in rows] == ["A", "B"]
    groups, left_out = rebuttal.group(rows + rows[:1])
    assert [name for name, _ in groups] == ["A", "B"] and left_out == []
    three = rebuttal.group(rows + [{**rows[0], "reviewer": "C"}])
    assert len(three[0]) == 2 and three[1] == ["C"]


@pytest.mark.parametrize("reason,weak", [
    ("인용이 판단을 받치지 않음 [p.5]", True), ("근거 부족 [p.4]", True),
    ("인용문이 주장을 뒷받침하지 못함", True), ("다른 관찰과 중복 [p.4]", False),
    ("범위 밖의 지적", False)])
def test_weak_evidence_reason(reason, weak):
    assert rebuttal.is_weak_evidence_reason(reason) is weak


def test_resolve_restores_only_with_valid_new_quote_and_weak_reason():
    paper = v2_stub.make_paper()
    row = selected(obs())
    ok = rebuttal.resolve(row, {"stance": "contest", "reason": "표 근거", "new_quote": NEW,
                                "pages": [5]}, paper)
    assert ok["outcome"] == "restored" and ok["new_quote_valid"]
    # quote not on the page, or the old quote again, or a piece of it
    for quote in ("원고에 없는 구절입니다 정말로", OLD, "저널리즘 실무에", ""):
        bad = rebuttal.resolve(row, {"stance": "contest", "new_quote": quote, "pages": [5]}, paper)
        assert bad["outcome"] == "disputed" and not bad["new_quote_valid"]
    # a valid quote but the editor's reason was not weak evidence: disputed
    other = rebuttal.resolve(selected(obs(), reason="다른 관찰과 중복 [p.4]"),
                             {"stance": "contest", "new_quote": NEW, "pages": [5]}, paper)
    assert other["outcome"] == "disputed" and other["new_quote_valid"]
    for item in (None, {"stance": "accept", "reason": "동의"}, {"stance": "??"}):
        assert rebuttal.resolve(row, item, paper)["outcome"] == "upheld"


def test_restore_moves_one_level_and_keeps_other_decisions():
    first, second = obs(), obs("다른 구절 하나 더 있음", page=4)
    audit = [decision(first), decision(second, "downgrade")]
    records = [{"observation_id": first.observation_id, "outcome": "restored"},
               {"observation_id": second.observation_id, "outcome": "restored"}]
    result = rebuttal.restore(audit, {"records": records})
    assert [row["action"] for row in result] == ["downgrade"]
    assert result[0]["observation_id"] == first.observation_id
    disputed = [{"observation_id": first.observation_id, "outcome": "disputed"}]
    assert rebuttal.restore(audit, {"records": disputed}) == audit


class RebuttalStub(FindingsStub):
    """Editorial drops O1 for weak evidence; the reviewer contests it."""

    def __init__(self, reply):
        super().__init__()
        self.reply = reply
        self.rebuttal_prompts = []

    def chat(self, system, user, max_tokens=None, json_mode=False, **kwargs):
        if json_mode and "한 번만 소명한다" in user:
            self.rebuttal_prompts.append(user)
            return json.dumps(self.reply, ensure_ascii=False)
        if json_mode and "'편집 감수자'" in user:
            self.prompts.append(user)
            return json.dumps({"audit": [
                {"obs_id": "O1", "action": "drop", "reason": "인용이 판단을 받치지 않음 [p.5]"},
                {"obs_id": "O2", "action": "keep", "reason": "인용이 받침 [p.3]"}],
                "verify": [], "disagreement": [], "revisions": []}, ensure_ascii=False)
        return super().chat(system, user, max_tokens=max_tokens, json_mode=json_mode, **kwargs)


def final_text(run_dir):
    return (run_dir / "final_review.md").read_text(encoding="utf-8")


def test_pipeline_restores_dropped_observation(tmp_path, monkeypatch):
    llm = RebuttalStub({"rebuttals": [{"obs_id": "O1", "stance": "contest", "reason": "대안 구절",
                                       "new_quote": NEW, "pages": [5]}]})
    pipeline, run_dir, _ = run_pipeline(tmp_path, monkeypatch, "balanced", llm=llm) \
        if False else _run(tmp_path, monkeypatch, llm, True)
    record = json.loads((run_dir / "rebuttal.json").read_text(encoding="utf-8"))
    assert record["llm_calls"] == 1 and record["records"][0]["outcome"] == "restored"
    assert len(llm.rebuttal_prompts) == 1 and OLD in llm.rebuttal_prompts[0]
    editorial = json.loads((run_dir / "editorial.json").read_text(encoding="utf-8"))
    assert [row["action"] for row in editorial["audit"] if row["obs_id"] == "O1"] == ["downgrade"]
    assert "# 반론(소명) 결과" in final_text(run_dir) and "[복구]" in final_text(run_dir)
    budget = json.loads((run_dir / "call_budget.json").read_text(encoding="utf-8"))
    assert budget["used"] == pipeline.llm_calls and budget["skipped_stages"] == []


def test_pipeline_marks_dispute_when_new_quote_is_invalid(tmp_path, monkeypatch):
    llm = RebuttalStub({"rebuttals": [{"obs_id": "O1", "stance": "contest", "reason": "여전히 유효",
                                       "new_quote": "원고에 없는 구절입니다 정말로", "pages": [5]}]})
    _, run_dir, _ = _run(tmp_path, monkeypatch, llm, True)
    record = json.loads((run_dir / "rebuttal.json").read_text(encoding="utf-8"))
    assert record["records"][0]["outcome"] == "disputed"
    editorial = json.loads((run_dir / "editorial.json").read_text(encoding="utf-8"))
    assert [row["action"] for row in editorial["audit"] if row["obs_id"] == "O1"] == ["drop"]
    assert "[이견 있음]" in final_text(run_dir)


def test_pipeline_without_rebuttal_makes_no_extra_call(tmp_path, monkeypatch):
    llm = RebuttalStub({"rebuttals": []})
    pipeline, run_dir, _ = _run(tmp_path, monkeypatch, llm, False)
    assert llm.rebuttal_prompts == [] and not (run_dir / "rebuttal.json").exists()
    assert "# 반론(소명) 결과" not in final_text(run_dir)


def _run(tmp_path, monkeypatch, llm, use_rebuttal):
    import test_editorial_v2 as base
    original = base.ReviewConfig

    def config(**kwargs):
        return original(rebuttal=use_rebuttal, **kwargs)

    monkeypatch.setattr(base, "ReviewConfig", config)
    v2_stub.setup_library(tmp_path, lambda fake: monkeypatch.setattr(
        "media_review.literature.database.load_pdf", lambda *a, **k: fake))
    v2_stub.write_catalog(tmp_path / "catalog.json")
    return run_pipeline(tmp_path, monkeypatch, "balanced", llm=llm)
