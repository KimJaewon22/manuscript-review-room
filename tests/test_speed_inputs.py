from media_review.cli import _config_from_args, build_parser
from media_review.config import ReviewConfig
from media_review.pipeline import _cache_key


def test_prompt_controls_have_requested_defaults_and_cli_overrides():
    args = build_parser().parse_args([])
    config = _config_from_args(args)
    assert config.reviewer_b_max_chars == 16000
    assert config.compact_editorial_prompt is True
    assert config.editorial_reasoning_effort is None

    args = build_parser().parse_args([
        "--reviewer-b-max-chars", "18000", "--editorial-full-context",
        "--editorial-reasoning-effort", "medium",
    ])
    config = _config_from_args(args)
    assert config.reviewer_b_max_chars == 18000
    assert config.compact_editorial_prompt is False
    assert config.editorial_reasoning_effort == "medium"


def test_prompt_settings_invalidate_cached_runs():
    base = ReviewConfig()
    assert _cache_key(base) != _cache_key(ReviewConfig(reviewer_b_max_chars=18000))
    assert _cache_key(base) != _cache_key(ReviewConfig(compact_editorial_prompt=False))
    assert _cache_key(base) != _cache_key(ReviewConfig(editorial_reasoning_effort="low"))
