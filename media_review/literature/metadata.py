import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional

from pypdf import PdfReader

from ..security import validate_input


@dataclass
class ExtractionQuality:
    page_count: int
    extracted_characters: int
    empty_pages: List[int]
    short_pages: List[int]
    replacement_character_ratio: float
    needs_ocr: bool
    reasons: List[str]


@dataclass
class MetadataCandidate:
    source_name: str
    title: str
    authors: str
    year: Optional[int]
    journal: str
    doi: str
    keywords: str
    abstract: str
    license_note: str
    extraction_quality: Dict[str, object]
    approved: bool = False

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=2)


DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Z0-9]+\b", re.IGNORECASE)
YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


def diagnose_pdf(pdf_value: str) -> ExtractionQuality:
    path = validate_input(pdf_value)
    reader = PdfReader(str(path))
    texts = [(page.extract_text() or "").strip() for page in reader.pages]
    lengths = [len(text) for text in texts]
    empty = [index + 1 for index, length in enumerate(lengths) if length == 0]
    short = [index + 1 for index, length in enumerate(lengths) if 0 < length < 100]
    total = sum(lengths)
    replacements = sum(text.count("\ufffd") for text in texts)
    ratio = replacements / max(total, 1)
    reasons = []
    if total < max(500, len(texts) * 100):
        reasons.append("전체 추출 텍스트가 지나치게 짧음")
    if len(empty) > max(1, len(texts) // 4):
        reasons.append("텍스트가 없는 페이지가 25%를 초과함")
    if ratio > 0.01:
        reasons.append("깨진 대체 문자가 1%를 초과함")
    return ExtractionQuality(
        page_count=len(texts),
        extracted_characters=total,
        empty_pages=empty,
        short_pages=short,
        replacement_character_ratio=round(ratio, 6),
        needs_ocr=bool(reasons),
        reasons=reasons,
    )


def inspect_metadata(pdf_value: str) -> MetadataCandidate:
    path = validate_input(pdf_value)
    reader = PdfReader(str(path))
    first_pages = "\n".join(
        (page.extract_text() or "") for page in reader.pages[:3]
    )
    lines = [
        re.sub(r"\s+", " ", line).strip()
        for line in first_pages.splitlines()
        if len(re.sub(r"\s+", " ", line).strip()) >= 3
    ]
    metadata = reader.metadata or {}
    title = str(metadata.get("/Title") or "").strip()
    if (
        not title
        or title.lower() in {"untitled", "microsoft word"}
        or len(title) > 300
    ):
        title = _infer_title(first_pages, lines, path.stem)
    author_value = str(metadata.get("/Author") or "").strip()
    authors = author_value if author_value.lower() not in {"", "unknown"} else ""
    doi_match = DOI_RE.search(first_pages)
    year_matches = [int(match.group(0)) for match in YEAR_RE.finditer(first_pages[:5000])]
    plausible_years = [year for year in year_matches if 1950 <= year <= 2100]
    abstract = _section_text(first_pages, ("abstract", "초록"), ("keywords", "주제어", "서론"))
    keywords = _keywords(first_pages)
    quality = diagnose_pdf(str(path))
    return MetadataCandidate(
        source_name=path.name,
        title=title,
        authors=authors,
        year=plausible_years[0] if plausible_years else None,
        journal="",
        doi=doi_match.group(0).rstrip(".,;)") if doi_match else "",
        keywords=keywords,
        abstract=abstract[:4000],
        license_note="",
        extraction_quality=asdict(quality),
    )


def _section_text(text: str, starts, ends) -> str:
    lowered = text.lower()
    positions = [lowered.find(label.lower()) for label in starts]
    positions = [position for position in positions if position >= 0]
    if not positions:
        return ""
    start = min(positions)
    end_positions = [
        lowered.find(label.lower(), start + 5) for label in ends
    ]
    end_positions = [position for position in end_positions if position > start]
    end = min(end_positions) if end_positions else min(len(text), start + 4000)
    return re.sub(r"\s+", " ", text[start:end]).strip()


def _keywords(text: str) -> str:
    match = re.search(
        r"(?:keywords?|주제어|핵심어)\s*[:：]\s*([^\n]{3,500})",
        text,
        re.IGNORECASE,
    )
    return re.sub(r"\s+", " ", match.group(1)).strip() if match else ""


def _infer_title(text: str, lines: List[str], fallback: str) -> str:
    head = text[:3000]
    boundary = re.search(r"\bAbstract\s*[:：]|초\s*록|국문\s*초록", head, re.IGNORECASE)
    before_abstract = head[:boundary.start()] if boundary else head[:800]
    # Some PDF extractors concatenate the title and the first English author.
    author_boundary = re.search(
        r"(?<=[a-z])(?=[A-Z][a-z]+\s+[A-Z][a-z]+(?:\d+\))?\s*(?:\(|By|,))",
        before_abstract,
    )
    if author_boundary:
        before_abstract = before_abstract[:author_boundary.start()]
    candidates = [
        re.sub(r"\s+", " ", line).strip(" -")
        for line in before_abstract.splitlines()
        if 8 <= len(re.sub(r"\s+", " ", line).strip()) <= 300
        and not re.match(
            r"^(?:keywords?|주제어|핵심어|초록|abstract|항목\s*내용)",
            re.sub(r"\s+", " ", line).strip(),
            re.IGNORECASE,
        )
    ]
    if candidates:
        return candidates[0]
    compact = re.sub(r"\s+", " ", before_abstract).strip(" -")
    return compact[:300] or fallback


def load_approved_metadata(path_value: str) -> Dict[str, object]:
    path = Path(path_value).expanduser().resolve()
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("approved") is not True:
        raise ValueError("Metadata JSON must contain approved: true after human review.")
    required = {"title", "authors", "year", "journal", "doi", "keywords", "license_note"}
    missing = required.difference(data)
    if missing:
        raise ValueError("Metadata JSON is missing: %s" % ", ".join(sorted(missing)))
    return data
