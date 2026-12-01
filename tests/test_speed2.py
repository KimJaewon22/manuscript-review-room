import json
import re

from media_review.agents.editorial_agent import EditorialAgent
from media_review.cli import _config_from_args, build_parser
from media_review.config import ReviewConfig
from media_review.llm import current_response_metadata
from media_review.models import Observation, ReviewArtifact
from media_review.pipeline import (_cache_key, _effective_prompt_version,
                                   _reviewer_worker_count)


class _Agent:
    def __init__(self, key):
        self.key = key


def test_split_a_workers_cover_every_lens_default_unchanged():
    reviewers = [_Agent("A")] * 3 + [_Agent("B")]
    assert _reviewer_worker_count(ReviewConfig(), reviewers) == 2
    assert _reviewer_worker_count(ReviewConfig(split_a=True), reviewers) == 3
    assert _reviewer_worker_count(ReviewConfig(split_a=True, specialist_workers=4), reviewers) == 4
    assert _reviewer_worker_count(ReviewConfig(split_a=True), [_Agent("B")]) == 1


def test_editorial_dedup_flag_version_and_cache_key():
    assert ReviewConfig().editorial_dedup is False
    assert _config_from_args(build_parser().parse_args(["p.pdf"])).editorial_dedup is False
    on = _config_from_args(build_parser().parse_args(["p.pdf", "--editorial-dedup"]))
    assert on.editorial_dedup is True
    assert "-edd-v1" not in _effective_prompt_version(ReviewConfig())
    assert _effective_prompt_version(on).endswith("-edd-v1")
    assert _cache_key(ReviewConfig()) != _cache_key(on)


def _obs(claim, quote, pages):
    return Observation("major", claim, pages, quote, "impact", "action", "high")


def _prompt(dedup, compact=True):
    quote = "the same sentence quoted from the paper"
    rows = [_obs("claim one", quote, [3]), _obs("claim two differs", quote, [3]),
            _obs("claim three", quote, [4]), _obs("claim four", "another quote", [3])]
    review = ReviewArtifact("A", "A", "", observations=rows)
    numbered = EditorialAgent.number([review])
    agent = EditorialAgent(None, profile="full", compact_prompt=compact, dedup=dedup)
    return agent.prompt(numbered, [], [], {}, {"map": {}, "claims": []}, "", [])


def test_editorial_dedup_keeps_claims_and_page_refs():
    for compact in (True, False):
        plain, deduped = _prompt(False, compact), _prompt(True, compact)
        assert len(deduped) < len(plain)
        for claim in ("claim one", "claim two differs", "claim three", "claim four"):
            assert claim in deduped
        for oid in ("O1", "O2", "O3", "O4"):
            plain_line = next(l for l in plain.splitlines() if l.startswith(oid + " "))
            dedup_line = next(l for l in deduped.splitlines() if l.startswith(oid + " "))
            assert re.findall(r"\[p\.[^\]]+\]", plain_line) == re.findall(r"\[p\.[^\]]+\]", dedup_line)
        # first occurrence keeps the quote; same quote on a different page stays
        assert deduped.count("the same sentence quoted from the paper") == 2
        assert "(O1과 동일)" in deduped


def _claude(monkeypatch, payload):
    import subprocess
    from media_review.llm import ClaudeCliBackend
    backend = object.__new__(ClaudeCliBackend)
    backend.executable, backend.retries, backend.timeout = "claude", 0, 5
    backend.model_tier = "uniform"
    monkeypatch.setattr("media_review.llm.subprocess.run", lambda args, **kw:
                        subprocess.CompletedProcess(args, 0, stdout=json.dumps(payload), stderr=""))
    backend.chat("system", "request", max_tokens=100, json_mode=True)
    return current_response_metadata.get()


def test_backend_metadata_has_output_tokens_when_given_else_null(monkeypatch):
    got = _claude(monkeypatch, {"result": "{}", "stop_reason": "end_turn",
                                "usage": {"output_tokens": 42}})
    assert got["output_tokens"] == 42 and got["finish_reason"] == "end_turn"
    got = _claude(monkeypatch, {"result": "{}"})
    assert got["output_tokens"] is None and got["finish_reason"] is None


def test_auto_reviewer_workers_follow_backend():
    reviewers = [_Agent("A"), _Agent("B"), _Agent("C")]
    assert _reviewer_worker_count(ReviewConfig(backend="ollama"), reviewers) == 2
    assert _reviewer_worker_count(ReviewConfig(backend="claude"), reviewers) == 3
    assert _reviewer_worker_count(ReviewConfig(backend="cross"), reviewers + [_Agent("A")] * 3) == 4
    assert _reviewer_worker_count(ReviewConfig(backend="claude", specialist_workers=1), reviewers) == 1
