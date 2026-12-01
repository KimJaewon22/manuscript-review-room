"""A program that briefly holds call_log.json (antivirus, indexer, a reader) must not
abort a review. On Windows that made os.replace raise PermissionError mid-run."""
import json

from media_review.config import ReviewConfig
from media_review.pipeline import ReviewPipeline


def _pipeline(tmp_path):
    pipeline = ReviewPipeline(ReviewConfig(output_root=tmp_path))
    pipeline._call_log_path = tmp_path / "call_log.json"
    pipeline.call_log = [{"call": 1, "stage": "reader", "status": "completed"}]
    return pipeline


def test_transient_permission_error_is_retried_and_the_log_is_written(tmp_path, monkeypatch):
    import os
    real_replace, denied = os.replace, []

    def flaky_replace(src, dst):
        if len(denied) < 3:
            denied.append(1)
            raise PermissionError(5, "Access is denied")
        return real_replace(src, dst)

    monkeypatch.setattr("media_review.pipeline.os.replace", flaky_replace)
    monkeypatch.setattr("media_review.pipeline.time.sleep", lambda _s: None)
    pipeline = _pipeline(tmp_path)
    pipeline._persist_call_log_locked()
    assert len(denied) == 3
    assert json.loads((tmp_path / "call_log.json").read_text(encoding="utf-8"))[0]["stage"] == "reader"


def test_a_log_that_stays_locked_never_raises(tmp_path, monkeypatch):
    def always_denied(src, dst):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr("media_review.pipeline.os.replace", always_denied)
    monkeypatch.setattr("media_review.pipeline.time.sleep", lambda _s: None)
    pipeline = _pipeline(tmp_path)
    pipeline._persist_call_log_locked()      # must not raise: the review goes on
    assert pipeline.call_log[0]["status"] == "completed"   # the in-memory log is intact
