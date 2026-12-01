import json
from pathlib import Path

from pypdf import PdfWriter

from media_review.library_cli import _bulk_add, _bulk_inspect
from media_review.literature import LiteratureStore
from media_review.models import Chunk, Paper


def _blank_pdf(path: Path, title: str) -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_metadata({"/Title": title})
    with path.open("wb") as stream:
        writer.write(stream)


def test_bulk_inspect_writes_one_metadata_json_per_pdf_with_source_pdf(tmp_path):
    folder = tmp_path / "papers"
    folder.mkdir()
    _blank_pdf(folder / "a.pdf", "논문 A")
    _blank_pdf(folder / "b.pdf", "논문 B")
    output_dir = tmp_path / "candidates"

    results = _bulk_inspect(folder, output_dir)

    assert {row["status"] for row in results} == {"inspected"}
    assert len(results) == 2
    written = sorted(output_dir.glob("*.json"))
    assert len(written) == 2
    payload = json.loads(written[0].read_text(encoding="utf-8"))
    assert payload["source_pdf"] in {str(folder / "a.pdf"), str(folder / "b.pdf")}
    assert payload["approved"] is False


def test_bulk_add_skips_unapproved_and_missing_source(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "media_review.literature.database.load_pdf",
        lambda *args, **kwargs: Paper(
            document_id="doc1", source_name="a.pdf", page_count=1,
            chunks=[Chunk("C001", [1], "미디어 이용 연구")],
        ),
    )
    pdf_path = tmp_path / "a.pdf"
    pdf_path.write_bytes(b"%PDF-local-test")
    meta_dir = tmp_path / "meta"
    meta_dir.mkdir()

    approved = {
        "title": "T", "authors": "A", "year": 2025, "journal": "", "doi": "",
        "keywords": "", "license_note": "", "abstract": "", "approved": True,
        "source_pdf": str(pdf_path),
    }
    (meta_dir / "approved.json").write_text(
        json.dumps(approved, ensure_ascii=False), encoding="utf-8"
    )
    unapproved = dict(approved, approved=False)
    (meta_dir / "unapproved.json").write_text(
        json.dumps(unapproved, ensure_ascii=False), encoding="utf-8"
    )
    missing_source = dict(approved)
    del missing_source["source_pdf"]
    (meta_dir / "missing_source.json").write_text(
        json.dumps(missing_source, ensure_ascii=False), encoding="utf-8"
    )

    store = LiteratureStore(tmp_path / "library")
    results = _bulk_add(store, meta_dir)

    statuses = {row["metadata_json"]: row["status"] for row in results}
    assert statuses[str(meta_dir / "approved.json")] == "added"
    assert statuses[str(meta_dir / "unapproved.json")] == "skipped_unapproved"
    assert statuses[str(meta_dir / "missing_source.json")] == "missing_source_pdf"
    assert store.count() == 1


def test_bulk_add_reports_duplicate_as_error_without_raising(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "media_review.literature.database.load_pdf",
        lambda *args, **kwargs: Paper(
            document_id="doc1", source_name="a.pdf", page_count=1,
            chunks=[Chunk("C001", [1], "미디어 이용 연구")],
        ),
    )
    pdf_path = tmp_path / "a.pdf"
    pdf_path.write_bytes(b"%PDF-local-test")
    meta_dir = tmp_path / "meta"
    meta_dir.mkdir()
    base = {
        "title": "T", "authors": "A", "year": 2025, "journal": "", "doi": "",
        "keywords": "", "license_note": "", "abstract": "", "approved": True,
        "source_pdf": str(pdf_path),
    }
    (meta_dir / "first.json").write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
    (meta_dir / "second.json").write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")

    store = LiteratureStore(tmp_path / "library")
    results = _bulk_add(store, meta_dir)

    statuses = [row["status"] for row in results]
    assert statuses.count("added") == 1
    assert statuses.count("error") == 1
    assert store.count() == 1
