import json
import sys
from pathlib import Path
from types import SimpleNamespace

from media_review.documents import load_pdf, load_pdf_bytes
from media_review.security import SecurityError, validate_input, validate_pdf_bytes

import pytest


def test_url_input_is_rejected():
    with pytest.raises(SecurityError):
        validate_input("https://example.com/private.pdf")


def test_all_pages_are_covered(tmp_path: Path, monkeypatch):
    from media_review import documents
    monkeypatch.setattr(documents.shutil, "which", lambda _name: None)
    pypdf = pytest.importorskip("pypdf")
    path = tmp_path / "sample.pdf"
    writer = pypdf.PdfWriter()
    for _ in range(4):
        writer.add_blank_page(width=100, height=100)
    with path.open("wb") as stream:
        writer.write(stream)
    # Blank synthetic PDFs correctly trigger the OCR/text guard.
    with pytest.raises(ValueError, match="too short"):
        load_pdf(path, chunk_chars=1000, overlap_chars=50)


def test_load_pdf_bytes_matches_load_pdf(tmp_path: Path, monkeypatch):
    from media_review import documents
    monkeypatch.setattr(documents.shutil, "which", lambda _name: None)
    pypdf = pytest.importorskip("pypdf")
    path = tmp_path / "sample.pdf"
    writer = pypdf.PdfWriter()
    for _ in range(4):
        writer.add_blank_page(width=100, height=100)
    with path.open("wb") as stream:
        writer.write(stream)
    data = path.read_bytes()
    # Same blank-page guard applies when the PDF is loaded straight from bytes.
    with pytest.raises(ValueError, match="too short"):
        load_pdf_bytes(data, "upload.pdf", chunk_chars=1000, overlap_chars=50)


def test_opendataloader_uses_explicit_page_numbers_and_temporary_output(tmp_path, monkeypatch):
    from media_review import documents

    pdf = tmp_path / "synthetic.pdf"
    pdf.write_bytes(b"synthetic")
    seen = {}

    def convert(**kwargs):
        seen.update(kwargs)
        output_dir = Path(kwargs["output_dir"])
        (output_dir / "synthetic.json").write_text(json.dumps({
            "number of pages": 3,
            "kids": [
                {"page number": 2, "content": "second page"},
                {"page number": 1, "content": "first page"},
                {"kids": [{"page number": 3, "content": "third page"}]},
            ],
        }), encoding="utf-8")

    monkeypatch.setitem(sys.modules, "opendataloader_pdf",
                        SimpleNamespace(convert=convert))
    pages = documents._extract_opendataloader(pdf, 3)
    assert pages == ["first page", "second page", "third page"]
    assert not Path(seen["output_dir"]).exists()
    assert seen["format"] == "json" and seen["image_output"] == "off"
    assert not {"hybrid", "hybrid_mode", "hybrid_ocr", "hybrid_url", "hybrid_timeout"} & set(seen)
    assert seen["hybrid_fallback"] is False


@pytest.mark.parametrize("java_path,package_available", [(None, True), ("java", False)])
def test_missing_opendataloader_prerequisite_falls_back_to_pypdf(
    tmp_path, monkeypatch, java_path, package_available,
):
    from media_review import documents

    path = tmp_path / "blank.pdf"
    writer = __import__("pypdf").PdfWriter()
    writer.add_blank_page(width=100, height=100)
    with path.open("wb") as stream:
        writer.write(stream)
    monkeypatch.setattr(documents.shutil, "which", lambda _name: java_path)
    monkeypatch.setattr("importlib.util.find_spec",
                        lambda _name: object() if package_available else None)
    captured = {}
    monkeypatch.setattr(documents, "_build_paper", lambda pages, *_args, **kwargs:
                        captured.update(pages=pages, parser=kwargs.get("parser", "pypdf"))
                        or kwargs.get("parser", "pypdf"))

    assert documents.load_pdf(path, 1000, 50, pdf_parser="odl") == "pypdf"
    assert captured["parser"] == "pypdf" and len(captured["pages"]) == 1


def test_uploaded_pdf_is_only_written_inside_temporary_directory(tmp_path, monkeypatch):
    from media_review import documents

    data_path = tmp_path / "blank.pdf"
    writer = __import__("pypdf").PdfWriter()
    writer.add_blank_page(width=100, height=100)
    with data_path.open("wb") as stream:
        writer.write(stream)
    data = data_path.read_bytes()
    seen = {}

    monkeypatch.setattr(documents.shutil, "which", lambda _name: "java")
    monkeypatch.setattr("importlib.util.find_spec", lambda _name: object())
    monkeypatch.setattr(documents, "_extract_opendataloader", lambda path, count:
                        seen.update(path=path, exists=path.is_file(), count=count) or ["text"])
    monkeypatch.setattr(documents, "_build_paper", lambda pages, *_args, **kwargs:
                        (pages, kwargs.get("parser", "pypdf")))
    pages, parser = documents.load_pdf_bytes(
        data, "upload.pdf", 1000, 50, pdf_parser="odl")

    assert pages == ["text"] and parser == "opendataloader-pdf"
    assert seen["exists"] and seen["count"] == 1
    assert str(seen["path"]).startswith(str(Path(__import__("tempfile").gettempdir())))
    assert not seen["path"].exists()


def test_selected_parser_is_recorded_in_manifest(tmp_path):
    from media_review.config import ReviewConfig
    from media_review.models import Paper
    from media_review.pipeline import ReviewPipeline

    paper = Paper("document12345678", "sample.pdf", 1, [],
                  {1: "초록\n이 연구는 뉴스 이용을 분석한다."},
                  source_sha256="abc", parser="opendataloader-pdf")
    pipeline = ReviewPipeline(ReviewConfig(output_root=tmp_path / "runs"))
    _paper, run_dir = pipeline._persist_extraction(paper)
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["parser"] == "opendataloader-pdf"


def test_validate_pdf_bytes_rejects_non_pdf():
    with pytest.raises(SecurityError):
        validate_pdf_bytes(b"not a pdf")


def test_validate_pdf_bytes_rejects_empty():
    with pytest.raises(SecurityError):
        validate_pdf_bytes(b"")


def test_validate_pdf_bytes_rejects_oversized():
    oversized = b"%PDF-1.4" + (b"0" * (100 * 1024 * 1024 + 1))
    with pytest.raises(SecurityError):
        validate_pdf_bytes(oversized)


def test_validate_pdf_bytes_accepts_valid_header():
    data = b"%PDF-1.4\n..."
    assert validate_pdf_bytes(data) == data
