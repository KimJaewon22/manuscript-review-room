import pytest

from media_review.cli import build_parser
from media_review.config import ReviewConfig
from media_review.pipeline import _effective_prompt_version
from media_review.prompts import PROMPT_VERSION


@pytest.mark.parametrize("flag", ["--prec-rules", "--disclosure-checks"])
def test_removed_flags_are_not_accepted(flag):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["paper.pdf", flag])


def test_default_prompt_version_is_unchanged_after_removing_flags():
    assert PROMPT_VERSION == "2026-10-v2-recall1-fix34-v1-speed-v1-absence-v3-bfill-v1-recall2-v1"
    assert _effective_prompt_version(ReviewConfig(full_input=False, referee_mode=False)) == (
        PROMPT_VERSION
        + "-limitations-v1-dedup2-article-type-v2-minor-v2-journal-fit-v1-local-revisions-v1"
    )
