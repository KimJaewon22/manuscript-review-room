from pathlib import Path


def test_static_web_sources_have_no_double_question_marks():
    web_root = Path(__file__).resolve().parents[1] / "media_review" / "web"
    source_files = [
        path
        for path in web_root.rglob("*")
        if path.is_file() and path.suffix.lower() in {".html", ".js", ".css"}
    ]

    corrupted = [
        str(path.relative_to(web_root))
        for path in source_files
        if "??" in path.read_text(encoding="utf-8")
    ]

    assert not corrupted, f"Found '??' in static web sources: {corrupted}"
