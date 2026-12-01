import json
import re
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Set


# Thresholds a finished review must clear before it is presented as
# trustworthy. Deliberately conservative: every metric below is computed
# deterministically from the report and the saved source chunks, so a miss
# means the report itself is unsupported, not that the paper is bad.
DEFAULT_QUALITY_THRESHOLDS = {
    "citation_validity": 0.95,
    "evidence_quote_support_ratio": 0.80,
    "section_completeness": 1.0,
    "evidence_paragraph_ratio": 0.50,
}

_FLAG_MESSAGES = {
    "citation_validity": "존재하지 않는 페이지를 인용한 항목이 있습니다",
    "evidence_quote_support_ratio": "원문에서 확인되지 않는 인용문이 있습니다",
    "section_completeness": "최종 보고서에 누락된 필수 섹션이 있습니다",
    "evidence_paragraph_ratio": "페이지 근거 없는 서술 문단의 비중이 높습니다",
}


def quality_flags(
    result: Mapping[str, object],
    thresholds: Optional[Mapping[str, float]] = None,
) -> List[Dict[str, object]]:
    """Turn evaluation metrics into actionable failures.

    evaluate_review previously only ever printed numbers through
    evaluate_cli, so nothing in the system reacted to a review that cited
    pages the paper does not have. The pipeline writes these flags into
    run_state.json and the report itself.
    """
    limits = dict(DEFAULT_QUALITY_THRESHOLDS)
    limits.update(thresholds or {})
    flags: List[Dict[str, object]] = []
    for metric, minimum in limits.items():
        value = result.get(metric)
        if not isinstance(value, (int, float)) or value >= minimum:
            continue
        flags.append({
            "metric": metric,
            "value": round(float(value), 4),
            "threshold": minimum,
            "message": _FLAG_MESSAGES.get(metric, "품질 임계값 미달"),
        })
    return flags


def render_quality_section(
    result: Mapping[str, object], flags: List[Dict[str, object]]
) -> str:
    lines = [
        "자동 산출 지표입니다. 논문 품질이 아니라 **이 검토 보고서 자체의 근거 충실도**를 나타냅니다.",
        "",
        "| 지표 | 값 |",
        "|---|---|",
        "| 인용 페이지 유효율 | %s |" % result.get("citation_validity"),
        "| 인용문 원문 일치율 | %s |" % result.get("evidence_quote_support_ratio"),
        "| 필수 섹션 완전성 | %s |" % result.get("section_completeness"),
        "| 근거 포함 문단 비율 | %s |" % result.get("evidence_paragraph_ratio"),
        "| 인용된 페이지 수 / 전체 | %d / %s |" % (
            len(result.get("valid_cited_pages") or []), result.get("page_count"),
        ),
    ]
    if not flags:
        lines += ["", "설정된 품질 임계값을 모두 통과했습니다."]
        return "\n".join(lines)
    lines += ["", "**사람 확인이 필요한 항목:**", ""]
    lines += [
        "- %s (%s: %s < 임계값 %s)"
        % (flag["message"], flag["metric"], flag["value"], flag["threshold"])
        for flag in flags
    ]
    invalid = result.get("invalid_cited_pages") or []
    if invalid:
        lines.append(
            "- 원고 범위를 벗어난 인용 페이지: %s"
            % ", ".join(str(page) for page in invalid)
        )
    return "\n".join(lines)


REQUIRED_SECTIONS = (
    "총평",
    "논문 전체 논지와 기여",
    "연구질문-이론-방법-결과-결론 정합성",
    "주요 강점",
    "중대 수정 사항",
    "판정",
    "검토 범위 및 한계",
)


def cited_pages(text: str) -> Set[int]:
    pages: Set[int] = set()
    pattern = re.compile(r"\[(?:pp?|쪽)\.?\s*(\d+)(?:\s*[-–]\s*(\d+))?\]", re.I)
    for match in pattern.finditer(text):
        start = int(match.group(1))
        end = int(match.group(2) or start)
        if start <= end and end - start <= 500:
            pages.update(range(start, end + 1))
    return pages


def evaluate_review(
    review_path: Path,
    manifest_path: Path,
    expert_reference: Optional[Path] = None,
) -> Dict[str, object]:
    review = review_path.read_text(encoding="utf-8")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    page_count = int(manifest["page_count"])
    pages = cited_pages(review)
    invalid = sorted(page for page in pages if page < 1 or page > page_count)
    valid = sorted(page for page in pages if 1 <= page <= page_count)
    headings = {
        line.lstrip("#").strip()
        for line in review.splitlines()
        if line.strip().startswith("#")
    }
    missing_sections = [
        section for section in REQUIRED_SECTIONS
        if not any(section in heading for heading in headings)
    ]
    citation_mentions = len(re.findall(r"\[(?:pp?|쪽)\.", review, re.I))
    paragraphs = [
        paragraph for paragraph in re.split(r"\n\s*\n", review)
        if len(paragraph.strip()) >= 40
    ]
    cited_paragraphs = sum(
        1 for paragraph in paragraphs if cited_pages(paragraph)
    )
    chunks_dir = review_path.parent / "chunks"
    source_text = ""
    if chunks_dir.exists():
        source_text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in sorted(chunks_dir.glob("*.txt"))
        )
    normalized_source = " ".join(source_text.casefold().split())
    evidence_quotes = re.findall(r"[“\"]([^”\"\n]{8,300})[”\"]", review)
    supported_quotes = sum(
        1 for quote in evidence_quotes
        if " ".join(quote.casefold().split()) in normalized_source
    )
    result: Dict[str, object] = {
        "document_id": manifest["document_id"],
        "page_count": page_count,
        "valid_cited_pages": valid,
        "invalid_cited_pages": invalid,
        "citation_validity": (
            round(len(valid) / max(len(valid) + len(invalid), 1), 4)
        ),
        "page_coverage": round(len(valid) / max(page_count, 1), 4),
        "citation_mentions": citation_mentions,
        "evidence_paragraph_ratio": round(
            cited_paragraphs / max(len(paragraphs), 1), 4
        ),
        "missing_sections": missing_sections,
        "section_completeness": round(
            (len(REQUIRED_SECTIONS) - len(missing_sections))
            / len(REQUIRED_SECTIONS),
            4,
        ),
        "evidence_quote_count": len(evidence_quotes),
        "evidence_quote_support_ratio": round(
            supported_quotes / max(len(evidence_quotes), 1), 4
        ),
    }
    if expert_reference:
        reference = json.loads(expert_reference.read_text(encoding="utf-8"))
        issues: List[Dict[str, object]] = reference.get("issues", [])
        matched = []
        lowered = review.lower()
        for issue in issues:
            keywords = [str(value).lower() for value in issue.get("keywords", [])]
            matched.append(bool(keywords) and any(word in lowered for word in keywords))
        result["expert_issue_count"] = len(issues)
        result["expert_issue_recall"] = round(sum(matched) / max(len(matched), 1), 4)
        result["matched_expert_issues"] = sum(matched)
    return result
