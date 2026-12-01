"""The precise PDF reader needs a package and Java that the portable build does not ship.
Showing its checkbox there made a promise the app could not keep."""
from pathlib import Path

from media_review import cli_status
from tools import build_portable

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "media_review" / "web"


def test_required_requirements_are_only_pypdf_and_the_optional_package_is_separate():
    required = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    optional = (ROOT / "requirements-optional.txt").read_text(encoding="utf-8")
    assert "pypdf" in required and "opendataloader" not in required
    assert "opendataloader-pdf" in optional
    assert "requirements-optional.txt" not in build_portable.APP_FILES   # not shipped


def test_status_reports_whether_the_precise_reader_can_run(monkeypatch):
    for package, java, expected in ((True, True, True), (True, False, False),
                                    (False, True, False), (False, False, False)):
        monkeypatch.setattr("importlib.util.find_spec", lambda name, p=package: object() if p else None)
        monkeypatch.setattr(cli_status.shutil, "which", lambda name, j=java: "java" if j else None)
        assert cli_status.odl_available() is expected


def test_screen_hides_the_precise_reader_unless_the_server_says_it_works():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    script = (WEB / "app.js").read_text(encoding="utf-8")
    assert '<div id="odl-row" hidden>' in html                       # hidden until proven usable
    assert '$("odl-row").hidden = !status.odl' in script
    assert 'if (!status.odl) $("pdf-parser-odl").checked = false' in script   # no silent fallback
