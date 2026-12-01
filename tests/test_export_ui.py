"""Small bridge contracts; binary export behavior is covered by HTTP tests."""

from pathlib import Path


WEB = Path(__file__).resolve().parents[1] / "media_review" / "web"


def test_target_selector_uses_sourced_server_choices_and_upload_field():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert 'for="target-journal"' in html and 'id="target-journal"' in html
    assert '"/api/submission-journals"' in js
    assert 'fd.append("target_journal", $("target-journal").value)' in js
