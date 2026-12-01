import pytest

from media_review.models import ReviewArtifact
from media_review.pipeline import _artifact_content


def test_artifact_content_accepts_current_and_legacy_outputs():
    artifact = ReviewArtifact("editor", "총괄 편집자", "current output")

    assert _artifact_content(artifact, "final review") == "current output"
    assert _artifact_content("legacy output", "final review") == "legacy output"


@pytest.mark.parametrize("value", ["", " \n\t", None, {"content": "text"}])
def test_artifact_content_rejects_empty_or_non_text_outputs(value):
    with pytest.raises(ValueError, match="final review"):
        _artifact_content(value, "final review")
