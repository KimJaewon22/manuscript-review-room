import json
from pathlib import Path

import pytest
from pypdf import PdfWriter

from media_review.literature.metadata import (
    diagnose_pdf,
    inspect_metadata,
    load_approved_metadata,
)


def _blank_pdf(path: Path, pages: int = 3) -> None:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=100, height=100)
    writer.add_metadata({"/Title": "미디어 연구 테스트", "/Author": "테스트 저자"})
    with path.open("wb") as stream:
        writer.write(stream)


def test_diagnose_flags_image_or_blank_pdf(tmp_path):
    path = tmp_path / "blank.pdf"
    _blank_pdf(path)
    quality = diagnose_pdf(str(path))
    assert quality.needs_ocr
    assert quality.empty_pages == [1, 2, 3]
    candidate = inspect_metadata(str(path))
    assert candidate.title == "미디어 연구 테스트"
    assert candidate.authors == "테스트 저자"
    assert candidate.approved is False


def test_metadata_requires_human_approval(tmp_path):
    path = tmp_path / "candidate.json"
    data = {
        "title": "T", "authors": "A", "year": 2025, "journal": "J",
        "doi": "", "keywords": "", "license_note": "", "approved": False,
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="approved"):
        load_approved_metadata(str(path))
    data["approved"] = True
    path.write_text(json.dumps(data), encoding="utf-8")
    assert load_approved_metadata(str(path))["title"] == "T"


def test_overlong_pdf_title_metadata_is_not_trusted(tmp_path):
    path = tmp_path / "long-title.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_metadata({"/Title": "X" * 500})
    with path.open("wb") as stream:
        writer.write(stream)
    candidate = inspect_metadata(str(path))
    assert len(candidate.title) <= 300
