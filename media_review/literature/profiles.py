"""Import local bibliographic profiles into the literature library."""

import json
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .database import LiteratureStore


MAX_ABSTRACT_CHARS = 5000
MAX_LIST_ITEMS = 30
MAX_LIST_ITEM_CHARS = 500
TEXT_LIMITS = {
    "title": 500,
    "authors": 2000,
    "journal": 500,
    "doi": 500,
    "keywords": 2000,
    "abstract": MAX_ABSTRACT_CHARS,
    "sample": 2000,
    "source_url": 2048,
    "license_note": 2000,
}
LIST_LABELS = {
    "research_questions": "연구 질문",
    "hypotheses": "가설",
    "theories": "이론",
    "methods": "연구 방법",
    "findings": "주요 결과",
    "limitations": "한계",
}


def _text(field, value, limit):
    if not isinstance(value, str):
        raise ValueError(f"{field}에는 문자열을 입력해야 합니다.")
    if len(value) > limit:
        raise ValueError(f"{field}는 {limit}자를 초과할 수 없습니다.")
    if "\x00" in value or re.search(r"[\ud800-\udfff]", value):
        raise ValueError(f"{field}에 저장할 수 없는 문자가 있습니다.")
    return value.strip()


def _list(field, value):
    if not isinstance(value, list):
        raise ValueError(f"{field}에는 문자열 배열을 입력해야 합니다.")
    if len(value) > MAX_LIST_ITEMS:
        raise ValueError(f"{field}는 {MAX_LIST_ITEMS}개를 초과할 수 없습니다.")
    items = [_text(field, item, MAX_LIST_ITEM_CHARS) for item in value]
    return [item for item in items if item]


def _title_key(title, year):
    return " ".join(title.casefold().split()), year


def _doi_key(doi):
    doi = doi.strip().casefold()
    return re.sub(r"^(?:doi:\s*|https?://(?:dx\.)?doi\.org/)", "", doi)


def _validate(row):
    if not isinstance(row, dict):
        raise ValueError("각 행은 JSON 객체여야 합니다.")
    data = {}
    for field, limit in TEXT_LIMITS.items():
        value = row.get(field)
        if field in ("authors", "keywords") and isinstance(value, list):
            value = ", ".join(_list(field, value))
        data[field] = _text(field, "" if value is None else value, limit)
    title = data["title"]
    if not title:
        raise ValueError("title은 필수입니다.")
    if _title_key(title, None)[0].startswith("example"):
        raise ValueError("EXAMPLE로 시작하는 예시 제목은 가져올 수 없습니다.")
    if not re.fullmatch(r"https://[^/\s?#]+[^\s]*", data["source_url"]):
        raise ValueError("source_url은 https://로 시작하는 주소여야 합니다.")
    year = row.get("year")
    if year is not None and (type(year) is not int or not 1800 <= year <= 2200):
        raise ValueError("year는 1800~2200 사이 정수여야 합니다.")
    data["year"] = year
    for field in LIST_LABELS:
        value = row.get(field)
        data[field] = _list(field, [] if value is None else value)
    return data


@contextmanager
def _library_connection(root: Path, dry_run: bool):
    if dry_run:
        db_path = root.resolve() / "literature.sqlite3"
        if not db_path.exists():
            yield None
            return
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as connection:
            yield connection
        return
    with closing(LiteratureStore(root)._connect()) as connection, connection:
        # Reserve the write lock before checking duplicates against the library.
        connection.execute("BEGIN IMMEDIATE")
        yield connection


def _insert(connection, data):
    document_id = "profile-" + uuid4().hex
    now = datetime.now(timezone.utc).isoformat()
    connection.execute(
        """INSERT INTO papers
        (document_id, file_hash, source_name, title, authors, year, journal,
         doi, keywords, license_note, page_count, added_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
        (
            document_id, document_id, "profile-only: " + data["source_url"],
            data["title"], data["authors"], data["year"], data["journal"],
            data["doi"], data["keywords"], data["license_note"], now,
        ),
    )
    connection.execute(
        """INSERT INTO paper_profiles
        (document_id, abstract, research_questions, hypotheses, theories, methods,
         sample, findings, limitations, profile_status, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'imported', ?)""",
        (
            document_id, data["abstract"],
            *(json.dumps(data[field], ensure_ascii=False) for field in
              ("research_questions", "hypotheses", "theories", "methods")),
            data["sample"], json.dumps(data["findings"], ensure_ascii=False),
            json.dumps(data["limitations"], ensure_ascii=False), now,
        ),
    )

    sections = {"초록": data["abstract"]}
    sections.update({label: "\n".join(data[field]) for field, label in LIST_LABELS.items()})
    sections["표본"] = data["sample"]
    title = data["title"]
    heading_title = " ".join(title.split())
    text = "\n\n".join(
        f"{heading_title} > {label}\n{body}" for label, body in sections.items() if body
    ) or f"{heading_title} > 서지"
    chunk_id, pages = "C001", "-"
    cursor = connection.execute(
        "INSERT INTO chunks(document_id, chunk_id, pages, text) VALUES (?, ?, ?, ?)",
        (document_id, chunk_id, pages, text),
    )
    connection.execute(
        """INSERT INTO chunks_fts(rowid, title, keywords, text, document_id, chunk_id, pages)
        VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (cursor.lastrowid, title, data["keywords"], text, document_id, chunk_id, pages),
    )


def import_profiles(root: Path, path: Path, *, dry_run: bool = False):
    """Return the accepted row count and the rejected row numbers and reasons."""
    try:
        rows = json.loads(path.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError("파일을 UTF-8 JSON으로 읽을 수 없습니다.") from exc
    except OSError as exc:
        raise ValueError("입력 파일을 열 수 없습니다.") from exc
    if not isinstance(rows, list):
        raise ValueError("입력 파일의 최상위 값은 JSON 배열이어야 합니다.")

    accepted = 0
    rejected = []
    titles = set()
    dois = set()
    with _library_connection(root, dry_run) as connection:
        if connection is not None:
            for title, year, doi in connection.execute("SELECT title, year, doi FROM papers"):
                titles.add(_title_key(title, year))
                dois.add(_doi_key(doi))
        for number, row in enumerate(rows, 1):
            try:
                data = _validate(row)
                title_key = _title_key(data["title"], data["year"])
                doi_key = _doi_key(data["doi"])
                if doi_key and doi_key in dois:
                    raise ValueError("DOI가 중복됩니다.")
                if title_key in titles:
                    raise ValueError("제목과 연도가 중복됩니다.")
            except ValueError as exc:
                rejected.append((number, str(exc)))
                continue
            if not dry_run:
                _insert(connection, data)
            titles.add(title_key)
            dois.add(doi_key)
            accepted += 1
        if accepted and not dry_run:
            LiteratureStore._bump_version(connection)
    return accepted, rejected
