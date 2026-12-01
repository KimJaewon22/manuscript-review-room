import json

from media_review.api_server import ReviewAPIServer
from media_review.config import ReviewConfig
from media_review.pipeline import ReviewPipeline
from media_review.result import effective_model, write_result
from media_review.models import Paper
from media_review.llm import CliCallError
from media_review.budget import ModelCallFailed


def test_external_backend_models_are_recorded_without_schema_change(tmp_path):
    for backend, expected in (("claude", "claude-cli"), ("codex", "codex-cli")):
        config = ReviewConfig(backend=backend, output_root=tmp_path / backend,
                              library_root=tmp_path / "library")
        assert effective_model(config) == expected
        run = tmp_path / backend
        run.mkdir()
        (run / "observations.json").write_text("[]", encoding="utf-8")
        (run / "revisions.json").write_text("[]", encoding="utf-8")
        result = write_result(run, Paper("a" * 16, "synthetic.pdf", 1),
                              config, 1, 2, 0)
        assert result["meta"]["model"] == expected
        assert result["schema_version"] == "0.1"
        assert set(result["meta"]) >= {"model", "backend"}


def test_counted_backend_logs_stage_duration_and_json_repair(tmp_path):
    pipeline = ReviewPipeline(ReviewConfig(output_root=tmp_path))

    class Backend:
        def chat(self, *args, **kwargs):
            return "{}"

    counted = pipeline._counted_backend(Backend(), limit=2)
    with counted.stage("reader"):
        counted.chat("system", "normal request")
        counted.chat("system", "이전 출력은 다음 검증에 실패했다: invalid")
    assert [item["stage"] for item in pipeline.call_log] == ["reader", "reader"]
    assert [item["json_repair"] for item in pipeline.call_log] == [False, True]
    assert all(item["duration_s"] >= 0 and item["started_at"].endswith("+00:00")
               for item in pipeline.call_log)
    assert all(item["ended_at"].endswith("+00:00") and item["output_chars"] == 2
               for item in pipeline.call_log)
    assert all(item["status"] == "completed" for item in pipeline.call_log)


def test_call_log_is_saved_before_backend_and_updated_with_cli_failure(tmp_path):
    pipeline = ReviewPipeline(ReviewConfig(output_root=tmp_path))
    pipeline._call_log_path = tmp_path / "call_log.json"

    class Backend:
        def chat(self, *args, **kwargs):
            row = json.loads(pipeline._call_log_path.read_text(encoding="utf-8"))[0]
            assert row["status"] == "running"
            raise CliCallError("CLI timed out", reason="timeout", stderr="deadline")

    counted = pipeline._counted_backend(Backend(), limit=2)
    import pytest
    with pytest.raises(ModelCallFailed) as error:
        with counted.stage("reader"):
            counted.chat("system", "prompt must never be logged")
    assert error.value.reason == "timeout"
    row = json.loads(pipeline._call_log_path.read_text(encoding="utf-8"))[0]
    assert row["status"] == "timeout" and row["stderr_summary"] == "deadline"
    assert row["ended_at"].endswith("+00:00") and row["output_chars"] is None
    assert row["input_chars"] == len("system") + len("prompt must never be logged")
    assert "prompt must never be logged" not in pipeline._call_log_path.read_text(encoding="utf-8")


def test_single_cli_failure_is_a_stage_failure_with_reason(tmp_path):
    pipeline = ReviewPipeline(ReviewConfig(backend="claude", allow_external=True,
                                           output_root=tmp_path))
    pipeline._call_log_path = tmp_path / "call_log.json"

    class Backend:
        def chat(self, *args, **kwargs):
            raise CliCallError("timed out", reason="timeout")

    counted = pipeline._counted_backend(Backend(), limit=2)
    import pytest
    with pytest.raises(ModelCallFailed) as error:
        with counted.stage("reader"):
            counted.chat("system", "prompt")
    assert error.value.reason == "timeout"
    assert pipeline.cross_failures["reader"]["reason"] == "timeout"


def test_api_run_directory_resolves_mode_and_backend_variant(tmp_path):
    server = ReviewAPIServer(0, ReviewConfig(output_root=tmp_path))
    try:
        assert server.run_dir("a" * 16 + "-precise-claude") == (
            tmp_path / ("a" * 16) / "precise-claude").resolve()
        assert server.run_dir("a" * 16) == (tmp_path / ("a" * 16)).resolve()
    finally:
        server.server_close()
