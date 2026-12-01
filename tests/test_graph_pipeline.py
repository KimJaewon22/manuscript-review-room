import json
import sys

import pytest

import v2_stub
from media_review.cli import build_parser
from media_review.config import ReviewConfig
from media_review.graph.runtime import harden
from media_review.pipeline import ReviewPipeline, _cache_key
from media_review.user_messages import GRAPH_UNAVAILABLE, friendly_input_error


def _run(root, monkeypatch, **config):
    root.mkdir()
    return v2_stub.run(
        root, "fast",
        lambda factory: monkeypatch.setattr("media_review.pipeline.create_backend", factory),
        lambda paper: monkeypatch.setattr("media_review.literature.database.load_pdf",
                                         lambda *_a, **_k: paper),
        **config)


def _require_langgraph():
    if sys.version_info < (3, 10):
        pytest.skip("LangGraph requires Python 3.10+")
    harden()
    pytest.importorskip("langgraph")


def test_pipeline_flag_preserves_calls_and_artifact_inventory(tmp_path, monkeypatch):
    args = build_parser().parse_args(["a.pdf", "--orchestrator", "pipeline"])
    default_calls, default_dir, default = _run(tmp_path / "default", monkeypatch)
    explicit_calls, explicit_dir, explicit = _run(
        tmp_path / "explicit", monkeypatch, orchestrator=args.orchestrator)
    assert default_calls == explicit_calls
    assert default.prompts == explicit.prompts
    for directory in (default_dir, explicit_dir):
        assert not (directory / "dialogue.json").exists()
        assert not (directory / "graph_trace.json").exists()
    assert {p.relative_to(default_dir) for p in default_dir.rglob("*")} == {
        p.relative_to(explicit_dir) for p in explicit_dir.rglob("*")}


def test_graph_options_and_localized_availability(monkeypatch):
    assert _cache_key(ReviewConfig()) != _cache_key(ReviewConfig(orchestrator="graph"))
    assert _cache_key(ReviewConfig(orchestrator="graph")) != _cache_key(
        ReviewConfig(orchestrator="graph", graph_rounds=1))
    monkeypatch.setattr("media_review.graph.runtime.available", lambda: False)
    with pytest.raises(ValueError) as error:
        ReviewPipeline(ReviewConfig(orchestrator="graph"))
    assert friendly_input_error(error.value) == GRAPH_UNAVAILABLE


class PipelineStub(v2_stub.StubLLM):
    quote = "선택적 노출 이론(Stroud, 2008)과 김철수(2019)의 논의를 따른다."
    initial_claim = "선택적 노출 이론과 연구 가설을 연결하는 기제가 불명확하다"
    new_claim = "추천 이용과 뉴스 신뢰의 관계가 플랫폼에 따라 달라지는지 설명이 필요하다"
    out_of_scope = "응답자 모집에 관한 구체적인 설명이 필요하다"

    def chat(self, system, user, max_tokens=None, json_mode=False):
        def finding(claim, page=2, quote=self.quote):
            return {"claim": claim, "severity": "major", "confidence": "high", "lens": "theory",
                    "pages": [page], "evidence_quote": quote,
                    "impact": "이론 적용의 범위를 판단하기 어렵다", "action": "근거와 적용 범위를 명시하라"}

        if user.startswith("교차 심사 챌린지"):
            rows = json.loads(user.splitlines()[-1])
            result = {"challenges": [{"target": row["target"], "stance": "dispute",
                                      "reason": "원문으로는 강한 주장을 뒷받침하기 어렵다",
                                      "evidence": {"page": row["pages"][0], "quote": row["quote"]}}
                                     for row in rows if row["claim"] == self.initial_claim]}
        elif user.startswith("교차 심사 응답"):
            result = {"responses": [{"target": "O1", "action": "maintain", "reason": "현재 설명을 유지한다"}]}
        elif user.startswith("교차 심사 총괄"):
            result = {"decision": "followup", "followups": [
                {"reviewer": "A", "pages": [2], "question": "플랫폼에 따른 차이를 확인하라"}]}
        elif "<총괄 편집장 재검토 질문>" in user:
            result = {"observations": [finding(self.new_claim), finding(
                self.out_of_scope, 3, "설문은 2023년 5월에 수집하였다.")]}
        elif "lens=argument|theory|industry;" in user:
            result = {"observations": [finding(self.initial_claim)]}
        else:
            return super().chat(system, user, max_tokens=max_tokens, json_mode=json_mode)
        self.prompts.append(user)
        return json.dumps(result, ensure_ascii=False)


def test_graph_pipeline_uses_selected_pages_and_passes_editorial_ids(tmp_path, monkeypatch):
    _require_langgraph()
    _, directory, backend = _run(tmp_path / "graph", monkeypatch, orchestrator="graph",
                                 llm=PipelineStub())
    dialogue = json.loads((directory / "dialogue.json").read_text(encoding="utf-8"))
    trace = json.loads((directory / "graph_trace.json").read_text(encoding="utf-8"))
    state = json.loads((directory / "run_state.json").read_text(encoding="utf-8"))
    assert state["orchestrator"] == "graph"
    assert trace["loops"] == 1
    assert trace["calls_used"] == 7        # six graph calls + the chief final consolidation
    assert [row["status"] for row in dialogue["final"].values()] == ["disputed", "unchanged"]
    prompt = next(prompt for prompt in backend.prompts if "<교차 심사 논쟁 중>" in prompt)
    assert '"id": "O1"' in prompt
    report = (directory / "final_review.md").read_text(encoding="utf-8")
    assert backend.new_claim in report
    assert backend.out_of_scope not in report
    assert backend.quote not in (directory / "dialogue.json").read_text(encoding="utf-8")

    pipeline = ReviewPipeline(ReviewConfig(
        output_root=directory.parents[1], library_root=directory.parents[1] / "library",
        review_mode="fast"))
    pipeline._review(v2_stub.make_paper(), directory.parent)
    state = json.loads((directory / "run_state.json").read_text(encoding="utf-8"))
    assert state["orchestrator"] == "pipeline"
    assert not (directory / "dialogue.json").exists()
    assert not (directory / "graph_trace.json").exists()


def test_pipeline_graph_records_skipped_after_explicit_cap(tmp_path, monkeypatch):
    _require_langgraph()
    calls, directory, _ = _run(tmp_path / "partial", monkeypatch, orchestrator="graph",
                               llm=PipelineStub(), max_llm_calls=1)
    state = json.loads((directory / "run_state.json").read_text(encoding="utf-8"))
    assert calls == 1
    assert any(row["stage"] == "graph_chief_gate" and row["status"] == "미수행"
               for row in state["skipped_stages"])
    assert (directory / "result.json").is_file()
