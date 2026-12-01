"""Deterministic (no-LLM) pre-processing: `pre.json`.

Everything here is regex/keyword extraction over the page texts so later
LLM stages can cite stable ids (`S3`, `C7`, `H1`, `R2`, `L1`) instead of
re-deriving facts, and so each id can be checked mechanically. Values are
candidates, never conclusions: nothing here judges the paper.
"""

import re
from typing import Dict, Iterable, List, Optional, Sequence

from .models import Paper
from .limitations import extract_limitations
from .report_checks import detect_designs, run_report_checks
from .rules import deterministic_signals
from .sections import detect_sections, page_section_map


PRE_VERSION = 6

_COUNT_WITH_UNIT = re.compile(
    r"(?:\(\s*)?(?P<value>\d[\d,]*)(?:\s*\))?\s+"
    r"(?P<unit>experimental\s+realizations?|"
    r"realizations?|runs?|respondents?|participants?|subjects?|samples?|"
    r"conditions?|bots?|groups?|iterations?)\b", re.I,
)
_N_COUNT = re.compile(r"\bN\s*=\s*(?P<value>\d[\d,]*)\b", re.I)

STAT_PATTERNS = (
    ("N", re.compile(r"\b[Nn]\s*=\s*\d[\d,]*|(?:표본|응답자|참여자|참가자)\s*(?:수\s*)?(?:는|은|:)?\s*(?:총\s*)?\d[\d,]*\s*명")),
    ("p", re.compile(r"(?<![A-Za-z])p\s*[<=>≤≥]\s*0?\.\d+")),
    ("beta", re.compile(r"(?:β|beta|\bB\b|\bb\b)\s*=\s*-?0?\.\d+|(?:β|beta)\s*=\s*-?\d+\.\d+", re.I)),
    ("M/SD", re.compile(r"\bM\s*=\s*-?\d+(?:\.\d+)?\s*,?\s*SD\s*=\s*\d+(?:\.\d+)?|평균\s*(?:=|:)?\s*\d+\.\d+\s*\(?\s*(?:표준편차|SD)\s*(?:=|:)?\s*\d+\.\d+")),
    ("t", re.compile(r"\bt\s*\(\s*\d+(?:\.\d+)?\s*\)\s*=\s*-?\d+(?:\.\d+)?")),
    ("F", re.compile(r"\bF\s*\(\s*\d+\s*,\s*\d+(?:\.\d+)?\s*\)\s*=\s*\d+(?:\.\d+)?")),
    ("chi2", re.compile(r"(?:χ2|χ²|chi-?square)\s*(?:\(\s*[^)]{1,20}\))?\s*=\s*\d+(?:\.\d+)?", re.I)),
    ("alpha", re.compile(r"(?:Cronbach'?s?\s*)?(?:α|alpha|크론바흐\s*알파)\s*(?:값|계수)?\s*(?:=|:|는|은)?\s*0?\.\d+", re.I)),
    ("r", re.compile(r"(?<![A-Za-z])r\s*=\s*-?0?\.\d+")),
    ("R2", re.compile(r"\bR\s*(?:2|²)\s*=\s*0?\.\d+")),
)

HYPOTHESIS_LABEL = re.compile(
    r"^\s*(?:\(?\s*)(H\d{1,2}[a-z]?|RQ\s*\d{1,2}|가설\s*\d{1,2}|연구\s*(?:문제|질문)\s*\d{1,2})\s*[).:：-]?\s*",
    re.I,
)
CLAIM_CUES = re.compile(
    r"(결과적으로|나타났다|확인되었다|확인됐다|밝혀졌다|시사한다|보여준다|의미한다|"
    r"영향을\s*미(?:쳤|친다)|유의(?:미)?(?:하게|한)|기여한다|주장한다|드러났다|"
    r"\bwe\s+find\b|\bsuggests?\b|\bindicates?\b|\bdemonstrates?\b|\bshows?\b)",
    re.I,
)
SENTENCE_SPLIT = re.compile(r"(?<=[.?!。])\s+|\n+")
KEYWORD_LINE = re.compile(
    r"(?:주제어|주요어|키워드|핵심어|Key\s*words?)\s*[:：]\s*(.+)", re.I
)
_EN_AUTHOR = (
    r"([A-Z][A-Za-z'\-]+)(?:\s+et\s+al\.?|\s+(?:&|and)\s+[A-Z][A-Za-z'\-]+|"
    r"(?:과|와)\s+[A-Z][A-Za-z'\-]+)?"
)
_KO_AUTHOR = r"([가-힣]{2,4})(?:\s*외|\s*·\s*[가-힣]{2,4})?"
CITATION_PATTERNS = (
    re.compile(_EN_AUTHOR + r"\s*\(\s*((?:19|20)\d{2})[a-z]?\s*\)"),
    re.compile(r"\(\s*" + _EN_AUTHOR + r",\s*((?:19|20)\d{2})"),
    re.compile(_KO_AUTHOR + r"\s*\(\s*((?:19|20)\d{2})[a-z]?\s*\)"),
    re.compile(r"\(\s*" + _KO_AUTHOR + r"\s*,\s*((?:19|20)\d{2})"),
)
_PARTICLES = re.compile(
    r"(?:은|는|이|가|을|를|에게|에서|에|의|과|와|으로|로|보다|도)(?=\s|$)"
)
_PREDICATE_TAIL = re.compile(
    r"\s*(?:정적|부적|긍정적|부정적)?\s*(?:인\s*)?(?:영향을|관계가|차이가|효과가)?\s*"
    r"(?:미칠|있을|클|높을|낮을|강할|나타날)?\s*것이다\.?$|[.?]$"
)


def _sentences(text: str) -> List[str]:
    return [
        " ".join(part.split()) for part in SENTENCE_SPLIT.split(text)
        if part and part.strip()
    ]


def _reference_pages(page_texts: Dict[int, str]) -> List[int]:
    spans = detect_sections(page_texts)
    mapping = page_section_map(spans)
    return sorted(page for page, name in mapping.items() if name == "references")


def extract_stats(page_texts: Dict[int, str], limit: int = 200) -> List[Dict[str, object]]:
    rows, seen = [], set()
    for page in sorted(page_texts):
        for kind, pattern in STAT_PATTERNS:
            for match in pattern.finditer(page_texts[page]):
                text = " ".join(match.group(0).split())
                key = (kind, text, page)
                if key in seen:
                    continue
                seen.add(key)
                rows.append({"kind": kind, "text": text, "page": page})
    rows = rows[:limit]
    for index, row in enumerate(rows, start=1):
        row["id"] = "S%d" % index
    return [dict(id=row.pop("id"), **row) for row in rows]


def extract_hypotheses(page_texts: Dict[int, str]) -> List[Dict[str, object]]:
    rows, seen = [], set()
    for page in sorted(page_texts):
        for sentence in _sentences(page_texts[page]):
            match = HYPOTHESIS_LABEL.match(sentence)
            if not match:
                continue
            label = re.sub(r"\s+", "", match.group(1)).upper().replace("가설", "H")
            body = sentence[match.end():].strip()
            if len(body) < 6 or label in seen:
                continue
            seen.add(label)
            rows.append({"id": label, "text": body[:300], "page": page})
    return rows


def extract_claim_candidates(
    page_texts: Dict[int, str], skip_pages: Iterable[int] = (), limit: int = 60,
) -> List[Dict[str, object]]:
    skip = set(skip_pages)
    rows, seen = [], set()
    for page in sorted(page_texts):
        if page in skip:
            continue
        for sentence in _sentences(page_texts[page]):
            if len(sentence) < 15 or not CLAIM_CUES.search(sentence):
                continue
            key = sentence.casefold()
            if key in seen:
                continue
            seen.add(key)
            rows.append({
                "id": "C%d" % (len(rows) + 1), "text": sentence[:300], "page": page,
            })
            if len(rows) >= limit:
                return rows
    return rows


def _reference_keys(page_texts: Dict[int, str], pages: Sequence[int]) -> set:
    keys = set()
    for page in pages:
        for line in page_texts[page].splitlines():
            year = re.search(r"((?:19|20)\d{2})", line)
            name = re.match(r"\s*([A-Z][A-Za-z'\-]+|[가-힣]{2,4})", line)
            if year and name:
                keys.add((name.group(1).casefold(), year.group(1)))
    return keys


def extract_citations(
    page_texts: Dict[int, str], reference_pages: Sequence[int] = (), limit: int = 300,
) -> List[Dict[str, object]]:
    """In-text author-year candidates, each marked against the reference list."""
    ref_pages = list(reference_pages)
    ref_keys = _reference_keys(page_texts, ref_pages)
    rows, seen = [], set()
    for page in sorted(page_texts):
        if page in ref_pages:
            continue
        for pattern in CITATION_PATTERNS:
            for match in pattern.finditer(page_texts[page]):
                author, year = match.group(1), match.group(2)
                key = (author.casefold(), year)
                if key in seen:
                    continue
                seen.add(key)
                rows.append({
                    "author": author, "year": year, "page": page,
                    "in_references": key in ref_keys if ref_keys else None,
                })
                if len(rows) >= limit:
                    return rows
    return rows


def build_page_index(paper: Paper, snippet_chars: int = 200) -> List[Dict[str, object]]:
    mapping = page_section_map(detect_sections(paper.page_texts))
    return [
        {
            "page": page,
            "section": mapping.get(page, "unknown"),
            "excerpt": " ".join(paper.page_texts[page].split())[:snippet_chars],
        }
        for page in sorted(paper.page_texts)
    ]


def _title_candidate(page_texts: Dict[int, str]) -> str:
    first = page_texts.get(min(page_texts)) if page_texts else ""
    for line in (first or "").splitlines():
        value = " ".join(line.split())
        if 8 <= len(value) <= 120 and not re.search(r"(?:19|20)\d{2}|vol\.|pp\.|issn|doi", value, re.I):
            return value
    return ""


def _hypothesis_phrase(text: str) -> str:
    value = _PREDICATE_TAIL.sub("", text.strip())
    parts = [
        part.strip(" ,·") for part in _PARTICLES.split(value)
        if 2 <= len(part.strip(" ,·")) <= 20
    ]
    return " ".join(parts[:2])


def extract_lit_queries(
    text_or_pages, hypotheses: Optional[Sequence[Dict[str, object]]] = None,
    limit: int = 8,
) -> List[str]:
    """Rule-based literature queries: keywords line, title, hypothesis phrases.

    Accepts a page dict (manuscript) or a plain string (e.g. a dossier) so
    the literature agent keeps working when called without pre.json.
    """
    if isinstance(text_or_pages, dict):
        page_texts = text_or_pages
        text = "\n".join(page_texts[page] for page in sorted(page_texts))
    else:
        text = str(text_or_pages or "")
        page_texts = {1: text}
    if hypotheses is None:
        hypotheses = extract_hypotheses(page_texts)
    candidates: List[str] = []
    match = KEYWORD_LINE.search(text)
    if match:
        candidates.extend(
            part for part in re.split(r"\s*[,;，；·/]\s*", match.group(1))[:6]
        )
    title = _title_candidate(page_texts)
    if title:
        candidates.append(title[:80])
    candidates.extend(_hypothesis_phrase(str(row["text"])) for row in hypotheses)
    queries, seen = [], set()
    for value in candidates:
        value = " ".join(value.strip(" .'\"`").split())
        key = value.casefold()
        if len(value) >= 2 and key not in seen:
            seen.add(key)
            queries.append(value)
    return queries[:limit]


def _count_context(text: str) -> Dict[str, str]:
    folded = " ".join(text.casefold().split())
    scope = ("per_condition" if re.search(r"per condition|each condition|each of the.*conditions", folded)
             else "total" if re.search(r"in total|total of|overall|all conditions", folded) else "unknown")
    condition = re.search(r"\bcondition\s+([a-z0-9]+)\b", folded)
    name = condition.group(1) if condition and condition.group(1) not in {
        "contains", "has", "with", "was", "were", "in", "of", "and"} else "unspecified"
    analysis = ("final" if re.search(r"final|after exclusion|retained|analys[ei]d|analyz[ei]d", folded)
                else "initial" if re.search(r"initial|before exclusion|recruited", folded)
                else "unspecified")
    return {"count_scope": scope, "condition": name, "analysis_set": analysis}


def numeric_consistency_candidates(page_texts: Dict[int, str]) -> List[Dict[str, object]]:
    """Sentence/caption/table candidates; differences are never proven errors.

    Counts of distinct run IDs are supported only for an explicit run-ID column.
    Initial/final sets remain labelled alignment questions, not direct mismatches.
    """
    page_sections = page_section_map(detect_sections(page_texts))
    aliases = {"experimental realization": "runs", "experimental realizations": "runs",
               "realization": "runs", "realizations": "runs", "run": "runs", "runs": "runs",
               "respondent": "participants", "respondents": "participants",
               "participant": "participants", "participants": "participants",
               "subject": "participants", "subjects": "participants", "sample": "participants",
               "samples": "participants", "condition": "conditions", "conditions": "conditions",
               "bot": "bots", "bots": "bots", "group": "groups", "groups": "groups",
               "iteration": "iterations", "iterations": "iterations"}
    mentions = []
    caption = re.compile(r"^\s*(?:table|figure|fig\.)\s+[A-Z]?\d+\s*[:.]", re.I)
    for page, text in sorted(page_texts.items()):
        section = page_sections.get(page, "unknown")
        # Keep wrapped prose together, but captions/table rows remain blocks.
        blocks, pending = [], []
        def flush():
            if pending:
                blocks.extend((part.strip(), "main_text") for part in
                              re.split(r"(?<=[.!?])\s+", " ".join(pending)) if part.strip())
                pending.clear()
        lines = text.splitlines()
        for line in lines:
            if caption.match(line):
                flush()
                blocks.append((line.strip(), "table_figure_appendix"))
            elif not line.strip():
                flush()
            else:
                pending.append(line.strip())
        flush()
        for quote, location in blocks:
            if section == "references" and location == "main_text":
                continue
            if section == "appendix":
                location = "table_figure_appendix"
            matches = [(m, aliases[" ".join(m.group("unit").lower().split())])
                       for m in _COUNT_WITH_UNIT.finditer(quote)]
            matches += [(m, "participants") for m in _N_COUNT.finditer(quote)]
            for match, unit in matches:
                record = {"value": int(match.group("value").replace(",", "")), "page": page,
                          "quote": quote, "location": location, "unit": unit,
                          **_count_context(quote)}
                if record not in mentions:
                    mentions.append(record)
        for index, line in enumerate(lines):
            if not re.match(r"^\s*run[ _-]*(?:id|number)\b", line, re.I):
                continue
            rows = []
            for following in lines[index + 1:]:
                match = re.match(r"^\s*(\d+)\s*(?:[|,;\t]|\s|$)", following)
                if not match:
                    break
                rows.append((int(match.group(1)), following))
            if len({value for value, _ in rows}) < 2:
                continue
            quote = "\n".join([line] + [row for _, row in rows])
            mentions.append({"value": len({value for value, _ in rows}), "page": page,
                             "quote": quote, "location": "table_figure_appendix", "unit": "runs",
                             "derivation": "distinct_run_ids", "run_ids": sorted({v for v, _ in rows}),
                             **_count_context(line)})
    candidates = []
    for i, left in enumerate(mentions):
        for right in mentions[i + 1:]:
            if left["unit"] != right["unit"] or left["value"] == right["value"]:
                continue
            if any(left[key] != right[key] and left[key] != unknown and right[key] != unknown
                   for key, unknown in (("count_scope", "unknown"), ("condition", "unspecified"))):
                continue
            # Same-sentence counts may describe different groups; retain only
            # cross-block pairs, including body vs body and same-page captions.
            if left["page"] == right["page"] and left["quote"] == right["quote"]:
                continue
            pair = [left, right]
            candidates.append({"id": "NC%d" % (len(candidates) + 1),
                               "kind": "numeric_count_mismatch_candidate", "unit": left["unit"],
                               "main_text": [r for r in pair if r["location"] == "main_text"],
                               "table_figure_appendix": [r for r in pair if r["location"] != "main_text"],
                               "evidence": pair, "pages": sorted({left["page"], right["page"]}),
                               "requires_alignment": any(left[k] != right[k] for k in
                                                         ("count_scope", "condition", "analysis_set")),
                               "status": "candidate"})
            if len(candidates) == 30:
                return candidates
    return candidates


def hits_as_rows(hits) -> List[Dict[str, object]]:
    return [
        {
            "id": "L%d" % index, "document_id": hit.document_id,
            "title": hit.title, "year": hit.year, "chunk_id": hit.chunk_id,
            "pages": hit.pages, "score": round(float(hit.score), 4),
            # Reviewer A compares against this when pre.json comes from cache.
            "snippet": " ".join(str(hit.text).split())[:300],
        }
        for index, hit in enumerate(hits, start=1)
    ]


def journal_rank_rows(profiles, basis_text: str, page_texts=None, use_profiles=True) -> List[Dict[str, object]]:
    """Same sourced score and reasons as the recommendation report."""
    from .journals import JournalCatalog

    ranked = JournalCatalog.rank_details_for_dossier(
        list(profiles), basis_text, page_texts=page_texts, use_profiles=use_profiles)
    return [{"rank": rank, "journal_id": row["profile"].journal_id,
             "name": row["profile"].name, "overlap": len(row["topic_overlaps"]),
             "indexing": list(row["profile"].indexing), "metrics": row["profile"].metrics,
             "source_url": row["profile"].source_url, "checked_at": row["profile"].checked_at,
             "score": row["score"], "topic_score": row["topic_score"],
             "method_score": row["method_score"], "format_score": row["format_score"],
             "confidence": row["confidence"]}
            for rank, row in enumerate(ranked, start=1)]


# --- article type (deterministic; "unknown" when unsure) -------------------
# (pattern, weight, counts_in_body). Words that also occur in ordinary empirical
# prose ("interview protocol", "literature review" heading) score only in the
# title and the opening page.
_TYPE_CUES = {
    "protocol": [
        (r"\bprotocol\b|프로토콜|연구\s*계획서|연구\s*계획(?:안)?\b", 3, False),
        (r"\bSPIRIT\b|trial\s+registration|clinicaltrials\.gov|임상\s*시험\s*등록", 2, True),
        (r"\bwill\s+(?:be\s+)?(?:recruit|enrol|randomi[sz]|collect|conduct)|예정이다|할\s*계획이다", 1, True),
    ],
    "review": [
        (r"systematic\s+review|scoping\s+review|meta-?analysis|literature\s+review|"
         r"review\s+of\s+the\s+literature|체계적\s*(?:문헌\s*)?(?:고찰|검토)|메타\s*분석|"
         r"문헌\s*(?:고찰|검토)|동향\s*(?:분석|연구)|스코핑", 3, False),
        (r"\bPRISMA\b|search\s+strategy|검색\s*(?:식|전략)|포함\s*(?:및|·)?\s*배제\s*기준|"
         r"inclusion\s+and\s+exclusion\s+criteria|databases?\s+(?:were|was)\s+searched", 2, True),
    ],
    "conceptual": [
        (r"conceptual\s+(?:paper|article|framework|model|analysis)|theoretical\s+(?:paper|essay)|"
         r"개념적\s*(?:연구|논문|모형|틀|분석|고찰)|이론적\s*(?:고찰|논의|모형)|이론\s*(?:연구|논문)", 3, False),
        (r"\bpropositions?\b|제안\s*모형|명제|boundary\s+conditions?|경계\s*조건", 2, False),
    ],
    "methods": [
        (r"methodological\s+(?:paper|note|contribution)|scale\s+development|"
         r"new\s+(?:method|estimator|algorithm|approach)|척도\s*개발|방법론적\s*(?:연구|논의)|"
         r"새로운\s*(?:분석\s*)?(?:방법|기법|도구)\s*(?:을|를)?\s*제안", 3, False),
        (r"simulation\s+study|monte\s+carlo|시뮬레이션\s*(?:연구|결과)|타당화", 1, False),
    ],
    "commentary": [
        (r"\bcommentary\b|\beditorial\b|\bviewpoint\b|\bperspective\b|논평|시론|칼럼|단상|제언", 3, False),
    ],
}
_TYPE_RE = {t: [(re.compile(p, re.I), w, body) for p, w, body in cues] for t, cues in _TYPE_CUES.items()}
_METHOD_HEADING = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(?:materials\s+and\s+methods?|methods?|methodology|"
    r"research\s+(?:methods?|design)|data\s+and\s+methods?|연구\s*방법(?:론)?|방법(?:론)?)\s*[:.]?\s*$", re.I)
_RESULT_HEADING = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(?:results?|findings?|연구\s*결과|분석\s*결과|결과)\s*[:.]?\s*$", re.I)
_EXPLICIT_CONCEPTUAL = re.compile(
    r"\bconceptual\s+(?:paper|article|framework|model|analysis)\b|"
    r"개념적\s*(?:연구|논문|모형|틀|분석|고찰)", re.I)
_REVIEW_SUBTYPES = [
    ("meta_analysis", re.compile(r"meta-?analy|메타\s*분석", re.I)),
    ("scoping", re.compile(r"scoping|스코핑|\bPRISMA-ScR\b", re.I)),
    ("systematic", re.compile(r"systematic|체계적|\bPRISMA\b", re.I)),
]
_TYPE_MIN_SCORE = 5


def _snippet(text: str, match) -> str:
    start = max(0, match.start() - 40)
    return " ".join(text[start:match.end() + 60].split())[:140]


def detect_article_type(page_texts: Dict[int, str], designs=None, sections=None) -> Dict[str, object]:
    """Keyword scoring: title x3, opening page x2, body x1 (capped at 3 hits).

    Returns {"type", "subtype", "confidence", "evidence": [{"page","quote","cue"}]}.
    type is "unknown" when the top score is low or within 2 points of the runner-up,
    and "empirical" when method+results sections, statistics or designs outweigh the cues.
    """
    if not page_texts:
        return {"type": "unknown", "subtype": "", "confidence": 0.0, "evidence": []}
    pages = sorted(page_texts)
    title = _title_candidate(page_texts)
    lead = page_texts[pages[0]][:2500]
    scores, evidence = {}, {}
    text_sections = set()
    section_evidence = {}
    for page, text in sorted(page_texts.items()):
        for line in text.splitlines():
            clean = " ".join(line.split())
            if "method" not in text_sections and _METHOD_HEADING.match(clean):
                text_sections.add("method")
                section_evidence["method"] = (page, clean)
            if "results" not in text_sections and _RESULT_HEADING.match(clean):
                text_sections.add("results")
                section_evidence["results"] = (page, clean)
    for kind, cues in _TYPE_RE.items():
        score = 0
        for rx, weight, in_body in cues:
            match = rx.search(title) if title else None
            if match:
                score += weight * 3
                evidence.setdefault(kind, []).append(
                    {"page": pages[0], "quote": _snippet(title, match), "cue": "title"})
            match = rx.search(lead)
            if match:
                score += weight * 2
                evidence.setdefault(kind, []).append(
                    {"page": pages[0], "quote": _snippet(lead, match), "cue": "abstract"})
            hits = 0
            for page in (pages if in_body else []):
                found = rx.search(page_texts[page])
                if found:
                    hits += len(rx.findall(page_texts[page]))
                    if page != pages[0] and len(evidence.get(kind, [])) < 5:
                        evidence.setdefault(kind, []).append(
                            {"page": page, "quote": _snippet(page_texts[page], found), "cue": "body"})
            score += min(hits, 3) * weight
        scores[kind] = score
    names = {span["name"] for span in (sections or [])} | text_sections
    if scores["conceptual"] and _EXPLICIT_CONCEPTUAL.search(lead) and scores["commentary"]:
        return {"type": "conceptual", "subtype": "", "confidence": 0.85,
                "evidence": [{"page": pages[0], "quote": _snippet(lead, _EXPLICIT_CONCEPTUAL.search(lead)),
                              "cue": "abstract"}]}
    # Method and results sections are strong structural evidence for an
    # empirical paper when neither protocol nor literature-review cues exist.
    if {"method", "results"} <= names and not scores["protocol"] and not scores["review"]:
        return {"type": "empirical", "subtype": "", "confidence": 0.85,
                "evidence": [{"page": pages[0], "quote": "방법 및 결과 절 확인",
                              "cue": "structure"}]}
    empirical = (4 if {"method", "results"} <= names else 0)
    empirical += 3 if len(extract_stats(page_texts, limit=6)) >= 3 else 0
    empirical += 2 if designs else 0
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    best, top = ranked[0]
    runner = ranked[1][1]
    if top < _TYPE_MIN_SCORE or top - runner < 2 or (top <= empirical and best != "protocol"):
        if empirical >= 5:
            note = "섹션·통계 단서: " + (", ".join(sorted(names & {"method", "results"})) or "통계·설계 보고")
            return {"type": "empirical", "subtype": "",
                    "confidence": round(min(0.9, 0.4 + empirical * 0.06), 2),
                    "evidence": [{"page": pages[0], "quote": note, "cue": "structure"}]}
        return {"type": "unknown", "subtype": "", "confidence": round(min(0.4, top / 20), 2),
                "evidence": evidence.get(best, [])[:3] if top >= _TYPE_MIN_SCORE else []}
    subtype = ""
    if best == "review":
        subtype = next((name for name, rx in _REVIEW_SUBTYPES if rx.search(title + "\n" + lead)), "narrative")
    confidence = round(min(0.95, 0.5 + (top - max(runner, empirical // 2)) * 0.04), 2)
    return {"type": best, "subtype": subtype, "confidence": confidence, "evidence": evidence.get(best, [])[:4]}


def build_pre(
    paper: Paper, lit_hits=None, journal_profiles=None,
    use_profiles=True, align_check=False,
) -> Dict[str, object]:
    page_texts = paper.page_texts
    spans = detect_sections(page_texts)
    ref_pages = _reference_pages(page_texts)
    hypotheses = extract_hypotheses(page_texts)
    designs = detect_designs(page_texts)
    citations = extract_citations(page_texts, ref_pages)
    from .refcheck import check_references
    from .statcheck import check_statistics

    automatic_checks = check_statistics(page_texts) + check_references(page_texts, ref_pages)
    full_text = "\n".join(page_texts[page] for page in sorted(page_texts))
    result = {
        "version": PRE_VERSION,
        "document_id": paper.document_id,
        "page_count": paper.page_count,
        "sections": [span.as_dict() for span in spans],
        "stats": extract_stats(page_texts),
        "hypotheses": hypotheses,
        "claim_candidates": extract_claim_candidates(page_texts, ref_pages),
        "citations": citations,
        "signals": deterministic_signals(paper.chunks),
        "page_index": build_page_index(paper),
        "lit_queries": extract_lit_queries(page_texts, hypotheses),
        "lit_hits": hits_as_rows(lit_hits or []),
        "journal_rank": journal_rank_rows(journal_profiles or [], full_text, page_texts, use_profiles),
        "designs": designs,
        "report_checks": run_report_checks(page_texts, designs, ref_pages, citations),
        "automatic_checks": automatic_checks,
        "numeric_consistency_candidates": numeric_consistency_candidates(page_texts),
        "limitations": extract_limitations(page_texts),
        "article_type": detect_article_type(page_texts, designs, [span.as_dict() for span in spans]),
    }
    if align_check:
        result["align_check"] = True
    return result
