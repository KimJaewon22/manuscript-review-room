import json
import subprocess

from media_review.agents.reviewer_agents import ReviewerAgent
from media_review.cli import _config_from_args, build_parser
from media_review.config import ReviewConfig
from media_review.llm import ClaudeCliBackend, CodexCliBackend, current_response_metadata
from media_review.model_tiers import current_stage
from media_review.models import Chunk, Paper
from media_review.pipeline import _cache_key, _effective_prompt_version


def test_reviewer_max_tokens_cli_and_split_flags_are_opt_in():
    assert ReviewConfig(full_input=False, referee_mode=False).reviewer_max_tokens == 2000
    assert ReviewConfig(full_input=False, referee_mode=False).split_a is False
    defaults = _config_from_args(build_parser().parse_args(["paper.pdf"]))
    assert defaults.reviewer_max_tokens == 2000 and defaults.split_a is False
    configured = _config_from_args(build_parser().parse_args([
        "paper.pdf", "--reviewer-max-tokens", "1234", "--split-a"]))
    assert configured.reviewer_max_tokens == 1234 and configured.split_a is True
    assert "-splita-v1" not in _effective_prompt_version(ReviewConfig(full_input=False, referee_mode=False))
    assert _effective_prompt_version(ReviewConfig(full_input=False, referee_mode=False, split_a=True)).endswith("-splita-v1")
    assert _cache_key(ReviewConfig(full_input=False, referee_mode=False)) == _cache_key(ReviewConfig(full_input=False, referee_mode=False, split_a=False))


def test_split_a_instances_use_one_lens_and_keep_stage_routing():
    original = ReviewerAgent(None, "A", mode="fast", profile="full")
    split = [ReviewerAgent(None, "A", mode="fast", profile="full", lens_only=lens)
             for lens in original.lenses]
    assert tuple(agent.lenses[0] for agent in split) == ("argument", "theory", "industry")
    assert all(len(agent.lenses) == 1 for agent in split)
    assert all(agent.stage_id == "A" for agent in split)
    assert len({agent.cache_id for agent in split}) == 3
    prompt = split[0]._prompt({}, {"map": {}, "claims": []}, "[p.1] source", "scope")
    assert "- argument:" in prompt and "- industry:" not in prompt


def test_default_reviewer_prompt_has_unsplit_lenses():
    agent = ReviewerAgent(None, "A", mode="fast", profile="full")
    prompt = agent._prompt({}, {"map": {}, "claims": []}, "[p.1] source", "scope")
    assert "- argument:" in prompt and "- theory:" in prompt and "- industry:" in prompt


def test_codex_cli_receives_requested_output_cap(monkeypatch):
    backend = object.__new__(CodexCliBackend)
    backend.executable = "codex"
    backend.retries = 0
    backend.timeout = 5
    backend.model_tier = "uniform"
    seen = {}

    def fake_run(args, **kwargs):
        seen["args"] = args
        return subprocess.CompletedProcess(args, 0, stdout="{}", stderr="")

    monkeypatch.setattr("media_review.llm.subprocess.run", fake_run)
    token = current_stage.set("reviewer_A")
    try:
        assert backend.chat("system", "request", max_tokens=1234, json_mode=True) == "{}"
    finally:
        current_stage.reset(token)
    assert "model_max_output_tokens=1234" in seen["args"]
    assert current_response_metadata.get()["max_tokens_applied"] is True


def test_claude_cli_receives_output_cap_and_reports_truncation_metadata(monkeypatch):
    backend = object.__new__(ClaudeCliBackend)
    backend.executable = "claude"
    backend.retries = 0
    backend.timeout = 5
    backend.model_tier = "uniform"
    seen = {}

    def fake_run(args, **kwargs):
        seen["env"] = kwargs["env"]
        output = json.dumps({"result": "{}", "stop_reason": "max_tokens"})
        return subprocess.CompletedProcess(args, 0, stdout=output, stderr="")

    monkeypatch.setattr("media_review.llm.subprocess.run", fake_run)
    token = current_stage.set("reviewer_A")
    try:
        assert backend.chat("system", "request", max_tokens=1234, json_mode=True) == "{}"
    finally:
        current_stage.reset(token)
    assert seen["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "32000"
    assert current_response_metadata.get()["truncated"] is True


def test_reviewer_trace_records_repair_attempt(monkeypatch):
    class FakeLLM:
        def __init__(self):
            self.responses = iter(["not-json", '{"observations":[],"novelty":[]}'])
            self.max_tokens = []

        def chat(self, system, user, max_tokens=None, json_mode=False):
            self.max_tokens.append(max_tokens)
            return next(self.responses)

    page = "Introduction\nThis is a synthetic argument about media effects."
    paper = Paper("repair-test", "synthetic.pdf", 1,
                  [Chunk("C1", [1], page, {1: page})], {1: page})
    llm = FakeLLM()
    agent = ReviewerAgent(llm, "A", mode="fast", profile="full", max_tokens=1234)
    outcome = agent.review(paper, {"sections": [], "lit_hits": []}, {"map": {}, "claims": []})
    responses = outcome["trace"]["inputs"][0]["responses"]
    assert llm.max_tokens == [1234, 1234]
    assert [row["repair"] for row in responses] == [False, True]
    assert responses[0]["repair_required"] is True
    assert responses[0]["json_validation_failed"] is True
