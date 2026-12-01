import json
import sys

import pytest

from media_review import library_cli
from media_review.literature import LiteratureStore
from media_review.literature.profiles import (
    MAX_ABSTRACT_CHARS,
    MAX_LIST_ITEMS,
    MAX_LIST_ITEM_CHARS,
    import_profiles,
)
from media_review.models import Chunk, Paper


@pytest.fixture
def profile():
    return {
        "title": "Media Audiences",
        "authors": ["김연구", "이연구"],
        "year": 2025,
        "journal": "Media Journal",
        "doi": "10.1234/example",
        "keywords": ["지역언론", "디지털"],
        "abstract": "지역 뉴스 이용을 분석했다.",
        "research_questions": ["뉴스 이용은 시민 참여와 관련되는가?"],
        "hypotheses": ["뉴스 이용이 많을수록 시민 참여가 활발할 것이다."],
        "theories": ["이용과 충족 이론"],
        "methods": ["설문조사"],
        "sample": "응답자 200명",
        "findings": ["뉴스 이용과 시민 참여는 양의 관계를 보였다."],
        "limitations": ["한 지역에서만 조사했다."],
        "source_url": "https://example.org/paper",
        "license_note": "저자 공개 요약",
    }


def _input(tmp_path, rows):
    path = tmp_path / "profiles.json"
    path.write_text(json.dumps(rows, ensure_ascii=True), encoding="utf-8")
    return path


def test_import_stores_bibliography_profile_and_search_chunk(tmp_path, profile, monkeypatch):
    def unexpected_pdf(*args, **kwargs):
        pytest.fail("Profile import tried to load a PDF")

    monkeypatch.setattr("media_review.literature.database.load_pdf", unexpected_pdf)
    root = tmp_path / "library"
    assert import_profiles(root, _input(tmp_path, [profile])) == (1, [])
    store = LiteratureStore(root)
    paper, = store.list_papers()
    document_id = paper["document_id"]
    assert paper["page_count"] == 0
    assert paper["authors"] == "김연구, 이연구"
    assert paper["year"] == profile["year"]
    assert paper["journal"] == profile["journal"]
    assert paper["doi"] == profile["doi"]
    assert store.version() == 1
    assert list(store.pdf_dir.iterdir()) == []
    saved = store.get_profile(document_id)
    assert saved["profile_status"] == "imported"
    for field in (
        "abstract", "research_questions", "hypotheses", "theories", "methods",
        "sample", "findings", "limitations",
    ):
        assert saved[field] == profile[field]
    with store._connect() as connection:
        metadata = connection.execute(
            "SELECT source_name, license_note FROM papers"
        ).fetchone()
        assert tuple(metadata) == ("profile-only: " + profile["source_url"], profile["license_note"])
        chunk, = connection.execute("SELECT text FROM chunks").fetchone()
        assert chunk.startswith("Media Audiences > 초록\n")
        assert "Media Audiences > 주요 결과\n" in chunk
        assert connection.execute("SELECT COUNT(*) FROM chunk_embeddings").fetchone()[0] == 0
    for query in ("지역언론", "설문조사", "시민 참여"):
        hit, = store.search(query)
        assert hit.document_id == document_id
        assert hit.pages == "-"
    assert store.remove(document_id)
    assert store.search("설문조사") == []


@pytest.mark.parametrize(("change", "reason"), [
    ({"source_url": "http://example.org/paper"}, "https://"),
    ({"source_url": None}, "source_url"),
    ({"title": None}, "title"),
    ({"title": "  EXAMPLE - DELETE: placeholder"}, "EXAMPLE"),
    ({"abstract": "x" * (MAX_ABSTRACT_CHARS + 1)}, "5000자"),
    ({"findings": ["결과"] * (MAX_LIST_ITEMS + 1)}, "30개"),
    ({"methods": ["x" * (MAX_LIST_ITEM_CHARS + 1)]}, "500자"),
    ({"methods": "설문조사"}, "문자열 배열"),
    ({"year": True}, "정수"),
    ({"abstract": "\ud800"}, "저장할 수 없는 문자"),
])
def test_invalid_row_does_not_block_valid_row(tmp_path, profile, change, reason):
    invalid = dict(profile, **change)
    if change == {"title": None}:
        del invalid["title"]
    root = tmp_path / "library"
    accepted, rejected = import_profiles(root, _input(tmp_path, [invalid, profile]))
    assert accepted == 1
    assert len(rejected) == 1
    assert rejected[0][0] == 1
    assert reason in rejected[0][1]
    assert LiteratureStore(root).count() == 1


def test_duplicates_within_input_and_against_existing_rows(tmp_path, profile):
    root = tmp_path / "library"
    rows = [
        profile,
        dict(profile, title="Another paper", doi=" HTTPS://doi.org/10.1234/EXAMPLE "),
        dict(profile, title=" MEDIA\t audiences  ", doi="10.1234/another"),
        dict(profile, year=2024, doi=""),
    ]
    path = _input(tmp_path, rows)
    assert import_profiles(root, path) == (
        2, [(2, "DOI가 중복됩니다."), (3, "제목과 연도가 중복됩니다.")]
    )
    store = LiteratureStore(root)
    assert import_profiles(root, path) == (
        0, [(1, "DOI가 중복됩니다."), (2, "DOI가 중복됩니다."),
            (3, "제목과 연도가 중복됩니다."), (4, "제목과 연도가 중복됩니다.")]
    )
    assert store.count() == 2
    assert store.version() == 1


def test_dry_run_cli_checks_duplicates_without_touching_db(tmp_path, profile, monkeypatch, capsys):
    monkeypatch.setattr(library_cli, "__file__", str(tmp_path / "media_review" / "library_cli.py"))
    root = tmp_path / "literature_library"
    path = _input(tmp_path, [profile, profile])
    monkeypatch.setattr(sys, "argv", ["library_cli", "import-profiles", str(path), "--dry-run"])
    assert library_cli.main() == 0
    assert not root.exists()
    output = capsys.readouterr().out
    assert "통과 1건, 거부 1건" in output
    assert "2행 거부" in output and "DOI가 중복됩니다." in output

    store = LiteratureStore(root)
    assert import_profiles(root, _input(tmp_path, [profile])) == (1, [])
    before = store.db_path.read_bytes()
    before_stat = store.db_path.stat()
    _input(tmp_path, [profile, dict(profile, title="New profile", doi="")])
    assert library_cli.main() == 0
    assert "통과 1건, 거부 1건" in capsys.readouterr().out
    assert store.db_path.read_bytes() == before
    assert store.db_path.stat().st_mtime_ns == before_stat.st_mtime_ns
    assert store.count() == store.version() == 1


def test_import_list_profile_and_hybrid_cli(tmp_path, profile, monkeypatch, capsys):
    class StubEmbedder:
        def __init__(self, model="bge-m3"):
            self.model = model

        def embed(self, texts):
            return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(library_cli, "__file__", str(tmp_path / "media_review" / "library_cli.py"))

    def cli(*args):
        monkeypatch.setattr(sys, "argv", ["library_cli", *args])
        assert library_cli.main() == 0
        return capsys.readouterr().out

    assert "통과 1건, 거부 0건" in cli("import-profiles", str(_input(tmp_path, [profile])))
    paper, = json.loads(cli("list"))
    document_id = paper["document_id"]
    assert document_id in cli("search", "지역언론")
    assert json.loads(cli("profile", document_id))["profile_status"] == "imported"
    monkeypatch.setattr(library_cli, "LocalEmbedder", StubEmbedder)
    assert "Indexed 1 chunks" in cli("index")
    assert document_id in cli("search", "설문조사", "--hybrid", "--year-from", "2025")


def test_existing_pdf_add_path_remains_usable(tmp_path, profile, monkeypatch):
    root = tmp_path / "library"
    assert import_profiles(root, _input(tmp_path, [profile])) == (1, [])
    store = LiteratureStore(root)
    pdf = tmp_path / "input.pdf"
    pdf.write_bytes(b"%PDF-local-test")
    monkeypatch.setattr(
        "media_review.literature.database.load_pdf",
        lambda *args, section_chunks: Paper(
            document_id="pdf-id", source_name=pdf.name, page_count=2,
            chunks=[Chunk("C001", [1, 2], "인쇄신문의 독자 조사")],
        ),
    )
    assert store.add(str(pdf), title="Printed newspapers", year=2024, doi="10.1234/pdf") == "pdf-id"
    assert (store.pdf_dir / "pdf-id.pdf").read_bytes() == pdf.read_bytes()
    assert store.get_profile("pdf-id")["profile_status"] == "pending"
    hit, = store.search("인쇄신문의")
    assert (hit.document_id, hit.pages) == ("pdf-id", "[pp.1-2]")
    assert store.version() == 2

    path = _input(tmp_path, [
        dict(profile, title="Different title", doi="10.1234/PDF"),
        dict(profile, title=" PRINTED   NEWSPAPERS ", year=2024, doi=""),
    ])
    assert import_profiles(root, path) == (
        0, [(1, "DOI가 중복됩니다."), (2, "제목과 연도가 중복됩니다.")]
    )
