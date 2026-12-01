import hashlib
import io
import json
import re
import shutil
import tempfile
from collections import Counter
from pathlib import Path
from typing import Dict, List

from pypdf import PdfReader

from .models import Chunk, Paper


def _clean(text: str) -> str:
    text = text.replace("\x00", " ").replace("\u00ad", "")
    # pypdf can expose LaTeXML's embedded base64 payload as page text. It is
    # not readable manuscript content and can dominate prompts on math-heavy PDFs.
    text = re.sub(r"<latexit\b[^>]*>.*?</latexit\s*>", " ", text,
                  flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"</?latexit\b[^>]*>", " ", text, flags=re.IGNORECASE)
    # Only Latin words use line-end hyphenation here. A Korean hyphen can
    # carry meaning, so retain it and normalize the line break instead.
    text = re.sub(r"(?<=[A-Za-z])-\s*\n\s*(?=[A-Za-z])", "", text)
    text = re.sub(r"(?<=[가-힣])\n(?=[가-힣])", " ", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_BROKEN_TOKEN = re.compile(r"[A-Za-z�]*�[A-Za-z�]*")
_PLAIN_WORD = re.compile(r"[A-Za-z]{3,}")
# Structural words, so a caption such as "T�bl� 2" is restorable even
# when the document never spells the word in a readable font.
_STRUCTURAL_WORDS = (
    "table", "tables", "figure", "figures", "abstract", "introduction", "method",
    "methods", "results", "discussion", "conclusion", "conclusions", "references",
    "findings", "appendix", "keywords", "background", "materials", "participants",
)


def _repair_replacement_chars(pages: List[str]) -> List[str]:
    """Restore words whose glyphs pypdf could not decode (U+FFFD).

    Some embedded fonts lack a ToUnicode map for a few letters, so "Table"
    comes out as "T�bl�" and caption/heading detection misses it.
    Each broken word is restored only when exactly one word of the same length
    in this document (or the structural list) fits the readable letters; an
    ambiguous word is left as extracted.
    """
    if not any("�" in page for page in pages):
        return pages
    counts: Counter = Counter()
    for page in pages:
        counts.update(word.lower() for word in _PLAIN_WORD.findall(page))
    for word in _STRUCTURAL_WORDS:
        counts[word] += 1
    by_length: Dict[int, List[str]] = {}
    for word in counts:
        by_length.setdefault(len(word), []).append(word)
    cache: Dict[str, str] = {}

    def restore(token: str) -> str:
        if token in cache:
            return cache[token]
        result = token
        # Some PDFs expose the same heading twice where overlapping text
        # layers meet (for example ``M\ufffdthodsM\ufffdthods``).  Repair the
        # repeated halves as one heading so section detection can recognize it.
        if len(token) >= 6 and len(token) % 2 == 0:
            midpoint = len(token) // 2
            first, second = token[:midpoint], token[midpoint:]
            if first.casefold() == second.casefold() and "\ufffd" in first:
                repaired_half = restore(first)
                if repaired_half != first:
                    result = repaired_half
                    cache[token] = result
                    return result
        lowered = token.lower()
        letters = [ch for ch in token if ch != "�"]
        if len(token) >= 3 and letters:
            fits = [word for word in by_length.get(len(token), ())
                    if all(a == "�" or a == b for a, b in zip(lowered, word))]
            if len(fits) > 1:
                fits.sort(key=lambda word: -counts[word])
                if counts[fits[0]] < 2 * counts[fits[1]]:
                    fits = []
                else:
                    fits = fits[:1]
            if len(fits) == 1:
                upper = all(ch.isupper() for ch in letters) and len(letters) > 1
                result = "".join(
                    (b.upper() if upper else b) if a == "�" else a
                    for a, b in zip(token, fits[0]))
        cache[token] = result
        return result

    return [_BROKEN_TOKEN.sub(lambda match: restore(match.group(0)), page) for page in pages]


def _image_pages(reader) -> List[int]:
    """One-based pages that embed a raster image (figures whose caption is
    part of the picture leave no caption text)."""
    found = []
    for number, page in enumerate(reader.pages, start=1):
        try:
            xobjects = (page.get("/Resources") or {}).get("/XObject") or {}
            if any((xobjects[name].get_object() or {}).get("/Subtype") == "/Image"
                   for name in xobjects):
                found.append(number)
        except Exception:
            continue
    return found


def _remove_repeated_margins(pages: List[str]) -> List[str]:
    """Drop only repeated short lines at page edges, never body text."""
    if len(pages) < 3:
        return pages
    lines_by_page = [page.splitlines() for page in pages]
    def key(line: str) -> str:
        return re.sub(r"\d+", "#", line.strip()).casefold()
    edge_counts = Counter()
    for lines in lines_by_page:
        nonempty = [line.strip() for line in lines if line.strip()]
        candidates = nonempty[:1] + nonempty[-1:]
        edge_counts.update(set(key(line) for line in candidates if len(line) <= 100))
    threshold = max(3, (len(pages) + 1) // 2)
    repeated = {line for line, count in edge_counts.items() if count >= threshold}
    cleaned = []
    for lines in lines_by_page:
        nonempty_indices = [index for index, line in enumerate(lines) if line.strip()]
        edges = set(nonempty_indices[:1] + nonempty_indices[-1:])
        cleaned.append("\n".join(
            line for index, line in enumerate(lines)
            if index not in edges or key(line) not in repeated
        ).strip())
    return cleaned


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _build_paper(
    source, document_id: str, source_name: str,
    chunk_chars: int, overlap_chars: int, parser: str = "pypdf",
    image_pages: List[int] = (),
) -> Paper:
    pages = ([page.extract_text() or "" for page in source.pages]
             if hasattr(source, "pages") else list(source))
    pages = _repair_replacement_chars(
        [_clean(text) for text in _remove_repeated_margins(pages)])
    chunks: List[Chunk] = []
    buffer = ""
    page_ids: List[int] = []

    for page_no, page_text in enumerate(pages, start=1):
        marked = "\n\n--- PAGE %d ---\n%s" % (page_no, page_text)
        if buffer and len(buffer) + len(marked) > chunk_chars:
            chunks.append(Chunk(
                "C%03d" % (len(chunks) + 1), page_ids[:], buffer.strip(),
                {number: pages[number - 1] for number in page_ids},
            ))
            tail = buffer[-overlap_chars:] if overlap_chars else ""
            buffer = "[OVERLAP]\n" + tail + marked
            page_ids = ([page_ids[-1]] if page_ids else []) + [page_no]
        else:
            buffer += marked
            page_ids.append(page_no)
    if buffer.strip():
        chunks.append(Chunk(
            "C%03d" % (len(chunks) + 1), page_ids, buffer.strip(),
            {number: pages[number - 1] for number in page_ids},
        ))

    if sum(len(value) for value in pages) < 500:
        raise ValueError("Extracted text is too short. The PDF may require local OCR.")
    return _paper_from_pages(pages, chunks, document_id, source_name, parser, image_pages)


def _build_section_paper(
    pages: List[str], document_id: str, source_name: str,
    chunk_chars: int, overlap_chars: int, parser: str, image_pages: List[int],
) -> Paper:
    from .literature.sections import section_chunks

    if sum(len(page.strip()) for page in pages) < 500:
        raise ValueError("Extracted text is too short. The PDF may require local OCR.")
    chunks = section_chunks(pages, chunk_chars, overlap_chars)
    return _paper_from_pages(pages, chunks, document_id, source_name, parser, image_pages)


def _paper_from_pages(pages, chunks, document_id, source_name, parser, image_pages) -> Paper:
    return Paper(
        document_id[:16], source_name, len(pages), chunks,
        {number: text for number, text in enumerate(pages, start=1)},
        source_sha256=document_id,
        parser=parser,
        image_pages=list(image_pages),
    )


def _opendataloader_pages(payload: object, page_count: int) -> List[str]:
    """Collect JSON text by its explicit one-based page number, in tree order."""
    if not isinstance(payload, dict):
        raise ValueError("OpenDataLoader JSON root must be an object")
    pages = {number: [] for number in range(1, page_count + 1)}

    def visit(node, inherited_page=None):
        if isinstance(node, list):
            for item in node:
                visit(item, inherited_page)
            return
        if not isinstance(node, dict):
            return
        raw_page = node.get("page number")
        try:
            page = int(raw_page)
        except (TypeError, ValueError):
            page = inherited_page
        if page is None:
            page = inherited_page
        if page in pages:
            content = node.get("content")
            if isinstance(content, str) and content.strip():
                pages[page].append(content.strip())
        visit(node.get("kids", []), page)

    visit(payload.get("kids", []))
    return ["\n".join(pages[number]) for number in range(1, page_count + 1)]


def _extract_opendataloader(path: Path, page_count: int) -> List[str]:
    """Run local Java extraction only. Hybrid/OCR backends are never enabled."""
    from opendataloader_pdf import convert

    with tempfile.TemporaryDirectory(prefix="mpr-opendataloader-") as output_dir:
        convert(
            input_path=str(path), output_dir=output_dir, format="json", quiet=True,
            image_output="off", hybrid_fallback=False,
        )
        outputs = list(Path(output_dir).glob("*.json"))
        if len(outputs) != 1:
            raise ValueError("OpenDataLoader did not produce one JSON result")
        payload = json.loads(outputs[0].read_text(encoding="utf-8"))
        reported_count = int(payload.get("number of pages", -1))
        if reported_count != page_count:
            raise ValueError("OpenDataLoader page count does not match the PDF")
        pages = _opendataloader_pages(payload, page_count)
        if not any(text.strip() for text in pages):
            raise ValueError("OpenDataLoader returned no page text")
        return pages


def _extract_pages(path: Path, pdf_parser: str = "pypdf"):
    """Use the selected local parser; OpenDataLoader failures fall back to pypdf."""
    if pdf_parser not in {"pypdf", "odl"}:
        raise ValueError("pdf_parser must be pypdf or odl")
    reader = PdfReader(str(path))
    page_count = len(reader.pages)
    if pdf_parser == "odl" and shutil.which("java"):
        try:
            from importlib.util import find_spec
            available = find_spec("opendataloader_pdf") is not None
        except (ImportError, ValueError):
            available = False
        if available:
            try:
                return _extract_opendataloader(path, page_count), "opendataloader-pdf"
            except Exception:
                # Parsing errors and unsupported PDFs retain the prior local
                # parser behavior; the manifest records the parser used.
                pass
    return [page.extract_text() or "" for page in reader.pages], "pypdf"


def load_pdf(path: Path, chunk_chars: int, overlap_chars: int,
             pdf_parser: str = "pypdf", *, section_chunks: bool = False) -> Paper:
    """Load a local PDF, with section chunking available for the literature library."""
    pages, parser = _extract_pages(Path(path), pdf_parser)
    build = _build_section_paper if section_chunks else _build_paper
    return build(
        pages, _sha256_file(path), Path(path).name, chunk_chars, overlap_chars,
        parser=parser, image_pages=_image_pages(PdfReader(str(path))),
    )


def load_pdf_bytes(
    data: bytes, source_name: str, chunk_chars: int, overlap_chars: int,
    pdf_parser: str = "pypdf",
) -> Paper:
    """Load a PDF from in-memory bytes (used by the UI) without ever touching disk."""
    if pdf_parser not in {"pypdf", "odl"}:
        raise ValueError("pdf_parser must be pypdf or odl")
    if pdf_parser == "odl" and shutil.which("java"):
        try:
            from importlib.util import find_spec
            available = find_spec("opendataloader_pdf") is not None
        except (ImportError, ValueError):
            available = False
        if available:
            try:
                with tempfile.TemporaryDirectory(prefix="mpr-upload-") as temp_dir:
                    path = Path(temp_dir) / "upload.pdf"
                    path.write_bytes(data)
                    reader = PdfReader(io.BytesIO(data))
                    pages = _extract_opendataloader(path, len(reader.pages))
                parser = "opendataloader-pdf"
            except Exception:
                reader = PdfReader(io.BytesIO(data))
                pages = [page.extract_text() or "" for page in reader.pages]
                parser = "pypdf"
        else:
            reader = PdfReader(io.BytesIO(data))
            pages = [page.extract_text() or "" for page in reader.pages]
            parser = "pypdf"
    else:
        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages]
        parser = "pypdf"
    return _build_paper(
        pages, _sha256_bytes(data), source_name, chunk_chars, overlap_chars,
        parser=parser, image_pages=_image_pages(PdfReader(io.BytesIO(data))),
    )
