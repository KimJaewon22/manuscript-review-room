import json
import subprocess

from media_review.agents.reader_agent import _json_object
from media_review.agents.reviewer_agents import ReviewerAgent
from media_review.budget import ModelCallFailed
from media_review.llm import (
    CliCallError, ClaudeCliBackend, current_response_metadata, current_stage,
)
from media_review.model_tiers import claude_args
from media_review.models import Paper
from media_review.pipeline import _split_a_extra_calls


def test_json_parser_accepts_fenced_json_and_rejects_truncated_output():
    assert _json_object('```json\n{"observations": []}\n```') == {"observations": []}
    assert _json_object('Here is the result:\n{"observations": []}') == {"observations": []}
    try:
        _json_object('{"observations": [')
    except (ValueError, TypeError):
        pass
    else:
        raise AssertionError("truncated JSON must be rejected and sent through repair")


def test_reviewer_repairs_truncated_cli_result_with_fenced_json():
    class FakeLLM:
        def __init__(self):
            self.responses = ['{"observations": [',
                              '```json\n{"observations": [], "novelty": []}\n```']
            self.prompts = []

        def chat(self, system, user, max_tokens=None, json_mode=False):
            self.prompts.append(user)
            return self.responses.pop(0)

    llm = FakeLLM()
    reviewer = ReviewerAgent(llm, "A", mode="fast", profile="full")
    outcome = reviewer.review(
        Paper("synthetic", "synthetic.pdf", 1, page_texts={1: "Synthetic source text."}),
        {}, {"map": {}, "claims": []}, pages=[1],
    )
    assert outcome["llm_calls"] == 2
    assert len(llm.prompts) == 2
    responses = outcome["trace"]["inputs"][0]["responses"]
    assert [row["repair"] for row in responses] == [False, True]
    assert not outcome["trace"]["inputs"][0].get("status") == "cli_error"


def test_reviewer_cli_failure_is_not_mistaken_for_call_cap():
    class FakeLLM:
        def __init__(self):
            self.calls = 0

        def chat(self, system, user, max_tokens=None, json_mode=False):
            self.calls += 1
            if self.calls == 1:
                raise ModelCallFailed("claude", "exit 1", reason="cli_error", exit_code=1)
            return '{"observations": [], "novelty": []}'

    reviewer = ReviewerAgent(FakeLLM(), "A", mode="fast", profile="full")
    reviewer.inputs = lambda paper, pre: ([( [1], "[p.1]\nfirst", "part 1"),
                                            ([2], "[p.2]\nsecond", "part 2")], [])
    outcome = reviewer.review(
        Paper("synthetic", "synthetic.pdf", 2,
              page_texts={1: "First source page.", 2: "Second source page."}),
        {}, {"map": {}, "claims": []},
    )
    assert outcome["llm_calls"] == 1
    assert outcome["failed_chunks"] == 1 and outcome["skipped_chunks"] == 0
    assert outcome["trace"]["inputs"][0]["status"] == "cli_error"
    assert outcome["trace"]["inputs"][1]["status"] == "called"


def test_claude_exit_one_retries_and_uses_tiered_model(monkeypatch):
    backend = object.__new__(ClaudeCliBackend)
    backend.executable = "claude"
    backend.retries = 1
    backend.timeout = 5
    backend.model_tier = "tiered"
    responses = [
        subprocess.CompletedProcess(["claude"], 1, stdout="", stderr="temporary failure"),
        subprocess.CompletedProcess(
            ["claude"], 0,
            stdout=json.dumps({"result": '{"observations": []}',
                               "stop_reason": "end_turn"}), stderr=""),
    ]
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        return responses.pop(0)

    monkeypatch.setattr("media_review.llm.subprocess.run", fake_run)
    stage_token = current_stage.set("reviewer_A")
    try:
        assert backend.chat("system", "synthetic prompt", max_tokens=2000, json_mode=True) == (
            '{"observations": []}')
    finally:
        current_stage.reset(stage_token)
    assert len(calls) == 2
    args, kwargs = calls[0]
    assert "--output-format" in args and args[args.index("--output-format") + 1] == "json"
    assert "--json-schema" not in args
    assert "--model" in args and args[args.index("--model") + 1] == "claude-opus-5-5"
    assert kwargs["input"].endswith("synthetic prompt\n\nReturn only valid JSON.")
    assert kwargs["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "32000"
    assert current_response_metadata.get()["finish_reason"] == "end_turn"


def test_claude_timeout_retries_and_non_json_mode_omits_schema(monkeypatch):
    backend = object.__new__(ClaudeCliBackend)
    backend.executable = "claude"
    backend.retries = 1
    backend.timeout = 5
    backend.model_tier = "uniform"
    calls = []

    def fake_run(args, **kwargs):
        calls.append((args, kwargs))
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(args, 5)
        return subprocess.CompletedProcess(
            args, 0, stdout=json.dumps({"result": "plain output"}), stderr="")

    monkeypatch.setattr("media_review.llm.subprocess.run", fake_run)
    assert backend.chat("system", "prompt", json_mode=False) == "plain output"
    assert len(calls) == 2
    assert "--json-schema" not in calls[0][0]


def test_claude_empty_structured_result_is_repaired_from_result_text(monkeypatch):
    backend = object.__new__(ClaudeCliBackend)
    backend.executable = "claude"
    backend.retries = 0
    backend.timeout = 5
    backend.model_tier = "uniform"
    responses = [
        {"result": "{}", "structured_output": {}},
        {"result": '{"observations": [], "novelty": []}', "structured_output": {}},
    ]
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return subprocess.CompletedProcess(
            args, 0, stdout=json.dumps(responses.pop(0)), stderr="")

    monkeypatch.setattr("media_review.llm.subprocess.run", fake_run)
    reviewer = ReviewerAgent(backend, "A", mode="fast", profile="full")
    outcome = reviewer.review(
        Paper("synthetic", "synthetic.pdf", 1,
              page_texts={1: "Synthetic source text."}),
        {}, {"map": {}, "claims": []}, pages=[1],
    )

    assert outcome["llm_calls"] == 2
    assert outcome["trace"]["inputs"][0]["responses"][0]["repair"] is False
    assert outcome["trace"]["inputs"][0]["responses"][1]["repair"] is True
    assert all("--json-schema" not in args for args in calls)


def test_claude_tier_models_match_stage_mapping():
    assert claude_args("tiered", "reviewer_A") == ["--model", "claude-opus-5-5"]
    assert claude_args("tiered", "reader") == ["--model", "claude-sonnet-5-5"]
    assert claude_args("tiered", "literature_search") == ["--model", "claude-haiku-5-5"]


def test_claude_reports_both_exit_attempts_on_repeated_exit_one(monkeypatch):
    backend = object.__new__(ClaudeCliBackend)
    backend.executable = "claude"
    backend.retries = 1
    backend.timeout = 5
    backend.model_tier = "uniform"
    monkeypatch.setattr(
        "media_review.llm.subprocess.run",
        lambda args, **kwargs: subprocess.CompletedProcess(
            args, 1, stdout="", stderr="temporary failure"),
    )
    try:
        backend.chat("system", "request")
    except CliCallError as exc:
        assert exc.attempts == 2 and exc.exit_code == 1
    else:
        raise AssertionError("repeated exit 1 should fail after the configured retry")


def test_split_a_budget_counts_lens_instances_not_each_instances_lenses():
    base = ReviewerAgent(None, "A", mode="fast", profile="full")
    split = [ReviewerAgent(None, "A", mode="fast", profile="full", lens_only=lens)
             for lens in base.lenses]
    assert all(len(agent.lenses) == 1 for agent in split)
    assert _split_a_extra_calls(split) == len(split) - 1
    assert _split_a_extra_calls([ReviewerAgent(None, "A", mode="fast", profile="full")]) == 0
