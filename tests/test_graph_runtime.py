"""Run the optional graph over a stub manuscript and the counted backend."""

import json
import sys

import pytest

import v2_stub
from media_review.budget import ModelCallFailed, call_limit
from media_review.config import ReviewConfig
from media_review.graph.runtime import harden
from media_review.models import Observation, ReviewArtifact
from media_review.pipeline import ReviewPipeline

if sys.version_info < (3, 10):
    pytest.skip("LangGraph requires Python 3.10+", allow_module_level=True)
harden()
pytest.importorskip("langgraph")

from media_review.graph.build import _challengers, run_graph
from media_review.graph.dialogue import make_target


def _artifact(key, page, claim, model=""):
    quote = v2_stub.PAGES[page].split("\n")[-1].split(". ")[0]
    row = Observation("major", claim, [page], quote, "해석이 달라진다", "범위를 설명하라", "high")
    return ReviewArtifact(key, key, "", {"reviewer": key, "model": model}, [row])


def run_stub(cap, fail_stage="", max_loops=1, cross=False, rounds=2):
    pipeline = ReviewPipeline(ReviewConfig())
    paper = v2_stub.make_paper()
    stages = []
    pending = [_artifact("A", 2, "새로운 이론 범위의 근거가 필요하다", "claude" if cross else "")]

    class GraphStub(v2_stub.StubLLM):
        def chat(self, system, user, max_tokens=None, json_mode=False):
            stage = pipeline._call_stage.get()
            assert max_tokens and json_mode
            stages.append(stage)
            self.prompts.append(user)
            if fail_stage == stage:
                raise ModelCallFailed("codex")
            if stage.startswith("graph_challenge_"):
                selected = json.loads(user.splitlines()[-1])
                return json.dumps({"challenges": [{
                    "target": row["target"], "stance": "dispute", "reason": "쪽에서 반박을 확인했다",
                    "evidence": {"page": row["pages"][0], "quote": row["quote"]},
                } for row in selected]})
            if stage.startswith("graph_response_"):
                return '{"responses":[]}'
            if stage == "graph_chief_arbiter":
                return '{"merges":[],"rulings":[]}'
            assert stage == "graph_chief_gate"
            return json.dumps({"decision": "followup", "followups": [{
                "reviewer": "A", "pages": [2], "question": "범위를 확인하라" + "다" * stages.count(stage)
            }]})

    backend = GraphStub()
    llm = pipeline._counted_backend(backend, cap)

    def followup(key, pages, question):
        assert key == "A" and pages == [2] and question.startswith("범위를 확인하라")
        llm.chat("심사", question, max_tokens=10, json_mode=True)
        return list(pending)

    # Followups use the same counted wrapper as all other calls.
    def review(key, pages, question):
        stage = pipeline._call_stage.get()
        stages.append(stage)
        original = backend.chat
        backend.chat = lambda *_a, **_k: "{}"
        try:
            return followup(key, pages, question)
        finally:
            backend.chat = original

    models = {"A": ("claude" if cross else "",), "B": ("codex" if cross else "",)}
    initial = [_artifact("A", 2, "처치 문구가 혼재한다", models["A"][0]),
               _artifact("B", 3, "표본 제외 흐름을 다시 설명해야 한다", models["B"][0])]
    state = run_graph(initial, paper, {}, models, llm, review,
                      lambda: pipeline.llm_calls, lambda: cap - pipeline.llm_calls,
                      pipeline.cross_stage_models, cross=cross, rounds=rounds, max_loops=max_loops)
    assert pipeline.llm_calls == state["calls_used"] == sum(row["calls"] for row in state["trace"])
    assert pipeline.llm_calls <= cap
    return state, stages, backend.prompts, pipeline.cross_stage_models


def test_followup_only_reopens_new_findings_and_obeys_loop_cap():
    cap = call_limit("balanced", "local", graph=True)
    state, stages, prompts, models = run_stub(cap, cross=True)
    assert [row["node"] for row in state["trace"]] == [
        "cross_exam", "chief_gate", "followup", "cross_exam", "chief_gate", "arbiter", "finish"]
    assert state["loop"] == stages.count("graph_followup_A") == 1
    assert [row["target"] for row in state["dialogue"]["challenges"] if row["loop"] == 1] == ["O3"]
    assert models["graph_challenge_B"] == "codex"
    assert models["graph_challenge_A"] == "claude"
    assert models["graph_response_A"] == "claude"
    assert all(row["status"] == "disputed" for row in state["dialogue"]["final"].values())
    assert any("새로운 이론 범위" in prompt for prompt in prompts)


@pytest.mark.parametrize("cap,fail,stage,reason", [
    (1, "", "graph_challenge_B", "call_limit"),
    (10, "graph_response_A", "graph_response_A", "cli_error"),
    (5, "", "graph_followup_A", "call_limit"),
])
def test_graph_finishes_with_partial_results(cap, fail, stage, reason):
    state, _, _, _ = run_stub(cap, fail)
    assert state["done"]
    assert state["trace"][-1]["node"] == "finish"
    expected = [(stage, "미수행", reason)]
    if stage == "graph_followup_A":      # the call cap is gone, so the chief's final step is skipped too
        expected.append(("graph_chief_arbiter", "미수행", "call_limit"))
    assert [(row["stage"], row["status"], row["reason"]) for row in state["skipped"]] == expected
    assert any(row["status"] == "disputed" for row in state["dialogue"]["final"].values())
    assert sum(len(review.observations) for review in state["reviews"]) == 2


def test_single_round_and_zero_loops():
    state, stages, _, _ = run_stub(10, rounds=1, max_loops=0)
    # No follow-up loop: the chief's gap check is not asked, only the final consolidation.
    assert stages == ["graph_challenge_A", "graph_challenge_B", "graph_chief_arbiter"]
    assert state["loop"] == 0


def test_full_cross_uses_distinct_reviewers_and_opposite_providers():
    models = {"A": ("claude", "codex"), "B": ("codex", "claude"), "C": ("codex",)}
    targets = {}
    for key, providers in models.items():
        for provider in providers:
            review = _artifact(key, 2, "쪽을 다시 살펴야 한다", provider)
            targets[key + provider] = make_target(review, review.observations[0], v2_stub.PAGES)
    groups = _challengers(targets, models, cross=True)
    assert len(groups) == len({key for key, _ in groups}) == 3
    assert set().union(*(group.keys() for group in groups.values())) == set(targets)
    for (key, provider), items in groups.items():
        assert all(key != item.author[0] and provider != item.author[1] for item in items.values())
