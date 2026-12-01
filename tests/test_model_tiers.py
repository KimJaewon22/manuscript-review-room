import subprocess
from types import SimpleNamespace

import pytest

from media_review.config import ReviewConfig
from media_review.llm import ClaudeCliBackend, CodexCliBackend
from media_review.model_tiers import (
    claude_args, codex_args, current_reasoning_effort, current_stage,
    model_id, stage_tier)


@pytest.mark.parametrize("stage,tier", [
    ("reviewer_A", "high"), ("reviewer_B-codex", "high"), ("reviewer_C", "high"),
    ("editorial", "high"), ("chief_rereview", "high"),
    ("reader", "mid"), ("chief_plan", "mid"), ("chief_letter", "mid"),
    ("rebuttal_A", "mid"), ("source_recheck", "mid"),
    ("literature_search", "low"), ("unassigned", "mid"), ("", "mid"),
])
def test_stage_to_tier(stage, tier):
    assert stage_tier(stage) == tier


def test_tiered_arguments():
    assert claude_args("tiered", "editorial") == ["--model", "claude-opus-5-5"]
    assert claude_args("tiered", "reader") == ["--model", "claude-sonnet-5-5"]
    assert claude_args("tiered", "literature_search") == ["--model", "claude-haiku-5-5"]
    assert codex_args("tiered", "reviewer_A") == [
        "-m", "gpt-6.1-sol", "-c", "model_reasoning_effort=high"]
    assert codex_args("tiered", "chief_plan") == [
        "-m", "gpt-6.1-terra", "-c", "model_reasoning_effort=low"]


def test_editorial_effort_override_is_optional_and_config_scoped():
    assert ReviewConfig().editorial_reasoning_effort is None
    token = current_reasoning_effort.set("low")
    try:
        assert codex_args("tiered", "editorial") == [
            "-m", "gpt-6.1-sol", "-c", "model_reasoning_effort=low"]
        assert codex_args("tiered", "reviewer_B")[-1] == "model_reasoning_effort=high"
    finally:
        current_reasoning_effort.reset(token)


def test_pipeline_applies_editorial_effort_only_during_editorial_stage(tmp_path):
    from media_review.pipeline import ReviewPipeline

    pipeline = ReviewPipeline(ReviewConfig(output_root=tmp_path,
                                           editorial_reasoning_effort="low"))

    class Backend:
        def chat(self, *args, **kwargs):
            assert current_reasoning_effort.get() == "low"
            return "{}"

    counted = pipeline._counted_backend(Backend(), limit=1)
    with counted.stage("editorial"):
        counted.chat("system", "prompt")
    assert current_reasoning_effort.get() is None
    assert codex_args("tiered", "literature_search") == [
        "-m", "gpt-6-luna", "-c", "model_reasoning_effort=low"]


def test_uniform_passes_no_model_arguments():
    for stage in ("editorial", "reader", "literature_search"):
        assert claude_args("uniform", stage) == []
        assert codex_args("uniform", stage) == []
        assert model_id("claude", "uniform", stage) == ""


@pytest.mark.parametrize("tier", ["tiered", "uniform"])
def test_cli_backends_command_line(monkeypatch, tier):
    calls = []
    monkeypatch.setattr("media_review.llm.shutil.which", lambda name: name)
    monkeypatch.setattr("media_review.llm.subprocess.run",
                        lambda command, **kwargs: calls.append(command) or
                        SimpleNamespace(returncode=0, stdout='{"result":"ok"}'))
    config = ReviewConfig(backend="codex", allow_external=True, model_tier=tier)
    token = current_stage.set("editorial")
    try:
        CodexCliBackend(config).chat("s", "u")
        ClaudeCliBackend(config).chat("s", "u")
    finally:
        current_stage.reset(token)
    codex, claude = calls
    assert codex[-1] == "-" and claude[-1] != "-"
    if tier == "tiered":
        assert codex[codex.index("-m") + 1] == "gpt-6.1-sol"
        assert "model_reasoning_effort=high" in codex
        assert claude[claude.index("--model") + 1] == "claude-opus-5-5"
    else:
        # uniform = the CLI's own model: no model or reasoning-effort override ...
        assert "-m" not in codex and "--model" not in claude
        assert not [part for part in codex if part.startswith("model")]
    # ... while the data-protection flag is independent of the tier
    assert 'web_search="disabled"' in codex


def test_pipeline_records_model_id(tmp_path, monkeypatch):
    from media_review.pipeline import ReviewPipeline
    monkeypatch.setattr("media_review.llm.shutil.which", lambda name: name)
    monkeypatch.setattr("media_review.llm.subprocess.run",
                        lambda command, **kwargs: SimpleNamespace(
                            returncode=0, stdout='{"result":"ok"}'))
    pipeline = ReviewPipeline(ReviewConfig(
        backend="claude", allow_external=True, output_root=tmp_path))
    llm = pipeline._counted_backend(ClaudeCliBackend(pipeline.config))
    with llm.stage("reader"):
        llm.chat("s", "u")
    with llm.stage("literature_search"):
        llm.chat("s", "u")
    assert [row["model_id"] for row in pipeline.call_log] == [
        "claude-sonnet-5-5", "claude-haiku-5-5"]


def test_final_codex_tier_model_mapping():
    from media_review.model_tiers import TIER_MODELS, HIGH, MID, LOW
    assert TIER_MODELS[HIGH][1:] == ("gpt-6.1-sol", "high")
    assert TIER_MODELS[MID][1:] == ("gpt-6.1-terra", "low")
    assert TIER_MODELS[LOW][1:] == ("gpt-6-luna", "low")
