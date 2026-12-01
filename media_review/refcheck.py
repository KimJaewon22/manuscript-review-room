"""Conservative author/year citation-to-reference checks with page evidence."""

import re
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .sections import detect_sections, page_section_map

_YEAR = r"(?:19|20)\d{2}[a-z]?"
_LATIN_CHARS = r"A-Za-z\u00C0-\u024F"
_LATIN_NAME = rf"[A-Z\u00C0-\u00DE][{_LATIN_CHARS}'\u2019.-]{{1,30}}"
_KO_NAME = r"[가-힣]{2,5}"
_AUTHOR = (rf"(?:{_LATIN_NAME}(?:\s+(?:et\s+al\s*\.?|and\s+{_LATIN_NAME})|"
           rf"\s*&\s*{_LATIN_NAME})?|{_KO_NAME}(?:\s+\uC678|,\s*{_KO_NAME})?)")
_NARRATIVE = re.compile(rf"(?P<author>{_AUTHOR})\s*\(\s*(?P<year>{_YEAR})\s*\)", re.I)
_PAREN = re.compile(rf"\((?P<body>[^()\n]{{1,240}}?\b{_YEAR}[^()\n]{{0,100}})\)")
_YEAR_IN_BODY = re.compile(rf"(?P<author>{_AUTHOR})\s*,?\s*(?P<year>{_YEAR})", re.I)


def _normalize(text: str) -> str:
    return "".join(" " if ord(char) == 0x3000 else
                   chr(ord(char) - 0xFEE0) if 0xFF01 <= ord(char) <= 0xFF5E else char
                   for char in text)


def _norm_author(value: str) -> str:
    value = re.split(r"\s+(?:et\s+al\s*\.?|외|and\s+)|\s*&\s*|,", value.strip(), maxsplit=1, flags=re.I)[0]
    return re.sub(r"[^\w가-힣]", "", value).casefold()


def _reference_section(page_texts: Dict[int, str], supplied: Optional[Sequence[int]]):
    if supplied is not None:
        pages = list(supplied)
        return pages if pages else None
    mapping = page_section_map(detect_sections(page_texts))
    pages = [page for page, section in mapping.items() if section == "references"]
    if pages:
        return pages
    # Also recognize standalone reference headings that older section maps may miss.
    heading = re.compile(r"^\s*(?:references|bibliography|참고문헌|참고 문헌)\s*$", re.I)
    for page, text in sorted(page_texts.items()):
        if any(heading.match(line) for line in text.splitlines()):
            return list(range(page, max(page_texts) + 1))
    return None


def _author_year_pairs(text: str) -> List[Tuple[str, str]]:
    text = _normalize(text)
    # PDFs may wrap an author-year citation across extracted text lines.
    text = re.sub(r"(?<=\w)-\s*\n\s*(?=\w)", "-", text)
    text = re.sub(r"\s*\n\s*", " ", text)
    pairs = [(m.group("author"), m.group("year")) for m in _NARRATIVE.finditer(text)]
    for match in _PAREN.finditer(text):
        body = match.group("body")
        for item in re.split(r"\s*;\s*", body):
            for pair in _YEAR_IN_BODY.finditer(item):
                author = pair.group("author").strip()
                if author.endswith("&") or re.search(r"\bthe\s*&$", author, re.I):
                    continue
                pairs.append((author, pair.group("year")))
    unique = []
    seen = set()
    for author, year in pairs:
        key = (_norm_author(author), year.casefold())
        if key[0] and key not in seen:
            seen.add(key)
            unique.append((author, year))
    return unique


def _reference_entries(page_texts: Dict[int, str], pages: Iterable[int]):
    """Parse confident APA, Korean author-year, and numbered Vancouver entries."""
    entries = []
    numbered_re = re.compile(r"^\s*(?:\[?\d{1,3}\]?\s*[.)]\s*)")
    apa_re = re.compile(rf"^[A-Z\u00C0-\u00DE][{_LATIN_CHARS}'\u2019.-]+,\s*[A-Z\u00C0-\u00DE]\.")
    vancouver_re = re.compile(rf"^[A-Z\u00C0-\u00DE][{_LATIN_CHARS}'\u2019.-]+(?:\s+[A-Z\u00C0-\u00DE][{_LATIN_CHARS}'\u2019.-]+)?\s+[A-Z\u00C0-\u00DE]{{1,3}}(?:\s*,|\s*:)")
    korean_re = re.compile("^[\\uac00-\\ud7a3]{2,5}\\s*\\(")
    korean_entry_re = re.compile("(?<![\\uac00-\\ud7a3])\\s+(?=[\\uac00-\\ud7a3]{2,5}\\s*\\()")
    for page in pages:
        text = _normalize(page_texts.get(page, ""))
        # Split at explicit numbered entries and APA author/year starts.
        text = re.sub(r"(?<!^)\s+(?=\d{1,3}[.)]\s+[A-Z\u00C0-\u00DE][A-Za-z\u00C0-\u024F])", "\n", text)
        text = re.sub(r"(?<![&,A-Za-z\u00C0-\u024F])\s+(?=[A-Z\u00C0-\u00DE][A-Za-z\u00C0-\u024F'\u2019.-]+,\s*[A-Z]\.)", "\n", text)
        text = korean_entry_re.sub("\n", text)
        for raw in text.splitlines():
            line = " ".join(raw.split())
            if not line:
                continue
            numbered = numbered_re.match(line)
            if numbered:
                entries.append(line[numbered.end():].strip())
            elif apa_re.match(line) or korean_re.match(line) or vancouver_re.match(line):
                entries.append(line)
            elif entries:
                entries[-1] += " " + line
    parsed = []
    for entry in entries:
        year = re.search(r"\b(?P<year>%s)\b" % _YEAR, entry)
        if not year:
            continue
        prefix = entry[:year.start()].strip(" .,(;[]")
        if vancouver_re.match(entry):
            author_name = re.split(r"[:,]", entry.split(",", 1)[0], maxsplit=1)[0].strip()
            author_name = re.sub(r"\s+[A-Z]{1,3}\.?$", "", author_name)
        elif apa_re.match(entry):
            author_name = entry.split(",", 1)[0]
        else:
            match = re.match(r"(?P<author>%s|%s)" % (_LATIN_NAME, _KO_NAME), prefix)
            if not match:
                continue
            author_name = match.group("author")
        author = _norm_author(author_name)
        if author and ("(" + year.group("year") in entry or apa_re.match(entry)
                       or vancouver_re.match(entry)):
            parsed.append((author, year.group("year"), entry))
    return parsed


def check_references(
    page_texts: Dict[int, str], reference_pages: Optional[Sequence[int]] = None,
    limit: int = 150,
) -> List[dict]:
    """Report missing, uncited and year-mismatched entries; skip absent ref sections."""
    refs = _reference_section(page_texts, reference_pages)
    if not refs:
        return []
    parsed_refs = _reference_entries(page_texts, refs)
    # If the list format cannot be identified, emitting "missing" citations
    # would be an unsupported claim. Skip the comparison entirely.
    if not parsed_refs:
        return []
    ref_keys = {(author, year.casefold()) for author, year, _ in parsed_refs}
    ref_keys |= {(author.split()[-1], year.casefold()) for author, year, _ in parsed_refs}
    ref_authors = {author for author, _, _ in parsed_refs}
    ref_author_tokens = {token for author in ref_authors for token in re.findall(r"[a-z]+", author)}
    for _, _, entry in parsed_refs:
        first_author = re.split(r"[:,]", entry.split(",", 1)[0], maxsplit=1)[0].strip()
        first_author = re.sub(r"\s+[A-Z]{1,3}\.?$", "", first_author)
        latin_names = [match.group(0) for match in re.finditer(_LATIN_NAME, first_author)]
        if latin_names:
            ref_author_tokens.add(_norm_author(" ".join(latin_names)))
            ref_author_tokens.update(_norm_author(token) for token in latin_names)
    cited: Dict[Tuple[str, str], Tuple[int, str, str]] = {}
    for page, text in sorted(page_texts.items()):
        if page in refs:
            continue
        for author, year in _author_year_pairs(text):
            key = (_norm_author(author), year.casefold())
            if key[0]:
                cited.setdefault(key, (page, author, year))
    findings = []

    def add(kind, severity, page, evidence, message):
        findings.append({"id": "RF%d" % (len(findings) + 1), "kind": kind,
                         "severity": severity, "page": page, "pages": [page],
                         "evidence": "[p.%d] %s" % (page, evidence[:240]),
                         "message": message})

    for (author_key, year_key), (page, author, year) in cited.items():
        author_key = re.split(r"\s+(?:et\s+al\.?|and)\b|\s*&\s*|,", author_key, maxsplit=1)[0]
        if (author_key, year_key) in ref_keys or author_key in ref_author_tokens:
            continue
        matching_years = [year for ref_author, year, _ in parsed_refs
                          if ref_author == author_key or author_key in re.findall(r"[a-z]+", ref_author)]
        if matching_years:
            add("year_mismatch", "optional", page, "%s (%s)" % (author, year),
                "본문 인용 연도와 참고문헌 연도가 다를 수 있음")
        else:
            add("cited_but_missing", "important", page, "%s (%s)" % (author, year),
                "본문 인용에 대응하는 참고문헌 항목을 찾지 못함")
    cited_keys = {(re.split(r"\s+(?:et\s+al\.?|and)\b|\s*&\s*|,", author, maxsplit=1)[0], year)
                  for author, year in cited}
    cited_author_tokens = {token for cited_author, _ in cited_keys for token in re.findall(r"[a-z]+", cited_author)}
    for page in refs:
        for author, year, entry in parsed_refs:
            first_author = re.split(r"[:,]", entry.split(",", 1)[0], maxsplit=1)[0].strip()
            first_author = re.sub(r"\s+[A-Z]{1,3}\.?$", "", first_author)
            latin_names = [match.group(0) for match in re.finditer(_LATIN_NAME, first_author)]
            aliases = ({_norm_author(" ".join(latin_names))} |
                       {_norm_author(token) for token in latin_names}) if latin_names else set()
            if (author, year.casefold()) not in cited_keys and not aliases.intersection(cited_author_tokens):
                add("listed_but_uncited", "optional", page, entry,
                    "본문에서 인용된 항목을 찾지 못함")
                if len(findings) >= limit:
                    return findings
    return findings[:limit]
