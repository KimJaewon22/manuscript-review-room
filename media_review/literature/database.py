import json
import re
import shutil
import sqlite3
import struct
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from ..documents import load_pdf
from ..security import validate_input
from .sections import DEFAULT_CHUNK_CHARS, DEFAULT_OVERLAP_CHARS


_SCHEMA_VERSION = "2"


@dataclass
class SearchHit:
    document_id: str
    title: str
    authors: str
    year: Optional[int]
    doi: str
    chunk_id: str
    pages: str
    text: str
    score: float
    lexical_score: float = 0.0
    semantic_score: float = 0.0
    hybrid_score: float = 0.0

    def as_context(self) -> str:
        year = str(self.year) if self.year else "연도 미상"
        return (
            "문헌ID: {id}\n서지: {authors} ({year}). {title}. DOI: {doi}\n"
            "근거: {pages}, chunk={chunk}\n{text}"
        ).format(
            id=self.document_id, authors=self.authors or "저자 미상",
            year=year, title=self.title, doi=self.doi or "없음",
            pages=self.pages, chunk=self.chunk_id, text=self.text,
        )


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS papers (
    document_id TEXT PRIMARY KEY,
    file_hash TEXT NOT NULL UNIQUE,
    source_name TEXT NOT NULL,
    title TEXT NOT NULL,
    authors TEXT NOT NULL DEFAULT '',
    year INTEGER,
    journal TEXT NOT NULL DEFAULT '',
    doi TEXT NOT NULL DEFAULT '',
    keywords TEXT NOT NULL DEFAULT '',
    license_note TEXT NOT NULL DEFAULT '',
    page_count INTEGER NOT NULL,
    added_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    rowid INTEGER PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES papers(document_id) ON DELETE CASCADE,
    chunk_id TEXT NOT NULL,
    pages TEXT NOT NULL,
    text TEXT NOT NULL,
    index_text TEXT,
    UNIQUE(document_id, chunk_id)
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    title, keywords, text, document_id UNINDEXED, chunk_id UNINDEXED,
    pages UNINDEXED, tokenize='unicode61'
);
CREATE TABLE IF NOT EXISTS library_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_profiles (
    document_id TEXT PRIMARY KEY REFERENCES papers(document_id) ON DELETE CASCADE,
    abstract TEXT NOT NULL DEFAULT '',
    research_questions TEXT NOT NULL DEFAULT '[]',
    hypotheses TEXT NOT NULL DEFAULT '[]',
    theories TEXT NOT NULL DEFAULT '[]',
    media_types TEXT NOT NULL DEFAULT '[]',
    platforms TEXT NOT NULL DEFAULT '[]',
    countries TEXT NOT NULL DEFAULT '[]',
    methods TEXT NOT NULL DEFAULT '[]',
    sample TEXT NOT NULL DEFAULT '',
    variables TEXT NOT NULL DEFAULT '{}',
    findings TEXT NOT NULL DEFAULT '[]',
    limitations TEXT NOT NULL DEFAULT '[]',
    profile_status TEXT NOT NULL DEFAULT 'pending',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunk_embeddings (
    chunk_rowid INTEGER NOT NULL REFERENCES chunks(rowid) ON DELETE CASCADE,
    model TEXT NOT NULL,
    dimension INTEGER NOT NULL,
    vector BLOB NOT NULL,
    indexed_at TEXT NOT NULL,
    PRIMARY KEY(chunk_rowid, model)
);
"""


class LiteratureStore:
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.pdf_dir = self.root / "pdfs"
        self.db_path = self.root / "literature.sqlite3"
        self.root.mkdir(parents=True, exist_ok=True)
        self.pdf_dir.mkdir(exist_ok=True)
        with self._connect() as connection:
            connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
            version = connection.execute(
                "SELECT value FROM library_meta WHERE key = 'schema_version'"
            ).fetchone()
            if version and version["value"] != _SCHEMA_VERSION:
                raise ValueError(
                    "지원하지 않는 문헌 라이브러리 스키마 버전입니다 "
                    f"(DB {version['value']}, 지원 버전 {_SCHEMA_VERSION})."
                )
            if version is None:
                columns = connection.execute("PRAGMA table_info(chunks)").fetchall()
                if not any(column["name"] == "index_text" for column in columns):
                    connection.execute("ALTER TABLE chunks ADD COLUMN index_text TEXT")
                connection.execute(
                    "INSERT INTO library_meta(key, value) VALUES ('schema_version', ?)",
                    (_SCHEMA_VERSION,),
                )

    def section_reindex_needed(self) -> List[str]:
        """List legacy PDF IDs whose preserved indexes predate section chunking."""
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT DISTINCT p.document_id FROM papers AS p
                JOIN chunks AS c ON c.document_id = p.document_id
                WHERE p.page_count > 0 AND c.index_text IS NULL
                ORDER BY p.document_id"""
            ).fetchall()
        return [row["document_id"] for row in rows]

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(str(self.db_path))
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def add(
        self,
        pdf_value: str,
        title: str,
        authors: str = "",
        year: Optional[int] = None,
        journal: str = "",
        doi: str = "",
        keywords: str = "",
        license_note: str = "",
        abstract: str = "",
        chunk_chars: int = DEFAULT_CHUNK_CHARS,
        overlap_chars: int = DEFAULT_OVERLAP_CHARS,
    ) -> str:
        path = validate_input(pdf_value)
        if not title.strip():
            raise ValueError("Title is required.")
        paper = load_pdf(path, chunk_chars, overlap_chars, section_chunks=True)
        now = datetime.now(timezone.utc).isoformat()
        destination = (self.pdf_dir / (paper.document_id + ".pdf")).resolve()
        if destination.parent != self.pdf_dir:
            raise ValueError("Unsafe library path.")
        with self._connect() as connection:
            exists = connection.execute(
                "SELECT document_id FROM papers WHERE file_hash = ?",
                (paper.document_id,),
            ).fetchone()
            if exists:
                raise ValueError("Duplicate paper: %s" % exists["document_id"])
            connection.execute(
                """INSERT INTO papers
                (document_id, file_hash, source_name, title, authors, year, journal,
                 doi, keywords, license_note, page_count, added_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    paper.document_id, paper.document_id, path.name, title.strip(),
                    authors.strip(), year, journal.strip(), doi.strip(),
                    keywords.strip(), license_note.strip(), paper.page_count, now,
                ),
            )
            for chunk in paper.chunks:
                pages = chunk.citation
                index_text = f"{title.strip()} > {chunk.section or '본문'}\n{chunk.text}"
                cursor = connection.execute(
                    """INSERT INTO chunks(document_id, chunk_id, pages, text, index_text)
                    VALUES (?, ?, ?, ?, ?)""",
                    (paper.document_id, chunk.chunk_id, pages, chunk.text, index_text),
                )
                connection.execute(
                    """INSERT INTO chunks_fts
                    (rowid, title, keywords, text, document_id, chunk_id, pages)
                    VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        cursor.lastrowid, title.strip(), keywords.strip(), index_text,
                        paper.document_id, chunk.chunk_id, pages,
                    ),
                )
            connection.execute(
                """INSERT INTO paper_profiles(document_id, abstract, updated_at)
                VALUES (?, ?, ?)""",
                (paper.document_id, abstract.strip(), now),
            )
            self._bump_version(connection)
        shutil.copy2(str(path), str(destination))
        return paper.document_id

    def list_papers(self) -> List[Dict[str, object]]:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT document_id, title, authors, year, journal, doi,
                page_count, added_at FROM papers ORDER BY year DESC, title"""
            ).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _fts_query(query: str) -> str:
        terms = re.findall(r"[0-9A-Za-z가-힣_]{2,}", query)
        unique = list(dict.fromkeys(terms))[:20]
        if not unique:
            raise ValueError("Search query has no usable terms.")
        return " OR ".join('"%s"' % term.replace('"', "") for term in unique)

    def search(self, query: str, limit: int = 8) -> List[SearchHit]:
        expression = self._fts_query(query)
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT f.document_id, p.title, p.authors, p.year, p.doi,
                c.chunk_id, c.pages,
                CASE WHEN c.index_text IS NULL THEN snippet(chunks_fts, 2, '', '', ' … ', 80)
                     ELSE c.text END AS text,
                bm25(chunks_fts, 3.0, 1.5, 1.0) AS score
                FROM chunks_fts AS f
                JOIN chunks AS c ON c.rowid = f.rowid
                JOIN papers AS p ON p.document_id = c.document_id
                WHERE chunks_fts MATCH ?
                ORDER BY score LIMIT ?""",
                (expression, max(1, min(limit, 50))),
            ).fetchall()
        return [SearchHit(**dict(row)) for row in rows]

    def index_embeddings(self, embedder, batch_size: int = 4) -> int:
        with self._connect() as connection:
            rows = connection.execute(
                """SELECT c.rowid, COALESCE(
                    c.index_text, p.title || char(10) || p.keywords || char(10) || c.text
                ) AS index_text
                FROM chunks AS c JOIN papers AS p ON p.document_id = c.document_id
                LEFT JOIN chunk_embeddings AS e
                  ON e.chunk_rowid = c.rowid AND e.model = ?
                WHERE e.chunk_rowid IS NULL ORDER BY c.rowid""",
                (embedder.model,),
            ).fetchall()
        indexed = 0
        for offset in range(0, len(rows), batch_size):
            batch = rows[offset:offset + batch_size]
            texts = [row["index_text"] for row in batch]
            vectors = embedder.embed(texts)
            now = datetime.now(timezone.utc).isoformat()
            with self._connect() as connection:
                for row, vector in zip(batch, vectors):
                    blob = struct.pack("<%sf" % len(vector), *vector)
                    connection.execute(
                        """INSERT OR REPLACE INTO chunk_embeddings
                        (chunk_rowid, model, dimension, vector, indexed_at)
                        VALUES (?, ?, ?, ?, ?)""",
                        (row["rowid"], embedder.model, len(vector), blob, now),
                    )
                    indexed += 1
        return indexed

    def embedding_count(self, model: str) -> int:
        with self._connect() as connection:
            return int(connection.execute(
                "SELECT count(*) FROM chunk_embeddings WHERE model = ?", (model,)
            ).fetchone()[0])

    def embedding_rows(
        self,
        model: str,
        year_from: Optional[int] = None,
        year_to: Optional[int] = None,
        journal: str = "",
    ) -> List[sqlite3.Row]:
        """Fetch every indexed embedding row for reuse across several queries.

        A caller comparing many queries against the same corpus (e.g. one
        search per generated literature-search query) would otherwise repeat
        this join-and-decode for every query; the result only depends on the
        model/filter combination, so it is safe and much cheaper to fetch
        once and reuse.
        """
        conditions = ["e.model = ?"]
        values: List[object] = [model]
        if year_from is not None:
            conditions.append("p.year >= ?")
            values.append(year_from)
        if year_to is not None:
            conditions.append("p.year <= ?")
            values.append(year_to)
        if journal:
            conditions.append("p.journal LIKE ?")
            values.append("%%%s%%" % journal)
        with self._connect() as connection:
            return connection.execute(
                """SELECT c.rowid, c.document_id, p.title, p.authors, p.year, p.doi,
                c.chunk_id, c.pages, c.text, e.dimension, e.vector
                FROM chunk_embeddings AS e
                JOIN chunks AS c ON c.rowid = e.chunk_rowid
                JOIN papers AS p ON p.document_id = c.document_id
                WHERE %s""" % " AND ".join(conditions),
                values,
            ).fetchall()

    def hybrid_search(
        self,
        query: str,
        embedder,
        limit: int = 8,
        year_from: Optional[int] = None,
        year_to: Optional[int] = None,
        journal: str = "",
        query_vector: Optional[List[float]] = None,
        rows: Optional[List[sqlite3.Row]] = None,
    ) -> List[SearchHit]:
        lexical = self.search(query, limit=max(limit * 4, 20))
        if query_vector is None:
            query_vector = embedder.embed([query])[0]
        if rows is None:
            rows = self.embedding_rows(embedder.model, year_from, year_to, journal)
        allowed = {(row["document_id"], row["chunk_id"]) for row in rows}
        lexical = [
            hit for hit in lexical
            if (hit.document_id, hit.chunk_id) in allowed
        ]
        semantic = []
        for row in rows:
            vector = struct.unpack("<%sf" % row["dimension"], row["vector"])
            similarity = self._cosine(query_vector, vector)
            semantic.append((similarity, row))
        semantic.sort(key=lambda item: item[0], reverse=True)

        # Reciprocal-rank fusion avoids incomparable BM25/cosine score scales.
        fused: Dict[object, Dict[str, object]] = {}
        for rank, hit in enumerate(lexical, start=1):
            key = (hit.document_id, hit.chunk_id)
            fused[key] = {
                "hit": hit, "rrf": 1.0 / (60 + rank),
                "lexical": 1.0 / rank, "semantic": 0.0,
            }
        for rank, (similarity, row) in enumerate(semantic[:max(limit * 4, 20)], start=1):
            key = (row["document_id"], row["chunk_id"])
            if key not in fused:
                fused[key] = {
                    "hit": SearchHit(
                        document_id=row["document_id"], title=row["title"],
                        authors=row["authors"], year=row["year"], doi=row["doi"],
                        chunk_id=row["chunk_id"], pages=row["pages"],
                        text=row["text"][:1200], score=0.0,
                    ),
                    "rrf": 0.0, "lexical": 0.0, "semantic": 0.0,
                }
            fused[key]["rrf"] += 1.0 / (60 + rank)
            fused[key]["semantic"] = similarity
        ranked = sorted(fused.values(), key=lambda item: item["rrf"], reverse=True)
        results = []
        for item in ranked[:limit]:
            hit = item["hit"]
            hit.lexical_score = float(item["lexical"])
            hit.semantic_score = float(item["semantic"])
            hit.hybrid_score = float(item["rrf"])
            hit.score = hit.hybrid_score
            results.append(hit)
        return results

    @staticmethod
    def _cosine(left, right) -> float:
        if len(left) != len(right):
            raise ValueError("Embedding dimensions do not match.")
        dot = sum(a * b for a, b in zip(left, right))
        left_norm = math.sqrt(sum(value * value for value in left))
        right_norm = math.sqrt(sum(value * value for value in right))
        return dot / max(left_norm * right_norm, 1e-12)

    def remove(self, document_id: str) -> bool:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT rowid FROM chunks WHERE document_id = ?", (document_id,)
            ).fetchall()
            connection.executemany(
                "DELETE FROM chunks_fts WHERE rowid = ?",
                [(row["rowid"],) for row in rows],
            )
            deleted = connection.execute("DELETE FROM papers WHERE document_id = ?", (document_id,))
            if not deleted.rowcount:
                return False
            self._bump_version(connection)
        pdf = (self.pdf_dir / (document_id + ".pdf")).resolve()
        if pdf.parent == self.pdf_dir and pdf.exists():
            pdf.unlink()
        return True

    def count(self) -> int:
        with self._connect() as connection:
            return int(connection.execute("SELECT count(*) FROM papers").fetchone()[0])

    def set_profile(self, document_id: str, profile: Dict[str, object]) -> None:
        allowed = {
            "research_questions", "hypotheses", "theories", "media_types",
            "platforms", "countries", "methods", "sample", "variables",
            "findings", "limitations", "profile_status",
        }
        unknown = set(profile).difference(allowed)
        if unknown:
            raise ValueError("Unknown profile fields: %s" % ", ".join(sorted(unknown)))
        fields = []
        values = []
        for key, value in profile.items():
            fields.append("%s = ?" % key)
            values.append(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
        fields.append("updated_at = ?")
        values.append(datetime.now(timezone.utc).isoformat())
        values.append(document_id)
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE paper_profiles SET %s WHERE document_id = ?" % ", ".join(fields),
                values,
            )
            if cursor.rowcount == 0:
                raise ValueError("Unknown document ID: %s" % document_id)
            self._bump_version(connection)

    def get_profile(self, document_id: str) -> Dict[str, object]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM paper_profiles WHERE document_id = ?", (document_id,)
            ).fetchone()
        if not row:
            raise ValueError("Unknown document ID: %s" % document_id)
        result = dict(row)
        for key in (
            "research_questions", "hypotheses", "theories", "media_types",
            "platforms", "countries", "methods", "variables", "findings", "limitations",
        ):
            result[key] = json.loads(result[key])
        return result

    def version(self) -> int:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT value FROM library_meta WHERE key = 'version'"
            ).fetchone()
        return int(row["value"]) if row else 0

    @staticmethod
    def _bump_version(connection: sqlite3.Connection) -> None:
        connection.execute(
            """INSERT INTO library_meta(key, value) VALUES ('version', '1')
            ON CONFLICT(key) DO UPDATE SET value = CAST(value AS INTEGER) + 1"""
        )
