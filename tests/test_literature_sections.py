import json
import sqlite3

import pytest

from media_review import documents
from media_review.literature import LiteratureStore
from media_review.literature.database import SCHEMA
from media_review.literature.profiles import import_profiles
from media_review.literature.sections import detect_heading, section_chunks
from media_review.models import Chunk


@pytest.mark.parametrize("heading", [
    "1. 서론", "Ⅱ. 연구방법", "1.1 Methods", "Introduction", "Literature Review",
    "Results", "Discussion", "초록", "Abstract", "2. 연구 대상과 자료",
])
def test_detects_heading(heading):
    assert detect_heading(heading) == (heading, False)


@pytest.mark.parametrize("line", [
    "Introduction to the findings begins here.",
    "1. 이 연구는 다음과 같이 분석한다",
    "2. We analyzed public data",
    "1. It is possible to identify trends.",
    "3. Figure 2 Participant flow",
    "4. 1234",
    "5. " + "가" * 60,
])
def test_rejects_prose_and_captions(line):
    assert detect_heading(line) == ("", False)


def test_long_section_splits_with_overlap_and_exact_page_numbers():
    first = "Methods\n" + "a" * 392
    second = "b" * 480
    chunks = section_chunks([first, "", second], 400, 40)
    text = "\n\n".join((first, second))
    assert [chunk.text for chunk in chunks] == [text[:400], text[360:760], text[720:]]
    assert [chunk.pages for chunk in chunks] == [[1], [1, 3], [3]]
    assert [chunk.section for chunk in chunks] == ["Methods"] * 3


def test_short_sections_merge_next_or_previous_without_crossing_other_boundaries():
    abstract = "초록\n짧은 초록\n"
    intro = "1. 서론\n" + "가" * 320 + "\n"
    methods = "Ⅱ. 연구방법\n" + "나" * 330 + "\n"
    results = "Results\nShort findings"
    chunks = section_chunks([abstract + intro + methods + results], 1000, 80)
    assert [(chunk.section, chunk.text, chunk.pages) for chunk in chunks] == [
        ("초록 / 1. 서론", abstract + intro, [1]),
        ("Ⅱ. 연구방법 / Results", methods + results, [1]),
    ]


@pytest.mark.parametrize("heading", ["참고문헌", "1. References", "Bibliography"])
def test_bibliography_and_later_pages_are_excluded(heading):
    before = "Introduction\n" + "body " * 90 + "\n"
    chunks = section_chunks([before + heading + "\nExcluded citation", "Appendix\nExcluded"], 1000, 80)
    assert [(chunk.text, chunk.pages) for chunk in chunks] == [(before, [1])]


@pytest.fixture
def inject_pages(tmp_path, monkeypatch):
    path = tmp_path / "paper.pdf"
    path.write_bytes(b"%PDF-test-fixture")
    monkeypatch.setattr(documents, "PdfReader", lambda path: None)
    monkeypatch.setattr(documents, "_image_pages", lambda reader: [2])

    def inject(pages):
        monkeypatch.setattr(documents, "_extract_pages", lambda *args: (pages, "pypdf"))
        return path

    return inject


def test_pdf_index_prefix_does_not_change_display_or_citations(tmp_path, inject_pages):
    start = "Ⅱ. 연구방법\n" + "first  evidence " * 30
    continuation = "next  evidence " * 40 + "\n"
    end = "Results\n" + "a different result " * 30
    path = inject_pages([start, continuation + end, "References\nExcludedReference"])
    store = LiteratureStore(tmp_path / "library")
    document_id = store.add(str(path), "Research Title", keywords="index-only keyword")
    body = start + "\n" + continuation
    with store._connect() as connection:
        chunks = connection.execute(
            "SELECT c.text, c.pages, c.index_text, f.text FROM chunks AS c "
            "JOIN chunks_fts AS f ON f.rowid = c.rowid ORDER BY c.chunk_id"
        ).fetchall()
    indexed = "Research Title > Ⅱ. 연구방법\n" + body
    assert tuple(chunks[0]) == (body, "[pp.1-2]", indexed, indexed)
    assert tuple(chunks[1]) == (end, "[p.2]", "Research Title > Results\n" + end,
                                "Research Title > Results\n" + end)
    assert not store.search("ExcludedReference")
    hit, = store.search("연구방법")
    assert (hit.document_id, hit.pages, hit.text) == (document_id, "[pp.1-2]", body)

    class FakeEmbedder:
        model = "section-test"

        def embed(self, texts):
            assert texts == [indexed, "Research Title > Results\n" + end]
            return [[1.0], [1.0]]

    embedder = FakeEmbedder()
    assert store.index_embeddings(embedder) == 2
    assert store.index_embeddings(embedder) == 0
    evidence = store.embedding_rows(embedder.model)
    assert [(row["text"], row["pages"]) for row in evidence] == [(body, "[pp.1-2]"), (end, "[p.2]")]


def test_legacy_database_migrates_without_rewriting_fts_or_vectors(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    with sqlite3.connect(root / "literature.sqlite3") as connection:
        connection.executescript(SCHEMA.replace("    index_text TEXT,\n", ""))
        connection.executescript("""
            INSERT INTO library_meta VALUES ('version', '7');
            INSERT INTO papers(document_id, file_hash, source_name, title, page_count, added_at)
            VALUES ('old', 'old', 'old.pdf', 'Old title', 1, ''),
                   ('profile', 'profile', 'profile-only', 'Old profile', 0, '');
            INSERT INTO chunks VALUES (4, 'old', 'C001', '[p.1]', 'Legacy evidence'),
                                      (8, 'profile', 'C001', '-', 'Profile evidence');
            INSERT INTO chunks_fts(rowid, title, keywords, text, document_id, chunk_id, pages)
            VALUES (4, 'Old title', '', 'Legacy evidence', 'old', 'C001', '[p.1]'),
                   (8, 'Old profile', '', 'Profile evidence', 'profile', 'C001', '-');
            INSERT INTO chunk_embeddings VALUES (4, 'test', 1, X'0000803F', '');
        """)
    store = LiteratureStore(root)
    assert store.version() == 7
    assert store.search("Legacy")[0].text == "Legacy evidence"
    assert store.search("Profile")[0].pages == "-"
    assert store.embedding_rows("test")[0]["vector"] == bytes.fromhex("0000803F")
    assert store.section_reindex_needed() == ["old"]
    assert LiteratureStore(root).section_reindex_needed() == ["old"]
    with store._connect() as connection:
        assert connection.execute(
            "SELECT value FROM library_meta WHERE key = 'schema_version'"
        ).fetchone()[0] == "2"
    assert store.remove("old")
    assert not store.section_reindex_needed()


def test_unknown_schema_version_is_rejected_in_korean(tmp_path):
    store = LiteratureStore(tmp_path)
    with store._connect() as connection:
        connection.execute("UPDATE library_meta SET value = '99' WHERE key = 'schema_version'")
    with pytest.raises(ValueError, match="스키마 버전.*99"):
        LiteratureStore(tmp_path)


def test_profile_only_import_keeps_its_text_citations_and_embedding_input(tmp_path):
    source = tmp_path / "profile.json"
    source.write_text(json.dumps([{
        "title": "Profile title", "abstract": "Evidence without PDF", "keywords": "metadata",
        "source_url": "https://example.org/publication",
    }]), encoding="utf-8")
    root = tmp_path / "library"
    assert import_profiles(root, source) == (1, [])
    store = LiteratureStore(root)
    title, = store.list_papers()
    assert title["page_count"] == 0
    assert store.get_profile(title["document_id"])["profile_status"] == "imported"
    assert not store.section_reindex_needed()
    hit, = store.search("Evidence")
    assert (hit.text, hit.pages) == ("Profile title > 초록\nEvidence without PDF", "-")

    class FakeEmbedder:
        model = "profile-test"

        def embed(self, texts):
            assert texts == ["Profile title\nmetadata\n" + hit.text]
            return [[1.0]]

    assert store.index_embeddings(FakeEmbedder()) == 1


def test_default_review_load_pdf_preserves_legacy_chunks(inject_pages):
    first = "서론\n연구 " + "가" * 300
    second = "Methods\n" + "b" * 520
    path = inject_pages([first, second])
    paper = documents.load_pdf(path, 700, 32)
    normalized_first = "서론 연구 " + "가" * 300
    page_one = "--- PAGE 1 ---\n" + normalized_first
    page_two = "--- PAGE 2 ---\n" + second
    assert paper.chunks == [
        Chunk("C001", [1], page_one, {1: normalized_first}),
        Chunk("C002", [1, 2], "[OVERLAP]\n" + "가" * 32 + "\n\n" + page_two,
              {1: normalized_first, 2: second}),
    ]
    assert paper.page_texts == {1: normalized_first, 2: second}
    assert paper.image_pages == [2]
