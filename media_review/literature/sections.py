"""Deterministic section boundaries for locally extracted literature PDFs."""

import re
import unicodedata
from bisect import bisect_right
from dataclasses import dataclass
from typing import List, Tuple

from ..models import Chunk


MAX_HEADING_CHARS = 60
MAX_NUMBERED_HEADING_WORDS = 8
MIN_SECTION_CHARS = 300
DEFAULT_CHUNK_CHARS = 9000
DEFAULT_OVERLAP_CHARS = 800

_REFERENCES = {"참고문헌", "references", "bibliography"}
_HEADINGS = _REFERENCES | {
    "초록", "국문초록", "영문초록", "서론", "연구배경", "이론적배경", "문헌고찰",
    "선행연구", "선행연구검토", "연구방법", "방법", "연구설계", "자료및방법",
    "분석방법", "연구결과", "분석결과", "결과", "논의", "결론", "결론및논의",
    "논의및결론", "연구의한계", "한계", "감사의글", "부록",
    "abstract", "introduction", "background", "theoretical framework",
    "literature review", "related work", "methods", "method", "methodology",
    "research methods", "materials and methods", "data and methods",
    "results", "findings", "discussion", "results and discussion",
    "conclusion", "conclusions", "limitations", "acknowledgments",
    "acknowledgements", "appendix",
}
_NUMBER = re.compile(r"^(?:[0-9]+(?:\.[0-9]+)*[.)]?|[IVXLCDM]+[.)])\s+")
_SENTENCE_END = re.compile(r"[.!?…;。！？]$|(?:한다|했다|된다|됐다|있다|없다|이다|였다|하였다)$")
_NUMBERED_PROSE = re.compile(
    r"\b(?:we|they|this study|there (?:is|are)|et al)\b|\b(?:figure|table)\s+\d|^(?:표|그림)\s*\d",
    re.IGNORECASE,
)


def _heading_key(title: str) -> str:
    # Korean headings are frequently extracted with inconsistent spacing.
    return title.replace(" ", "") if re.search("[가-힣]", title) else title.casefold()


def detect_heading(line: str) -> Tuple[str, bool]:
    """Return the extracted label and whether it starts the bibliography."""
    label = line.strip()
    normalized = " ".join(unicodedata.normalize("NFKC", label).split())
    if not normalized or len(normalized) > MAX_HEADING_CHARS:
        return "", False
    number = _NUMBER.match(normalized)
    title = normalized[number.end():] if number else normalized
    key = _heading_key(title.rstrip(":").rstrip())
    if key in _HEADINGS:
        return label, key in _REFERENCES
    if (number and len(title.split()) <= MAX_NUMBERED_HEADING_WORDS
            and re.search(r"[A-Za-z가-힣]", title)
            and not _SENTENCE_END.search(title)
            and not _NUMBERED_PROSE.search(title)):
        return label, False
    return "", False


@dataclass
class _Section:
    start: int
    end: int
    heading: str


def _sections(text: str) -> List[_Section]:
    sections = []
    start, heading = 0, "본문"
    for line in re.finditer(r"[^\r\n]+", text):
        label, references = detect_heading(line.group())
        if not label:
            continue
        if text[start:line.start()].strip():
            sections.append(_Section(start, line.start(), heading))
        if references:
            return sections
        start, heading = line.start(), label
    if text[start:].strip():
        sections.append(_Section(start, len(text), heading))
    return sections


def _merge_short_sections(sections: List[_Section], minimum: int, maximum: int):
    groups: List[List[_Section]] = []
    for index, section in enumerate(sections):
        if groups:
            previous = groups[-1]
            previous_size = previous[-1].end - previous[0].start
            size = section.end - section.start
            if previous_size < minimum or (
                size < minimum and (previous_size + size <= maximum or index == len(sections) - 1)
            ):
                previous.append(section)
                continue
        groups.append([section])
    return groups


def section_chunks(pages: List[str], chunk_chars: int, overlap_chars: int) -> List[Chunk]:
    if chunk_chars <= 0 or overlap_chars < 0:
        raise ValueError("청크 상한은 양수여야 하며 겹침 길이는 음수일 수 없습니다.")
    # Small custom limits still make progress with the default overlap.
    overlap = min(overlap_chars, chunk_chars // 2)
    minimum = min(MIN_SECTION_CHARS, max(1, chunk_chars // 2))
    text = "\n".join(pages)
    page_ends = []
    offset = 0
    for page in pages:
        offset += len(page)
        page_ends.append(offset)
        offset += 1

    chunks = []
    for group in _merge_short_sections(_sections(text), minimum, chunk_chars):
        start, end = group[0].start, group[-1].end
        while start < end:
            stop = min(start + chunk_chars, end)
            if text[start:stop].strip():
                # Separators carry no source text and must not extend a citation.
                first = bisect_right(page_ends, start)
                last = bisect_right(page_ends, stop - 1)
                page_ids = [
                    index + 1 for index in range(first, last + 1)
                    if max(start, page_ends[index] - len(pages[index])) < min(stop, page_ends[index])
                ]
                labels = dict.fromkeys(
                    section.heading for section in group
                    if section.start < stop and start < section.end
                )
                first_page, last_page = page_ids[0] - 1, page_ids[-1] - 1
                body_start = max(start, page_ends[first_page] - len(pages[first_page]))
                body_end = min(stop, page_ends[last_page])
                chunks.append(Chunk(
                    "C%03d" % (len(chunks) + 1), page_ids, text[body_start:body_end],
                    {number: pages[number - 1] for number in page_ids},
                    section=" / ".join(labels),
                ))
            if stop == end:
                break
            start = stop - overlap
    return chunks
