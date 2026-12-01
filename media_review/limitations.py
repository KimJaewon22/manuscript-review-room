"""Page-cited extraction and reporting for manuscript limitations."""

import re
from typing import Dict, Iterable, List, Mapping, Optional

from .sections import _heading_section


LIMITATION_HEADING = re.compile(
    r"^\s*(?:(?:\d+(?:\.\d+)*|[IVXLC]+)[.)]?\s*)?"
    r"(?:(?:conclusion.*limitations?|limitations?.*conclusion)|"
    r"limitations?(?:\s+and\s+(?:future\s+(?:research|directions?|work)))?|"
    r"study\s+limitations?|limitations\s+of\s+the\s+study|research\s+limitations?|"
    r"결론\s*(?:및|과)\s*한계|연구의?\s*한계(?:점)?(?:\s*및\s*제언)?|한계\s*및\s*제언|한계점|제한점)\s*:?[.]?\s*$",
    re.IGNORECASE,
)
LIMITATION_CUE = re.compile(
    r"\blimitations?\b|\blimited\b|future\s+(?:research|stud(?:y|ies))|"
    r"follow.?up|caution|cautious|\bconstrain(?:t|ed|ts)?\b|\uD55C\uACC4|\uC81C\uD55C\uC810|\uD55C\uACC4\uC810|\uC81C\uC57D|\uC8FC\uC758|\uD6C4\uC18D|\uCD94\uD6C4|\uD5A5\uD6C4|\uCD94\uAC00 \uC5F0\uAD6C|\uD45C\uD604\uC774 \uC81C\uD55C",
    re.IGNORECASE,
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?。！？])\s+|\n+")
_SPACE = re.compile(r"\s+")

_DURATION = {"1일 이내", "1주 이내", "1개월 이내", "1개월 이상"}
_NEEDS = {"data_reanalysis", "additional_collection", "literature", "scope_adjustment", "method_detail"}
_NEED_LABELS = {
    "data_reanalysis": "데이터 재분석",
    "additional_collection": "추가 자료 수집",
    "literature": "문헌 보강",
    "scope_adjustment": "표현·범위 조정",
    "method_detail": "방법 상세화",
}


def extract_limitations(page_texts: Mapping[int, str], limit: int = 30) -> List[dict]:
    """Extract limitation statements from explicit sections and conclusion paragraphs.

    Each item keeps its source page so a downstream review can refer to the
    manuscript's own admission instead of repeating it as a new finding.
    """
    candidates = []
    in_limitations = False
    current_section = "unknown"
    seen = set()

    def append_paragraph(page: int, lines: List[str], source: str) -> None:
        if len(candidates) >= limit:
            return
        text = _SPACE.sub(" ", " ".join(line.strip() for line in lines)).strip()
        text = re.sub(r"(?<=[A-Za-z])\s+-\s+(?=[a-z])", "", text)
        if not text:
            return
        sentences = [part.strip() for part in _SENTENCE_SPLIT.split(text) if part.strip()]
        if not sentences:
            sentences = [text]
        for sentence in sentences:
            if source == "conclusion" and not LIMITATION_CUE.search(sentence):
                continue
            value = sentence[:700]
            key = _SPACE.sub(" ", value).casefold()
            if key in seen:
                continue
            seen.add(key)
            candidates.append({"id": "L%d" % (len(candidates) + 1),
                               "page": page, "text": value, "source": source})
            if len(candidates) >= limit:
                return

    for page in sorted(page_texts):
        paragraph = []
        paragraph_source = ""
        for raw_line in str(page_texts[page] or "").splitlines():
            line = raw_line.strip()
            if not line:
                append_paragraph(page, paragraph, paragraph_source)
                paragraph, paragraph_source = [], ""
                continue
            if LIMITATION_HEADING.match(line):
                append_paragraph(page, paragraph, paragraph_source)
                paragraph, paragraph_source = [], ""
                in_limitations = True
                current_section = "limitations"
                continue
            section = (_heading_section(line) if len(line) <= 60 and not line.endswith((".", "!", "?", "。")) else "")
            if section:
                append_paragraph(page, paragraph, paragraph_source)
                paragraph, paragraph_source = [], ""
                current_section = section
                in_limitations = False
                continue
            source = "limitations_section" if in_limitations else (
                "conclusion" if current_section == "conclusion" else "")
            if source:
                if paragraph_source and paragraph_source != source:
                    append_paragraph(page, paragraph, paragraph_source)
                    paragraph = []
                paragraph_source = source
                paragraph.append(line)
        append_paragraph(page, paragraph, paragraph_source)
        if len(candidates) >= limit:
            break
    return candidates


def _fallback_assessment(item: Mapping[str, object]) -> dict:
    text = str(item.get("text", "")).casefold()
    if re.search(r"future research|future study|follow.?up|longitudinal|추후 연구|후속 연구|추가 표본|추가 자료 수집|장기 추적", text):
        return {"classification": "follow_up", "estimated_duration": None,
                "basis": "새 자료나 추적 조사가 필요해 현재 원고 자료만으로 해결하기 어렵습니다.",
                "needs": ["additional_collection"]}
    if re.search(r"re.?analys|raw data|re.?run|재분석|추가 분석|다시 분석", text):
        return {"classification": "now", "estimated_duration": "1개월 이내",
                "basis": "기존 자료를 재분석해 결과를 보완할 수 있습니다.",
                "needs": ["data_reanalysis"]}
    if re.search(r"literature|citation|prior studies|문헌|선행연구|인용", text):
        return {"classification": "now", "estimated_duration": "1주 이내",
                "basis": "기존 원고의 문헌 검토를 보강해 대응할 수 있습니다.",
                "needs": ["literature"]}
    return {"classification": "now", "estimated_duration": "1일 이내",
            "basis": "현재 결과의 표현과 해석 범위를 조정해 원고에 반영할 수 있습니다.",
            "needs": ["scope_adjustment"]}


def normalize_assessments(items: Iterable[Mapping[str, object]],
                          proposed: Optional[Iterable[Mapping[str, object]]] = None,
                          failure_reason: Optional[str] = None) -> List[dict]:
    """Validate model labels; never invent classifications after a failed call."""
    items = list(items or [])
    supplied = {str(row.get("id", "")): row for row in (proposed or [])
                if isinstance(row, Mapping)}
    result = []
    for item in items:
        row = supplied.get(str(item.get("id", "")), {})
        classification = row.get("classification")
        duration = row.get("estimated_duration")
        needs = row.get("needs")
        basis = str(row.get("basis", "")).strip()
        valid = (classification in {"now", "follow_up"}
                 and (classification != "now" or duration in _DURATION)
                 and (classification != "follow_up" or duration in (None, "", "?? ??"))
                 and isinstance(needs, list) and bool(needs)
                 and all(value in _NEEDS for value in needs)
                 and bool(basis) and len(basis) <= 180)
        if valid:
            assessment = {"classification": classification,
                          "estimated_duration": duration if classification == "now" else None,
                          "basis": basis, "needs": list(dict.fromkeys(needs))}
        elif failure_reason:
            assessment = {"classification": "unclassified", "estimated_duration": None,
                          "basis": failure_reason, "needs": []}
        else:
            assessment = _fallback_assessment(item)
        result.append({"id": item["id"], **assessment})
    return result


def render_limitations(items: Iterable[Mapping[str, object]],
                       assessments: Iterable[Mapping[str, object]]) -> str:
    items = list(items or [])
    assessed = {row.get("id"): row for row in assessments or []}
    lines = ["# \uD55C\uACC4 \uD56D\uBAA9 \uC810\uAC80", ""]
    if not items:
        return "\n".join(lines + ["\uC6D0\uACE0\uC5D0\uC11C \uBCC4\uB3C4 \uD55C\uACC4 \uD56D\uBAA9\uC744 \uCC3E\uC9C0 \uBABB\uD588\uC2B5\uB2C8\uB2E4."])
    for item in items:
        row = assessed.get(item.get("id"), {})
        ref = "[p.%s]" % item.get("page", "?")
        lines.append("- **%s %s** %s" % (item["id"], ref, item.get("text", "")))
        if row.get("classification") == "unclassified":
            lines.append("  - \uBD84\uB958 \uC2E4\uD328(\uBBF8\uD310\uC815)")
            lines.append("  - \uADFC\uAC70: %s" % row.get("basis", "\uBD84\uB958 \uC0AC\uC720\uB97C \uD655\uC778\uD574\uC8FC\uC138\uC694."))
            continue
        if row.get("classification") == "follow_up":
            lines.append("  - \uBD84\uB958: \uD6C4\uC18D \uC5F0\uAD6C\uB85C")
        else:
            lines.append("  - \uBD84\uB958: \uC9C0\uAE08 \uD574\uACB0 \uAC00\uB2A5; \uC608\uC0C1 \uC18C\uC694 \uAE30\uAC04(\uCD94\uC815): %s" %
                         row.get("estimated_duration", "\uBBF8\uC815"))
        labels = [_NEED_LABELS[value] for value in row.get("needs", []) if value in _NEED_LABELS]
        lines.append("  - \uD544\uC694\uD55C \uAC83: %s" % (", ".join(labels) or "\uBBF8\uC815"))
        lines.append("  - \uADFC\uAC70: %s" % row.get("basis", ""))
    return "\n".join(lines)
