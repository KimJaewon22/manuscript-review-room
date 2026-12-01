"""Reviewers A, B and C (v2 stage 3): the five specialists, novelty and the
literature synthesis folded into two or three independent calls.

- A '이론·신규성 심사위원': argument, theory and novelty against `lit_hits`.
  The only lens allowed to criticise overclaiming or causal wording.
- B '방법론·통계 심사위원': numeric cross-checks against `stats` (S*),
  judgments on `report_checks` (R*), experiment/content-analysis checks
  regardless of field. Statistical findings must cite an S* id.
- C '미디어 분야 심사위원': generalisation (Korean context, transfer of
  Western theory/scales) and the rubric questions of at most two fields.
  Absorbed into A in fast mode, so fast keeps the two review calls that
  disagreement detection needs.

Every observation carries a `lens` that is one of the legacy specialist
agent ids; the pipeline turns each lens into its own ReviewArtifact so
`observations.json`, `specialists/<id>.md` and the result schema keep
their `agent_id` values. The local profile reads deterministically chosen
pages only (sections per reviewer); balanced/precise may split them into
a capped number of chunk calls. One JSON repair per reviewer at most.
"""

import json
import re
from dataclasses import replace
from typing import Dict, List, Optional, Sequence, Tuple

from ..budget import CallBudgetExceeded, ModelCallFailed
from ..knowledge.prompt_context import reviewer_context
from ..fields import FIELDS, FIELD_PITFALLS, FIELD_QUESTIONS, normalize_fields
from ..llm import LocalOllama
from ..llm import current_response_metadata
from ..models import Observation, Paper, ReviewArtifact
from ..dedup import dedup_rows
from ..observations import (
    classify_validation_error, merge_observations, render_observations,
    observation_has_chinese, rematch_evidence_quote,
    validate_observations,
)
from ..preprocess import STAT_PATTERNS
from ..report_checks import sufficiency_questions
from ..trace import capture_attempt, input_candidates
from ..concern_checklist import concern_block
from ..prompts import (
    BASE_SYSTEM, REVIEWER_PROMPT, REVIEWER_PROMPT_V3, REVIEWER_REQUEST_CHECKLIST,
    REVIEWER_REQUEST_CHECKLIST_V3,
    REVIEWER_PRIORITY_ARGUMENT, REVIEWER_PRIORITY_THEORY, REVIEWER_PRIORITY_B,
    REVIEWER_COVERAGE_SWEEPS,
    REFEREE_B_ABSENCE_RULE, REFEREE_B_OWNERSHIP_ABSENCE, REFEREE_BASE_SYSTEM,
    REFEREE_LENS_FOCUS, REFEREE_OMISSION_RULES, REFEREE_OWNERSHIP,
    referee_request_checklist, referee_reviewer_template,
)
from .reader_agent import (
    MAP_KEYS, MAP_LABELS, _PAGE_MARK, _clip, _clip_distributed, _json_object,
    _page_sections, known_ids,
)


LENS_FOCUS = {
    "argument": "논증: 연구문제→이론→가설→분석→결과→결론의 연결, 결론이 결과 범위를 넘는 "
                "과장, 상관 결과의 인과화. 과장·인과화 판단을 담당하며 다른 관점에서 전달된 설계 근거도 검토한다.",
    "theory": "이론·신규성: 개념 정의와 구별, 이론의 적용 범위, 이론에서 가설이 도출되는 "
              "논리, 결과가 실제 이론적 기여로 이어지는지, <선행연구>와 비교한 새로움.",
    "methods": "방법: 설계 식별, 표본·측정·신뢰도·타당도·분석 가정, 보고 점검표(R*)의 "
               "부재·확인 필요 항목 판단, 실험(조작·주의 점검, 무작위 배정)과 내용분석"
               "(코더 간 신뢰도, 코딩 범주) 점검은 분야와 무관하게 여기서 한다.",
    "evidence": "근거: 초록·방법·결과·표·결론 사이 표본수·계수·부호·p값·효과크기 대조, "
                "비유의 결과 누락, 사전 가설과 사후 해석 혼동. 통계 지적은 refs에 S* 필수이며, 분석집합 수 대조는 NC* 근거도 허용한다.",
    "industry": "분야: 한국 맥락 일반화(표본 지역·플랫폼·시기), 서구 이론·척도를 한국에 옮길 "
                "때의 타당성, 아래 분야 루브릭 질문, 실무·정책 함의가 원고 근거에서 "
                "도출되는지. 외부 산업 사실을 추측하지 않는다.",
}

REVIEWERS = {
    "A": {
        "title": "이론·신규성 심사위원", "lenses": ("argument", "theory"),
        "sections": ("abstract", "introduction", "literature_review", "theory",
                     "discussion", "conclusion"),
        "ownership": "제목·초록의 정확성과 본문 일치, 글 구성·논증 흐름, 용어 정의·일관성을 명시적으로 담당한다. argument/theory lens로 대상과 수정 요구를 기록한다.",
    },
    "B": {
        "title": "방법론·통계 심사위원", "lenses": ("methods", "evidence"),
        "sections": ("method", "results", "appendix"),
        "ownership": "설계에서 발견한 과장·인과 해석 문제도 근거와 함께 보존한다. 결론 표현 판단은 A 전달 대기로 표시되며 추가 호출 없이 편집 감수에도 전달된다. "
                     "연구윤리(동의·IRB, 플랫폼 자료 윤리, YouTube·소셜 자료 제작자 동의)와 데이터·코드 공개/접근 조건을 methods lens로 담당한다. 공개 자료라는 이유만으로 동의를 면제하지도, 무조건 요구하지도 말고 원고의 근거·면제 사유를 검토한다. "
                     "원문 인용으로 확인된 중대한 윤리 결함은 major다. 근거가 불충분하면 verify, 단순 미보고는 기존 R* 부재 규칙을 따른다.",
    },
    "C": {
        "title": "미디어 분야 심사위원", "lenses": ("industry",),
        "sections": ("abstract", "method", "discussion", "conclusion"),
        "ownership": "다른 관점의 문제가 발견돼도 삭제하지 말고 원문 근거와 함께 전달한다.",
    },
}
# Local per-reviewer chunk-call caps (architecture_v2 section 4, local
# column): balanced reads B's sections in <=3 chunks, precise A and B in <=4.
CHUNK_CAPS = {
    "fast": {"A": 1, "B": 1, "C": 1},
    "balanced": {"A": 1, "B": 3, "C": 1},
    "precise": {"A": 4, "B": 4, "C": 1},
}
LOCAL_CHUNK_CHARS = 4500
LOCAL_REF_LIMIT = 1500
FULL_REF_LIMIT = 8000
NOVELTY_RELATIONS = {"similar", "extends", "differs", "contradicts"}
NOVELTY_LABELS = {"similar": "유사", "extends": "확장", "differs": "차별",
                  "contradicts": "상충"}
# Overclaim/causal criticism belongs to A only (structure_review_media 4.3).
OWNERSHIP_A_ONLY = re.compile(r"과장|과대\s*(?:해석|주장|일반화)|인과\s*(?:적\s*)?(?:해석|표현|서술|주장)|인과화")
_STAT_HINT = [pattern for _kind, pattern in STAT_PATTERNS]


def reviewer_keys(mode: str) -> Tuple[str, ...]:
    return ("A", "B") if mode == "fast" else ("A", "B", "C")


def select_pages(paper: Paper, pre: Dict[str, object], sections: Sequence[str]) -> List[int]:
    """Pages of the reviewer's sections; every non-reference page when the
    manuscript has no recognisable headings for them."""
    page_section = _page_sections(pre)
    pages = [page for page in sorted(paper.page_texts) if page_section.get(page) in sections]
    if "abstract" in sections and paper.page_texts:
        # The title page carries the title and usually the abstract; keep it
        # even when its heading was not recognised.
        first = min(paper.page_texts)
        if page_section.get(first) != "references":
            pages = sorted(set(pages) | {first})
    if "appendix" in sections:
        # Supplementary tables/figures are sometimes placed after the
        # references and inherit that section label. Include their page only,
        # without pulling the bibliography into the reviewer input.
        for page in sorted(paper.page_texts):
            if page_section.get(page) != "references":
                continue
            if re.search(r"(?im)^\s*(?:table|figure|fig\.)\s+[A-Z]?\d+\s*[:.]",
                         paper.page_texts[page]):
                pages.append(page)
        pages = sorted(set(pages))
    if pages:
        return pages
    return [page for page in sorted(paper.page_texts)
            if page_section.get(page) != "references"]


_B_OUTCOME_PAGE = re.compile(
    r"\b(?:primary|secondary)\s+(?:outcomes?|endpoints?|measures?)\b|"
    r"\bprimary\s+and\s+secondary\s+(?:outcomes?|endpoints?)\b|"
    r"outcome\s+definitions?|1차\s*(?:및|·|/)?\s*2차\s*(?:결과|결과변수|평가변수)|"
    r"(?:1차|2차)\s*(?:결과|결과변수|평가변수)", re.I)
_B_QUALITATIVE_PAGE = re.compile(
    r"\b(?:qualitative|open[- ]?cod(?:e|ing)|thematic\s+analysis|"
    r"coding\s+(?:process|procedure|scheme)|inter[- ]coder)\b|"
    r"질적|개방\s*코딩|코딩\s*(?:절차|과정|체계)|주제\s*분석|내용\s*분석", re.I)


def reviewer_b_priority_pages(paper: Paper, pre: Dict[str, object]) -> List[int]:
    """Method/result support pages that should survive local prompt compression."""
    page_section = _page_sections(pre)
    ranked = []
    for page, text in sorted(paper.page_texts.items()):
        if page_section.get(page) == "references":
            continue
        value = " ".join(text.split())
        score = int(bool(_B_OUTCOME_PAGE.search(value))) + int(bool(_B_QUALITATIVE_PAGE.search(value)))
        if score:
            ranked.append((score, page))
    return [page for score, page in sorted(ranked, key=lambda row: (-row[0], row[1]))]


def _reviewer_b_priority_excerpt(source: str) -> str:
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+|\n+", source.strip())
                 if part.strip()]
    selected = [sentence for sentence in sentences
                if _B_OUTCOME_PAGE.search(sentence) or _B_QUALITATIVE_PAGE.search(sentence)]
    return "\n".join(selected or sentences[:2])


def reviewer_b_bounded_input(paper: Paper, pages: Sequence[int], priority: Sequence[int],
                             max_chars: int) -> Tuple[List[int], str, List[Dict[str, object]]]:
    """Build one bounded B input, retaining exact priority sentences first."""
    kept, parts, cuts = [], [], []
    used = 0
    priority_set = set(priority)
    full_size = sum(len(_PAGE_MARK % page) + len(paper.page_texts.get(page, "").strip()) for page in pages) + max(0, len(pages) - 1)
    compress_priority = full_size > max_chars
    ordered = [page for page in priority if page in pages]
    ordered += [page for page in pages if page not in priority_set]
    for page in ordered:
        source = paper.page_texts.get(page, "").strip()
        marker = _PAGE_MARK % page
        if not source:
            continue
        if page in priority_set and compress_priority:
            body = _reviewer_b_priority_excerpt(source)
        else:
            body = source
        block = marker + body
        remaining = max_chars - used - len(parts)
        if remaining <= len(marker):
            cuts.append({"pages": [page], "kept_chars": 0, "total_chars": len(block),
                         "status": "input_limit"})
            continue
        if len(block) > remaining:
            if page in priority_set:
                # Never cut a source sentence: retain only complete exact excerpts.
                selected = []
                for sentence in body.split("\n"):
                    candidate = "\n".join(selected + [sentence])
                    if len(marker) + len(candidate) > remaining:
                        break
                    selected.append(sentence)
                body = "\n".join(selected)
                block = marker + body
            else:
                block = marker + body[:remaining - len(marker)]
            cuts.append({"pages": [page], "kept_chars": len(block) - len(marker),
                         "total_chars": len(marker) + len(source), "status": "truncated"})
        if len(block) <= len(marker):
            continue
        parts.append(block)
        kept.append(page)
        used += len(block)
        if used >= max_chars:
            break
    return kept, "\n".join(parts), cuts


# Opt-in full_input: reviewer A's lenses can read different sections (input
# composition, not prompt wording); the union equals A plus C's sections.
LENS_SECTIONS = {
    "argument": ("abstract", "introduction", "discussion", "conclusion"),
    "theory": ("abstract", "introduction", "literature_review", "theory", "discussion"),
    "industry": ("abstract", "method", "discussion", "conclusion"),
}


def reviewer_b_full_chunks(
    paper: Paper, pages: Sequence[int], max_chars: int, max_chunks: int,
) -> Tuple[List[Tuple[List[int], str]], List[Dict[str, object]]]:
    """Whole pages in page order, packed into <=max_chars inputs.

    ``max_chunks`` is the baseline call allowance. Expand it as needed rather
    than omit manuscript pages. A single page longer than max_chars is cut
    and recorded.
    """
    groups: List[List[Tuple[int, str]]] = [[]]
    cuts: List[Dict[str, object]] = []
    used = 0
    for page in sorted(set(pages)):
        source = paper.page_texts.get(page, "").strip()
        if not source:
            continue
        block = _PAGE_MARK % page + source
        if len(block) > max_chars:
            marker = _PAGE_MARK % page
            cuts.append({"pages": [page], "kept_chars": max_chars - len(marker),
                         "total_chars": len(block), "status": "truncated"})
            block = block[:max_chars]
        if groups[-1] and used + len(block) + 1 > max_chars:
            groups.append([])
            used = 0
        groups[-1].append((page, block))
        used += len(block) + 1
    groups = [group for group in groups if group]
    # Keep all non-reference pages visible to at least one reviewer. The
    # configured cap is a normal-case allowance, not a silent coverage limit.
    effective_cap = max(max_chunks, len(groups))
    chunks = [([page for page, _ in group], "\n".join(block for _, block in group))
              for group in groups[:effective_cap]]
    return chunks, cuts


def input_coverage(paper: Paper, pre: Dict[str, object],
                   rows: Sequence[Dict[str, object]]) -> Dict[str, object]:
    """Pages each reviewer saw, and non-reference pages no reviewer saw."""
    page_section = _page_sections(pre)
    expected = [page for page in sorted(paper.page_texts)
                if page_section.get(page) != "references"
                and paper.page_texts[page].strip()]
    by_reviewer: Dict[str, set] = {}
    for row in rows:
        by_reviewer.setdefault(str(row.get("reviewer", "")), set()).update(row.get("pages", []))
    covered = set().union(*by_reviewer.values()) if by_reviewer else set()
    return {"reviewer_pages": {key: sorted(value) for key, value in by_reviewer.items()},
            "expected_pages": expected,
            "missing_pages": [page for page in expected if page not in covered]}


def chunk_pages(
    paper: Paper, pages: Sequence[int], budget: int, cap: int,
    preserve_all_pages: bool = False,
) -> Tuple[List[Tuple[List[int], str]], List[Dict[str, object]]]:
    """Greedy page packing into <=cap chunks of <=budget chars.

    Returns ([(pages, text)], cuts); a page cut short or left out because
    the cap ran out is listed in `cuts` so nothing unseen is hidden.
    """
    rows = [(page, " ".join(paper.page_texts[page].split())) for page in pages]
    groups: List[List[Tuple[int, str]]] = [[]]
    used = 0
    for page, text in rows:
        size = len(_PAGE_MARK % page) + len(text) + 1
        if groups[-1] and used + size > budget:
            groups.append([])
            used = 0
        groups[-1].append((page, text))
        used += size
    groups = [group for group in groups if group]
    cuts: List[Dict[str, object]] = []
    if len(groups) > cap:
        # The last chunk takes whatever still fits; the rest is reported.
        tail = [row for group in groups[cap - 1:] for row in group]
        groups = groups[:cap - 1] + [tail]
    chunks = []
    for group in groups:
        full = "\n".join(_PAGE_MARK % page + text for page, text in group)
        text = (full if len(full) <= budget else
                _clip_distributed(group, budget, "balanced") if preserve_all_pages
                else _clip(group, budget, "head"))
        if text != full:
            seen = set(int(value) for value in re.findall(r"\[p\.(\d+)\]", text))
            cuts.append({"pages": [page for page, _ in group if page not in seen]
                         or [group[-1][0]], "kept_chars": len(text),
                         "total_chars": len(full), "status": "truncated"})
            chunks.append(([page for page, _ in group if page in seen], text))
        else:
            chunks.append(([page for page, _ in group], text))
    return chunks, cuts


def _map_text(reading: Dict[str, object]) -> str:
    paper_map = reading.get("map", {})
    lines = ["- %s: %s" % (MAP_LABELS[key], paper_map.get(key) or "확인 불가")
             for key in MAP_KEYS]
    if reading.get("summary"):
        lines.append("- 요약: %s" % reading["summary"])
    return "\n".join(lines)


def _limited(lines: Sequence[str], limit: int) -> str:
    kept, used = [], 0
    for line in lines:
        if used + len(line) + 1 > limit:
            kept.append("(이하 %d개 생략)" % (len(lines) - len(kept)))
            break
        kept.append(line)
        used += len(line) + 1
    return "\n".join(kept) or "(없음)"


def _ref_lines(key: str, pre: Dict[str, object], reading: Dict[str, object]) -> List[str]:
    claims = ["%s %s [p.%s] (근거: %s)" % (
        row["id"], row["text"], ",".join(str(page) for page in row["pages"]),
        ", ".join(row["support"])) for row in reading.get("claims", [])]
    hypotheses = ["%s [p.%d] %s" % (row["id"], row["page"], row["text"])
                  for row in pre.get("hypotheses", [])]
    if key == "B":
        stats = ["%s [p.%d] %s: %s" % (row["id"], row["page"], row["kind"], row["text"])
                 for row in pre.get("stats", [])]
        checks = ["%s %s: %s%s" % (
            row["id"], row["label"], row["status"],
            " [p.%s]" % ",".join(str(page) for page in row["pages"])
            if row.get("pages") else "") for row in pre.get("report_checks", [])]
        counts = ["%s count candidate [p.%s]: %s" % (row["id"],
                  ",".join(map(str, row.get("pages", []))), row.get("unit", "count"))
                  for row in pre.get("numeric_consistency_candidates", [])]
        return counts + checks + stats + hypotheses
    return claims + hypotheses


_HYPOTHESIS_ID = re.compile(r"(?<![A-Za-z0-9])H\d{1,2}[a-z]?(?![A-Za-z0-9])", re.I)
_P_VALUE = re.compile(r"\bp\s*(<=|>=|<|>|=|≤|≥)\s*(0?\.\d+|\d+)", re.I)
_SUPPORT_CUE = re.compile(r"부분\s*지지|지지|채택|supported|support", re.I)
_REJECT_CUE = re.compile(r"기각|지지되지|미지지|rejected|not\s+supported", re.I)


def _p_significance(text: str):
    match = _P_VALUE.search(text)
    if not match:
        return None
    operator, raw_value = match.groups()
    value = float(raw_value)
    if operator in {"<", "<=", "≤"}:
        return value <= 0.05
    if operator in {">", ">=", "≥"}:
        return False if value >= 0.05 else None
    return value <= 0.05


def _support_statement(hypothesis_id: str, page_text: str) -> str:
    sentences = [" ".join(part.split()) for part in
                 re.split(r"(?<=[.!?])\s+|\n+", page_text) if part.strip()]
    relevant = [sentence for sentence in sentences
                if re.search(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(hypothesis_id), sentence, re.I)]
    return next((sentence for sentence in relevant
                 if _SUPPORT_CUE.search(sentence) or _REJECT_CUE.search(sentence)), "")


def _hypothesis_decision(hypothesis_id: str, statement: str) -> str:
    match = re.search(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(hypothesis_id), statement, re.I)
    if not match:
        return ""
    cues = [(item.start(), "reject" if _REJECT_CUE.match(item.group(0)) else
             "partial" if item.group(0).casefold().startswith("부분") else "support")
            for item in re.finditer(r"부분\s*지지|지지되지|미지지|지지|채택|기각|supported|support|rejected|not\s+supported",
                                    statement, re.I)]
    if not cues:
        return ""
    decision = min(cues, key=lambda item: abs(item[0] - match.end()))[1]
    if decision in {"support", "partial"} and re.search(
            r"(?:않|못|안|미)\s*$", statement[max(0, match.end()):cues[0][0]]):
        return "reject"
    return decision


def _hypothesis_stat_rows(pre: Dict[str, object], reading: Dict[str, object], text: str):
    """Build H-S review candidates; ordinal links are never final judgments."""
    hypotheses = {str(row.get("id", "")).upper(): row
                  for row in pre.get("hypotheses", [])
                  if re.fullmatch(r"H\d{1,2}[A-Z]?", str(row.get("id", "")).upper())}
    stats = [row for row in pre.get("stats", []) if row.get("kind") == "p"]
    pages = {}
    matches = list(re.finditer(r"\[p\.(\d+)\]\s*\n", text))
    for index, marker in enumerate(matches):
        page = int(marker.group(1))
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        pages[page] = text[marker.end():end]
    stat_ids = {str(row["id"]): row for row in stats}
    pairs = {}
    for claim in reading.get("claims", []):
        support = [str(item).upper() for item in claim.get("support", [])]
        for h_id in (item for item in support if item in hypotheses):
            for s_id in (item for item in support if item in stat_ids):
                pairs[(h_id, s_id)] = str(claim.get("text", ""))

    for page, page_text in pages.items():
        page_stats = [row for row in stats if int(row.get("page", -1)) == page]
        mentions = list(dict.fromkeys(
            match.group(0).upper() for match in _HYPOTHESIS_ID.finditer(page_text)
            if match.group(0).upper() in hypotheses))
        if not page_stats or not mentions:
            continue
        sentences = [" ".join(part.split()) for part in
                     re.split(r"(?<=[.!?])\s+|\n+", page_text) if part.strip()]
        for sentence in sentences:
            sentence_hs = [match.group(0).upper() for match in _HYPOTHESIS_ID.finditer(sentence)
                           if match.group(0).upper() in hypotheses]
            if not sentence_hs:
                continue
            for stat in page_stats:
                value_match = _P_VALUE.search(str(stat.get("text", "")))
                if value_match and value_match.group(0).casefold() in sentence.casefold():
                    for h_id in sentence_hs:
                        pairs.setdefault((h_id, str(stat["id"])), sentence)
        if len(mentions) == len(page_stats):
            for h_id, stat in zip(mentions, page_stats):
                pairs.setdefault((h_id, str(stat["id"])),
                                 _support_statement(h_id, page_text))

    rows = []
    for (h_id, s_id), statement in sorted(
            pairs.items(), key=lambda item: (int(re.search(r"\d+", item[0][0]).group()),
                                             int(re.search(r"\d+", item[0][1]).group()))):
        stat = stat_ids.get(s_id)
        if not stat:
            continue
        significant = _p_significance(str(stat.get("text", "")))
        decision = _hypothesis_decision(h_id, statement)
        rows.append({
            "hypothesis_id": h_id, "stat_id": s_id,
            "p_value": str(stat.get("text", "")), "significant": significant,
            "support_statement": statement, "decision": decision,
            "inconsistency_candidate": significant is False and decision in {"support", "partial"},
        })
    return rows


def _candidate_checks_block(pre: Dict[str, object], key: str) -> str:
    lines = ["<확인 후보: 자동 확정 아님>"]
    if key == "B":
        lines.extend("- %s %s: 원고에서 확인되지 않음" % (row["id"], row["label"])
                     for row in pre.get("report_checks", [])
                     if row.get("status") == "absent")
    elif key == "A":
        lines.extend("- 본문 인용 %s (%s), [p.%s]: 참고문헌 대응을 찾지 못함" % (
            row.get("author", ""), row.get("year", ""), row.get("page", "?"))
            for row in pre.get("citations", [])
            if row.get("in_references") is False)
    if len(lines) == 1:
        lines.append("- 후보 없음")
    lines.append("원문을 다시 확인하고 관찰 검증을 통과해야 지적으로 남긴다.")
    return "\n".join(lines)


def _numeric_consistency_block(pre: Dict[str, object]) -> str:
    rows = pre.get("numeric_consistency_candidates", [])
    lines = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        def values(name):
            return ", ".join("%s (p.%s)" % (item.get("value"), item.get("page"))
                             for item in row.get(name, []) if isinstance(item, dict))
        lines.append("%s candidate: %s; main text %s; table/figure/appendix %s; pages %s. "
                     "Check the source before calling this an error." % (
                         row.get("id", "NC"), row.get("unit", "count"),
                         values("main_text"), values("table_figure_appendix"),
                         ", ".join(map(str, row.get("pages", [])))))
        for item in row.get("evidence", []):
            lines.append("  %s [p.%s] %s; set=%s condition=%s scope=%s; quote=%s" % (
                row["id"], item["page"], item["value"], item.get("analysis_set", "unspecified"),
                item.get("condition", "unspecified"), item.get("count_scope", "unknown"), item["quote"]))
    return "\n".join(lines) or "(no deterministic count discrepancy candidates)"


def _hs_table_block(pre: Dict[str, object], reading: Dict[str, object], text: str) -> str:
    rows = _hypothesis_stat_rows(pre, reading, text)
    lines = ["<H-S \ud310\uc815\ud45c: \ucf54\ub4dc \uc0dd\uc131 \ud655\uc778 \ud6c4\ubcf4>"]
    for row in rows:
        significance = ("\uc720\uc758" if row["significant"] is True else
                        "\ube44\uc720\uc758" if row["significant"] is False else
                        "\ud310\uc815 \ubd88\uac00")
        statement = row["support_statement"] or "\uc9c0\uc9c0 \ud310\ub2e8 \ubb38\uad6c \ucd94\ucd9c \uc548 \ub428"
        flag = ("; \ube44\uc720\uc758\uc778\ub370 \uc9c0\uc9c0/\ubd80\ubd84 \uc9c0\uc9c0 \ubb38\uad6c\uac00 \uc788\uc5b4 \ud655\uc778 \ud544\uc694"
                if row["inconsistency_candidate"] else "")
        lines.append("- %s \u2194 %s (%s, %s): %s%s" % (
            row["hypothesis_id"], row["stat_id"], row["p_value"],
            significance, statement, flag))
    if len(lines) == 1:
        lines.append("- \ud574\ub2f9 \uc785\ub825 \uad6c\uac04\uc5d0\uc11c \uba85\uc2dc\uc801\uc73c\ub85c \uc5f0\uacb0\ub41c H-S \ud6c4\ubcf4 \uc5c6\uc74c")
    lines.append("\uc790\ub3d9 \uc9dd\uc9d3\uae30\ub294 \ud655\uc778 \ud6c4\ubcf4\uc77c \ubfd0\uc774\ub2e4. \uc6d0\ubb38\uacfc \ubd84\uc11d \uacb0\uacfc\ub97c \uac80\uc99d\ud574 \ud310\ub2e8\ud55c\ub2e4.")
    lines.append("</H-S \ud310\uc815\ud45c>")
    return "\n".join(lines)


def _reviewer_ids(key: str, pre: Dict[str, object], reading: Dict[str, object]) -> set:
    ids = set(known_ids(pre))
    ids.update(str(row["id"]) for row in reading.get("claims", []))
    if key == "B":
        ids.update(str(row["id"]) for row in pre.get("numeric_consistency_candidates", []))
    return ids


def _rubric_block(fields: Sequence[str]) -> str:
    if not fields:
        return ("<분야 루브릭>\n분야가 정해지지 않았다. 일반화 범위와 함의만 점검한다.\n"
                "</분야 루브릭>")
    lines = ["- %s\n  점검 질문: %s\n  흔한 결함: %s" % (
        FIELDS[key], FIELD_QUESTIONS[key], FIELD_PITFALLS[key]) for key in fields]
    return "<분야 루브릭>\n%s\n</분야 루브릭>" % "\n".join(lines)


def _lit_block(pre: Dict[str, object], limit: int) -> str:
    hits = pre.get("lit_hits") or []
    if not hits:
        return "<선행연구>\n로컬 DB 검색 결과 없음. novelty는 빈 배열로 둔다.\n</선행연구>"
    lines = ["%s 문헌ID=%s [%s] %s (%s): %s" % (
        row["id"], row["document_id"], row.get("pages") or "-", row.get("title", ""),
        row.get("year") or "연도 미상", row.get("snippet", "")) for row in hits]
    return "<선행연구>\n%s\n</선행연구>" % _limited(lines, limit)


class ReviewerAgent:
    """One reviewer (A, B or C); `review()` returns one artifact per lens."""

    def __init__(self, llm: LocalOllama, key: str, mode: str = "fast",
                 profile: str = "local", fields: Sequence[str] = (),
                 absorb_c: Optional[bool] = None, max_tokens: Optional[int] = None,
                 model: Optional[str] = None, secondary: bool = False,
                 directive: str = "", max_input_chars: int = 16000,
                 lens_only: Optional[str] = None, full_input: bool = False,
                 full_input_b_max_chunks: int = 4, full_input_lens_split: bool = False):
        if key not in REVIEWERS:
            raise ValueError("reviewer must be A, B or C")
        if profile not in {"local", "full"}:
            raise ValueError("profile must be local or full")
        self.llm = llm
        self.key = key
        # Cross-model runs only: the CLI serving this call. A `secondary`
        # call is the same reviewer on the other model (full cross); it gets
        # its own cache file and reviewer id so it is never read as the
        # "same reviewer" when comparing findings across models.
        self.model = model
        self.secondary = bool(secondary and model)
        self.cache_id = key + "-" + model if self.secondary else key
        self.stage_id = self.cache_id
        self.mode = mode
        self.profile = profile
        self.fields = normalize_fields(fields)
        spec = REVIEWERS[key]
        self.title = spec["title"]
        self.absorb_c = (mode == "fast") if absorb_c is None else absorb_c
        self.lenses = tuple(spec["lenses"]) + (
            ("industry",) if key == "A" and self.absorb_c else ())
        if lens_only is not None:
            if key != "A" or lens_only not in self.lenses:
                raise ValueError("lens_only must be a configured reviewer A lens")
            self.lenses = (lens_only,)
            self.cache_id += "-" + lens_only
        self.sections = tuple(spec["sections"]) + (
            REVIEWERS["C"]["sections"] if key == "A" and self.absorb_c else ())
        self.max_tokens = max_tokens or (600 if profile == "local" else 2000)
        self.validation_failures: List[dict] = []
        self.report_checks: List[dict] = []
        self.count_candidates: Dict[str, dict] = {}
        self.routing: List[dict] = []
        self.comparisons: Dict[str, list] = {}
        # '총괄 편집장' plan or re-review instruction (chief_agent); empty
        # leaves the prompt exactly as without the chief.
        self.directive = directive.strip()
        self.referee_mode = False  # set from pre["referee_mode"] on each review()
        self.max_input_chars = max(1000, int(max_input_chars))
        # Opt-in (--full-input): every non-reference page reaches a reviewer.
        self.full_input = bool(full_input)
        self.full_input_b_max_chunks = max(1, int(full_input_b_max_chunks))
        self.full_input_lens_split = bool(full_input_lens_split and full_input and lens_only)
        self.lens_only = lens_only

    # -- prompt -------------------------------------------------------------
    def _schema(self, referee: bool = False) -> str:
        # Every example is valid JSON; alternatives are separate objects.
        rows = [{"lens": self.lenses[0], "severity": "verify", "claim": "검토 판단",
                 "pages": [1], "evidence_quote": "원고에 실제 있는 짧은 구절",
                 "impact": "전체 논지에 미치는 영향", "action": "수정 또는 확인 방법",
                 "confidence": "medium", "refs": ["S1" if self.key == "B" else "K1"],
                 "comparison_evidence": [{"page": 1, "quote": "결론 구절"},
                                         {"page": 2, "quote": "조작·측정 구절"}]}]
        if self.key == "B":
            rows.append({"lens": "methods", "evidence_kind": "absence", "check_id": "R1",
                         "severity": "minor", "claim": "미보고 지적", "impact": "보고 범위",
                         "action": "보고 확인", "confidence": "medium", "refs": ["R1"]})
        if referee:
            rows.append({"lens": self.lenses[0], "evidence_kind": "omission", "severity": "minor",
                         "claim": "…가 보고되지 않았다", "impact": "보고 범위", "action": "…절에 …를 추가·정당화하라",
                         "confidence": "medium",
                         "searched_sections": [{"section": "방법", "pages": [1]}],
                         "search_terms": ["표현1", "expression 1"]})
        payload = {"observations": rows}
        if self.key == "A":
            payload["novelty"] = [{"hit_id": "L1", "relation": "similar",
                                   "note": "원고와 비교한 판단 [p.N]"}]
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    def _prompt(self, pre, reading, text: str, scope: str) -> str:
        referee = bool(pre.get("referee_mode"))
        limit = LOCAL_REF_LIMIT if self.profile == "local" else FULL_REF_LIMIT
        blocks = [reviewer_context(pre, text, methods=self.key == "B", role=self.key)]
        extra = ["- lens=%s; severity=%s; confidence=%s; sample IDs/phrases: do not copy." %
                 ("|".join(self.lenses), "strength|major|minor|verify", "high|medium|low")]
        if self.key in {"A", "B"}:
            article_type = pre.get("article_type") or {}
            kind = article_type.get("type", "unknown")
            sweep = REVIEWER_COVERAGE_SWEEPS.get(kind)
            if sweep is None:
                sweep = "유형 미확정: 원고에 실제 있는 목표·결과, 부차 분석 근거, 표본·모집·코딩·특수사례만 확인하고 특정 설계를 가정하지 않는다."
            checklist = REVIEWER_REQUEST_CHECKLIST_V3 if pre.get("prompt_v3") else REVIEWER_REQUEST_CHECKLIST
            extra.append((referee_request_checklist(checklist) if referee else checklist) + sweep + "\n</구체적 요구 점검>")
            if referee:
                extra.append(REFEREE_OMISSION_RULES)
        if self.key in {"A", "B"} and pre.get("concern_checklist"):
            blocks.append(concern_block(pre["concern_checklist"], referee=referee))
        if self.key == "A":
            if "argument" in self.lenses:
                extra.append(REVIEWER_PRIORITY_ARGUMENT)
            if "theory" in self.lenses:
                extra.append(REVIEWER_PRIORITY_THEORY)
            blocks.append(_lit_block(pre, limit))
            extra.append("- novelty: <선행연구>의 L* ID만 쓰고, '유사 문헌 존재'를 곧바로 "
                         "'신규성 없음'으로 해석하지 않는다. DB 범위 밖의 신규성은 판단하지 않는다.")
            if pre.get("align_check"):
                alignment = reading.get("alignment", {}) if isinstance(reading, dict) else {}
                rows = []
                for key, label in (("purpose", "연구 목적/RQ"),
                                   ("measurement", "핵심 측정(변수·자료)"),
                                   ("conclusion", "주요 결론 주장")):
                    item = alignment.get(key, {}) if isinstance(alignment, dict) else {}
                    pages = item.get("pages", []) if isinstance(item, dict) else []
                    cited = ", ".join("[p.%d]" % page for page in pages if isinstance(page, int))
                    value = item.get("text", "") if isinstance(item, dict) else ""
                    rows.append("- %s: %s %s" % (label, value or "확인되지 않음", cited))
                blocks.append("<목적-측정-결론 정렬 자료>\n" + "\n".join(rows)
                              + "\n</목적-측정-결론 정렬 자료>")
                extra.append(
                    "- 원고의 목적/RQ, 측정, 결론을 대조해 (1) 측정이 목적에 맞는지, "
                    "(2) 결론이 자료가 지지하는 범위를 넘는지, (3) 대안 설명을 비교할 기준이 있는지 점검한다. "
                    "문제가 확인될 때만 해당 원문 [p.N]의 짧은 인용을 갖춘 구체 관찰을 만든다. "
                    "일반론(예: '일반화에 주의')만으로 관찰을 만들지 않는다. 정렬 자료가 비어 있으면 추측하지 않는다."
                )
        if self.key == "B":
            blocks.append("<규칙 기반 신호>\n%s\n</규칙 기반 신호>" % (pre.get("signals") or "(없음)"))
            extra.append(REVIEWER_PRIORITY_B)
            blocks.append(_candidate_checks_block(pre, "B"))
            blocks.append(sufficiency_questions(pre, text))
            blocks.append("<Deterministic appendix/table count candidates>\n%s\n"
                          "</Deterministic appendix/table count candidates>" %
                          _numeric_consistency_block(pre))
            blocks.append(_hs_table_block(pre, reading, text))
            extra.append("- NC*는 수치 대조 후보의 근거 ID다. refs에 넣되 같은 분석집합·조건·단위인지 "
                         "두 구절을 확인한다. 조건당 수와 총수를 혼동하지 말고, 최초/최종 표본 차이는 "
                         "제외 흐름 설명부터 확인한다. 불명확하면 verify. NC*는 p값 등 통계 S*를 대체하지 않는다.")
            if referee:
                extra.append(REFEREE_B_ABSENCE_RULE)
            else:
                extra.append("- '~이 보고되지 않았다'는 지적은 인용문이 없으므로 <부재 점검 목록>의 R*만 "
                             "근거로 쓴다: evidence_kind=\"absence\", check_id=R*. pages와 evidence_quote는 "
                             "쓰지 않는다. 목록에 없는 R*나 status가 present인 R*의 '없다'는 자동 탈락한다. "
                             "부재 지적은 중대(major)를 쓰면 경미로 낮추고 사람 확인 필요로 표시된다.")
                extra.append("Only an R* item in the confirmation-candidate block with status=absent may back an absence claim; validate it against the source before retaining an observation.")
        if self.key == "A":
            blocks.append(_candidate_checks_block(pre, "A"))
            extra.append("- Treat unmatched author-year references as verification candidates only; check the manuscript and reference pages before reporting one.")
        if self.key == "C" or "industry" in self.lenses:
            blocks.append(_rubric_block(self.fields))
            extra.append("- 보완 분석은 원고에 이미 있는 자료로만 제안하고, 새 자료가 필요하면 verify로 둔다.")
        if self.directive:
            blocks.append(self.directive)
        ref_rule = ("통계 수치(N, p, β, M/SD, t, F, χ², α, r, R²)를 다루는 지적은 refs에 "
                    "해당 S* ID를 반드시 넣는다. 단, 분석집합 수(N/run) 대조는 해당 NC* 근거 ID도 허용한다. 보고 점검표 판단은 R* ID를 넣는다."
                    if self.key == "B" else "주장 카드(K*)·가설(H*/RQ*) ID를 우선 쓴다.")
        lenses = "\n".join("- %s: %s" % (lens, LENS_FOCUS[lens] + (REFEREE_LENS_FOCUS.get(lens, "") if referee else ""))
                           for lens in self.lenses)
        template = REVIEWER_PROMPT_V3 if pre.get("prompt_v3") else REVIEWER_PROMPT
        ownership = REVIEWERS[self.key]["ownership"]
        if referee:
            template = referee_reviewer_template(template)
            ownership = ownership.replace(*REFEREE_B_OWNERSHIP_ABSENCE) + REFEREE_OWNERSHIP.get(self.key, "")
        return template.format(
            title=self.title, lenses=lenses, ownership=ownership,
            ref_rule=ref_rule, extra="\n".join(extra), paper_map=_map_text(reading),
            refs=_limited(_ref_lines(self.key, pre, reading), limit),
            blocks="\n".join(blocks), scope=scope, text=text, schema=self._schema(referee),
        )

    def inputs(self, paper: Paper, pre: Dict[str, object]):
        """[(pages, text, scope)] plus cuts; deterministic, no LLM."""
        sections = self.sections
        if self.full_input_lens_split and self.lens_only in LENS_SECTIONS:
            sections = LENS_SECTIONS[self.lens_only]
        pages = select_pages(paper, pre, sections)
        if self.key == "B" and self.full_input and self.profile == "full":
            return self._full_inputs(paper, pre, pages)
        if self.key == "B":
            pages = set(pages) | {page for row in pre.get("numeric_consistency_candidates", [])
                                  for page in row.get("pages", []) if page in paper.page_texts}
            priority = reviewer_b_priority_pages(paper, pre)
            pages = priority + sorted(pages - set(priority))
        else:
            pages = sorted(set(pages))
        if self.key == "B":
            priority = reviewer_b_priority_pages(paper, pre)
            page_section = _page_sections(pre)
            fallback = [page for page in sorted(paper.page_texts)
                        if page not in pages and page_section.get(page) != "references"]
            if self.profile == "local":
                cap = CHUNK_CAPS.get(self.mode, CHUNK_CAPS["fast"])[self.key]
                budget = max(1, min(LOCAL_CHUNK_CHARS, self.max_input_chars // cap))
                limit = budget * cap

                def build_local(selected_pages):
                    size = sum(len(_PAGE_MARK % page) + len(" ".join(paper.page_texts[page].split())) + 1
                               for page in selected_pages)
                    prepared_pages = dict(paper.page_texts)
                    if size > limit:
                        for page in priority:
                            prepared_pages[page] = _reviewer_b_priority_excerpt(prepared_pages[page])
                    prepared = replace(paper, page_texts=prepared_pages)
                    return chunk_pages(prepared, selected_pages, budget, cap,
                                       preserve_all_pages="appendix" in self.sections)

                chunks, cuts = build_local(pages)
                if sum(len(text) for _, text in chunks) < limit / 2 and fallback:
                    chunks, cuts = build_local(pages + fallback)
                rows = [(chunk_pages_, text, "priority source under input cap")
                        for chunk_pages_, text in chunks]
                return rows, cuts
            selected, text, cuts = reviewer_b_bounded_input(
                paper, pages, priority, self.max_input_chars)
            if len(text) < self.max_input_chars / 2 and fallback:
                selected, text, cuts = reviewer_b_bounded_input(
                    paper, pages + fallback, priority, self.max_input_chars)
            return [(selected, text, "priority source under input cap")], cuts
        if self.profile == "full":
            text = "\n".join(_PAGE_MARK % page + paper.page_texts[page].strip()
                             for page in pages)
            return [(pages, text, "selected-section source")], []
        cap = CHUNK_CAPS.get(self.mode, CHUNK_CAPS["fast"])[self.key]
        chunks, cuts = chunk_pages(
            paper, pages, LOCAL_CHUNK_CHARS, cap,
            preserve_all_pages=self.key == "B" and "appendix" in self.sections,
        )
        rows = [(chunk_pages_, text, "결정적으로 고른 페이지 %d/%d" % (index, len(chunks)))
                for index, (chunk_pages_, text) in enumerate(chunks, start=1)]
        return rows, cuts

    def _full_inputs(self, paper: Paper, pre: Dict[str, object], pages: Sequence[int]):
        """Reviewer B under --full-input: its pages plus every non-reference page
        reviewer A/C would not read, whole, split over several calls."""
        page_section = _page_sections(pre)
        seen_by_a = set(select_pages(
            paper, pre, tuple(REVIEWERS["A"]["sections"]) + tuple(REVIEWERS["C"]["sections"])))
        wanted = set(pages) | {page for row in pre.get("numeric_consistency_candidates", [])
                               for page in row.get("pages", []) if page in paper.page_texts}
        wanted |= {page for page in paper.page_texts
                   if page not in seen_by_a and page_section.get(page) != "references"}
        chunks, cuts = reviewer_b_full_chunks(
            paper, sorted(wanted), self.max_input_chars, self.full_input_b_max_chunks)
        rows = [(chunk_pages_, text, "full-input source part %d/%d" % (index, len(chunks)))
                for index, (chunk_pages_, text) in enumerate(chunks, start=1)]
        return rows, cuts

    # -- validation -----------------------------------------------------------
    def validate(
        self, raw: str, pages: Sequence[int], source_text: str, paper: Paper,
        ids: set, hit_ids: Dict[str, str], strict_pages: bool = False,
    ) -> Tuple[List[Tuple[str, Observation, List[str]]], List[dict], List[str], bool]:
        """Returns (rows[(lens, observation, refs)], novelty, errors, fatal)."""
        try:
            payload = _json_object(raw)
        except (ValueError, TypeError):
            return [], [], ["유효한 JSON 객체가 아님"], True
        if not isinstance(payload, dict) or not isinstance(payload.get("observations"), list):
            return [], [], ["observations가 배열이 아님"], True
        page_texts = {page: paper.page_texts[page] for page in pages}
        rows, errors = [], []
        for index, row in enumerate(payload["observations"], start=1):
            if not isinstance(row, dict):
                errors.append("%d번 관찰이 객체가 아님" % index)
                continue
            if strict_pages and "pages" in row and (
                    not isinstance(row["pages"], list)
                    or any(type(page) is not int or page not in page_texts for page in row["pages"])):
                errors.append("%d번 페이지 오류" % index)
                continue
            lens = str(row.get("lens", "")).strip()
            if lens not in self.lenses:
                lens = self.lenses[0]
            refs = row.get("refs") if isinstance(row.get("refs"), list) else []
            refs = list(dict.fromkeys(str(item) for item in refs if str(item) in ids))
            claim_text = "%s %s" % (row.get("claim", ""), row.get("evidence_quote", ""))
            nc_refs = [ref for ref in refs if ref in self.count_candidates]
            nc_supported = any(
                item.get("page") in (row.get("pages") or [])
                and bool(str(row.get("evidence_quote", "")).strip())
                and " ".join(str(row["evidence_quote"]).split()).casefold() in
                    " ".join(str(item.get("quote", "")).split()).casefold()
                for ref in nc_refs for item in self.count_candidates[ref].get("evidence", []))
            if nc_refs and not nc_supported:
                errors.append("%d번 NC 근거와 인용문/페이지 불일치" % index)
                continue
            count_only = not any(pattern.search(claim_text) for kind, pattern in STAT_PATTERNS if kind != "N")
            if self.key == "B" and row.get("evidence_kind") not in ("absence", "omission") and any(
                    pattern.search(claim_text) for pattern in _STAT_HINT) \
                    and not any(ref.startswith("S") for ref in refs) and not (nc_supported and count_only):
                errors.append("%d번 통계 지적에 S* 참조 없음" % index)
                continue
            pairs = row.get("comparison_evidence", [])
            if not isinstance(pairs, list) or any(
                    not isinstance(pair, dict) or type(pair.get("page")) is not int
                    or pair["page"] not in pages or not isinstance(pair.get("quote"), str)
                    or not pair["quote"].strip()
                    or " ".join(pair["quote"].split()).casefold() not in
                       " ".join(page_texts.get(pair["page"], "").split()).casefold()
                    or " ".join(pair["quote"].split()).casefold() not in
                       " ".join(source_text.split()).casefold() for pair in pairs):
                errors.append("%d번 대조 근거 인용문/페이지 오류" % index)
                continue
            validation_pages = list(pages)
            validation_source = source_text
            validation_page_texts = dict(page_texts)
            if not strict_pages and row.get("evidence_kind", "quote") not in ("absence", "omission"):
                quote = str(row.get("evidence_quote", "")).strip()
                quote_norm = " ".join(quote.split()).casefold()
                cited_pages = row.get("pages") if isinstance(row.get("pages"), list) else []
                quote_on_cited_page = any(
                    page in paper.page_texts and quote_norm
                    and quote_norm in " ".join(paper.page_texts[page].split()).casefold()
                    for page in cited_pages)
                quote_in_prompt = bool(quote_norm and quote_norm in
                                       " ".join(source_text.split()).casefold())
                if quote_on_cited_page and not quote_in_prompt:
                    # The model quoted a selected page that was truncated from
                    # the prompt. Restore only the verbatim source quote.
                    validation_source += "\n" + quote
                    self.validation_failures.append({
                        "agent_id": lens, "reviewer": self.key, "attempt": "validation",
                        "category": "citation_restored_from_source_page",
                        "message": "%d번 인용이 전체 원문 페이지에서는 확인되어 복원" % index,
                        "recovered": True, "pages": cited_pages,
                    })
                elif not quote_on_cited_page or not quote_in_prompt:
                    match = rematch_evidence_quote(quote, paper.page_texts)
                    if match:
                        old_pages = cited_pages
                        row["pages"] = [match["page"]]
                        row["evidence_quote"] = match["quote"]
                        validation_pages = sorted(set(validation_pages) | {match["page"]})
                        validation_page_texts[match["page"]] = paper.page_texts[match["page"]]
                        validation_source += "\n" + match["quote"]
                        self.validation_failures.append({
                            "agent_id": lens, "reviewer": self.key, "attempt": "validation",
                            "category": "citation_rematched",
                            "message": "%d번 인용을 원문 p.%s에서 재매칭" % (index, match["page"]),
                            "recovered": True, "old_pages": old_pages,
                            "new_page": match["page"], "similarity": match["similarity"],
                        })
                    else:
                        self.validation_failures.append({
                            "agent_id": lens, "reviewer": self.key, "attempt": "validation",
                            "category": "citation_rematch_rejected",
                            "message": "%d번 인용은 원문 전체 페이지에서 유사도 기준 미달" % index,
                            "recovered": False, "old_pages": cited_pages,
                        })
            valid, row_errors = validate_observations(
                json.dumps({"observations": [row]}, ensure_ascii=False),
                validation_pages, validation_source, validation_page_texts, self.report_checks,
                full_page_texts=paper.page_texts if self.referee_mode else None)
            errors.extend(re.sub(r"^1번", "%d번" % index, message) for message in row_errors)
            for item in valid:
                if pairs:
                    self.comparisons[item.observation_id] = pairs
                if self.key != "A" and OWNERSHIP_A_ONLY.search(item.claim):
                    self.routing.append({"observation_id": item.observation_id,
                                         "from": self.key, "to": "A", "status": "pending",
                                         "reason": "주장·설계 대조: 병렬 A 호출 이후 추가 호출 없음"})
            rows.extend((lens, item, refs) for item in valid)
        novelty = []
        raw_novelty = payload.get("novelty", []) if self.key == "A" else []
        for row in raw_novelty if isinstance(raw_novelty, list) else []:
            if not isinstance(row, dict):
                continue
            hit_id = str(row.get("hit_id", "")).strip()
            relation = str(row.get("relation", "")).strip()
            note = str(row.get("note", "")).strip()
            if hit_id not in hit_ids or relation not in NOVELTY_RELATIONS or not note:
                errors.append("novelty 항목 제외: %s" % (hit_id or "hit_id 없음"))
                continue
            novelty.append({"hit_id": hit_id, "document_id": hit_ids[hit_id],
                            "relation": relation, "note": note})
        fatal = bool(payload["observations"]) and not rows
        return rows, novelty, errors, fatal

    def _record(self, errors, attempt: str, recovered: bool) -> None:
        self.validation_failures.extend({
            "agent_id": self.lenses[0], "reviewer": self.key, "attempt": attempt,
            "category": classify_validation_error(message), "message": message,
            "recovered": recovered,
        } for message in errors if not message.startswith("novelty"))

    # -- run ------------------------------------------------------------------
    def review(
        self, paper: Paper, pre: Dict[str, object], reading: Dict[str, object],
        pages: Optional[Sequence[int]] = None, allow_repair: bool = True,
        strict_pages: bool = False,
    ) -> Dict[str, object]:
        """One call per input chunk (+1 repair per reviewer).

        `pages` (chief re-review only) replaces the deterministic input with
        those pages in one call; `allow_repair=False` keeps it at one call.
        """
        self.routing = []
        self.comparisons = {}
        self.validation_failures = []
        self.referee_mode = bool(pre.get("referee_mode"))
        system = REFEREE_BASE_SYSTEM if self.referee_mode else BASE_SYSTEM
        trace = {"reviewer": self.cache_id, "inputs": [], "candidates": []}
        ids = _reviewer_ids(self.key, pre, reading)
        self.report_checks = list(pre.get("report_checks") or [])
        self.count_candidates = {row["id"]: row for row in pre.get("numeric_consistency_candidates", [])}
        hit_ids = {str(row["id"]): str(row["document_id"]) for row in pre.get("lit_hits") or []}
        if pages:
            pages = [page for page in sorted(set(pages)) if page in paper.page_texts]
            text = "\n".join(_PAGE_MARK % page + paper.page_texts[page].strip()
                             for page in pages)
            inputs, cuts = [(pages, text, "총괄 편집장 재검토 페이지")], []
        else:
            inputs, cuts = self.inputs(paper, pre)
        rows, novelty, calls, repaired = [], [], 0, not allow_repair
        done = 0
        failed_chunks = 0
        for chunk_index, (pages, text, scope) in enumerate(inputs, 1):
            prompt = self._prompt(pre, reading, text, scope)
            trace_input = {"reviewer": self.cache_id, "chunk": chunk_index, "pages": list(pages),
                           "status": "not_called", "candidates": input_candidates(pre, reading, prompt, text, pages)}
            trace["inputs"].append(trace_input)
            try:
                current_response_metadata.set(None)
                raw = self.llm.chat(system, prompt, max_tokens=self.max_tokens,
                                    json_mode=True)
            except ModelCallFailed as exc:
                if strict_pages:
                    raise
                failed_chunks += 1
                trace_input.update(status="cli_error", error=str(exc),
                                   failure_reason=exc.reason, exit_code=exc.exit_code,
                                   cli_attempts=exc.attempts)
                self.validation_failures.append({
                    "agent_id": self.lenses[0], "reviewer": self.key,
                    "attempt": "first", "category": "cli_call_failed",
                    "message": str(exc), "recovered": False,
                    "reason": exc.reason, "exit_code": exc.exit_code,
                    "attempts": exc.attempts,
                })
                continue
            except CallBudgetExceeded:
                if strict_pages:
                    raise
                break  # call cap: the remaining chunks are '미수행'
            calls += 1
            done += 1
            # Shared with the call-log entry so downstream validation can mark
            # an output that triggered a repair attempt.
            response_info = current_response_metadata.get() or {}
            response_info["repair"] = False
            trace_input.setdefault("responses", []).append(response_info)
            found, notes, errors, fatal = self.validate(raw, pages, text, paper, ids, hit_ids,
                                                        strict_pages=strict_pages)
            trace_input["status"] = "called"
            first_trace = capture_attempt(self.cache_id, chunk_index, "first", raw, found, errors, pages, text)
            trace["candidates"].extend(first_trace)
            if fatal and not repaired and not strict_pages:
                repaired = True
                response_info["repair_required"] = True
                response_info["json_validation_failed"] = True
                repair = (prompt + "\n\n이전 출력은 다음 검증에 실패했다: " + "; ".join(errors[:10])
                          + "\n원고에 실제 있는 인용문, 유효한 페이지, 참조 목록의 ID만 써서 "
                          "JSON 전체를 다시 출력하라.")
                try:
                    current_response_metadata.set(None)
                    raw = self.llm.chat(system, repair, max_tokens=self.max_tokens,
                                        json_mode=True)
                except ModelCallFailed as exc:
                    response_info.update(
                        repair_failed=True, repair_failure_reason=exc.reason,
                        repair_exit_code=exc.exit_code,
                        repair_cli_attempts=exc.attempts)
                    self.validation_failures.append({
                        "agent_id": self.lenses[0], "reviewer": self.key,
                        "attempt": "repair", "category": "cli_call_failed",
                        "message": str(exc), "recovered": False,
                        "reason": exc.reason, "exit_code": exc.exit_code,
                        "attempts": exc.attempts,
                    })
                    self._record(errors, "first", False)
                    rows.extend(found)
                    novelty.extend(notes)
                    continue
                except CallBudgetExceeded:
                    # Call cap: keep the first attempt's rows, stop here.
                    self._record(errors, "first", False)
                    rows.extend(found)
                    novelty.extend(notes)
                    break
                calls += 1
                response_info = current_response_metadata.get() or {}
                response_info["repair"] = True
                trace_input["responses"].append(response_info)
                found2, notes2, errors2, _ = self.validate(raw, pages, text, paper, ids, hit_ids)
                for entry in first_trace:
                    entry["superseded_by_repair"] = True
                trace["candidates"].extend(capture_attempt(
                    self.cache_id, chunk_index, "repair", raw, found2, errors2, pages, text))
                self._record(errors, "first", not errors2)
                found, notes, errors = found2, notes2, errors2
                self._record(errors, "repair", False)
            else:
                self._record(errors, "first", False)
            if any(observation_has_chinese(obs) for _, obs, _ in found):
                # Retry only on failure, so normal call counts are unchanged.
                language_prompt = (
                    prompt + "\n\nThe previous output contained Chinese text. Write all "
                    "claim, impact, and action fields in Korean (한국어). Keep the "
                    "evidence_quote fields verbatim from the manuscript.")
                raw = None
                if not strict_pages:
                    try:
                        current_response_metadata.set(None)
                        raw = self.llm.chat(system, language_prompt,
                                            max_tokens=self.max_tokens, json_mode=True)
                    except CallBudgetExceeded:
                        pass
                if raw is not None:
                    calls += 1
                    response_info = dict(current_response_metadata.get() or {})
                    response_info.update(repair=False, retry="language")
                    trace_input["responses"].append(response_info)
                    found3, notes3, errors3, _ = self.validate(raw, pages, text, paper, ids, hit_ids)
                    if found3:
                        for entry in trace["candidates"]:
                            if entry["candidate_id"].startswith(
                                    "%s:%s:" % (self.cache_id, chunk_index)):
                                entry["superseded_by_language_retry"] = True
                        trace["candidates"].extend(capture_attempt(
                            self.cache_id, chunk_index, "language_retry", raw,
                            found3, errors3, pages, text))
                        self._record(errors3, "language_retry", False)
                        found, notes = found3, notes3
                bad = [obs for _, obs, _ in found if observation_has_chinese(obs)]
                if bad:
                    bad_ids = {obs.observation_id for obs in bad}
                    for entry in trace["candidates"]:
                        validation = entry["validation"]
                        if (not entry.get("superseded_by_language_retry")
                                and bad_ids & set(validation["observation_ids"])):
                            validation["status"] = "language_error"
                            validation["reasons"] = ["output_language_error"]
                    self.validation_failures.extend({
                        "agent_id": self.lenses[0], "reviewer": self.key,
                        "attempt": "language_retry", "category": "output_language_error",
                        "message": "Han-heavy Chinese text in claim/impact/action",
                        "recovered": False} for _ in bad)
                    found = [row for row in found if not observation_has_chinese(row[1])]
            rows.extend(found)
            novelty.extend(notes)
        rows, merges = dedup_rows(rows)
        for merge in merges:
            representative = merge["representative_id"]
            for old_id in merge["original_ids"]:
                if old_id in self.comparisons and old_id != representative:
                    self.comparisons.setdefault(representative, []).extend(self.comparisons[old_id])
                for route in self.routing:
                    if route["observation_id"] == old_id:
                        route["observation_id"] = representative
        replacements = {old: merge["representative_id"] for merge in merges for old in merge["original_ids"]}
        for entry in trace["candidates"]:
            original_ids = entry["validation"]["observation_ids"]
            entry["merge"] = {"representative_ids": list(dict.fromkeys(replacements.get(i, i) for i in original_ids)),
                              "records": [m for m in merges if set(m["original_ids"]) & set(original_ids)]}
        all_text_chars = sum(len(_PAGE_MARK % page + paper.page_texts[page].strip())
                             for page in sorted(paper.page_texts))
        selected_text_chars = sum(len(text) for _, text, _ in inputs)
        reduction_rate = (1.0 - selected_text_chars / all_text_chars
                          if all_text_chars else 0.0)
        return {"rows": rows, "dedup": merges, "novelty": novelty, "llm_calls": calls, "trace": trace,
                "skipped_chunks": max(0, len(inputs) - done - failed_chunks),
                "failed_chunks": failed_chunks,
                "input": {"profile": self.profile, "pages": sorted(
                    {page for pages, _, _ in inputs for page in pages}),
                    "chunks": len(inputs), "cuts": cuts,
                    "full_text_chars": all_text_chars,
                    "selected_text_chars": selected_text_chars,
                    "reduction_rate": round(reduction_rate, 4)}}

    def artifacts(self, outcome: Dict[str, object]) -> List[ReviewArtifact]:
        """One ReviewArtifact per lens, keeping the legacy agent_id values."""
        result = []
        for position, lens in enumerate(self.lenses):
            items = merge_observations([obs for row_lens, obs, _ in outcome["rows"]
                                        if row_lens == lens])
            refs = {obs.observation_id: list(row_refs)
                    for row_lens, obs, row_refs in outcome["rows"]
                    if row_lens == lens and row_refs}
            metadata = {
                "reviewer": self.cache_id, "reviewer_title": self.title, "lens": lens,
                "refs": refs, "input": outcome["input"],
                "routing": [r for r in self.routing if r["observation_id"] in {o.observation_id for o in items}],
                "comparison_evidence": {o.observation_id: self.comparisons[o.observation_id]
                                        for o in items if o.observation_id in self.comparisons},
                # Failures belong to the call, not a lens: attach them once.
                "validation_failures": list(self.validation_failures) if position == 0 else [],
                "trace": outcome.get("trace") if position == 0 else None,
            }
            if self.model:
                metadata["model"] = self.model
                metadata["secondary"] = self.secondary
            result.append(ReviewArtifact(lens, self.title, render_observations(items),
                                         metadata=metadata, observations=items))
        return result


def literature_artifact(pre: Dict[str, object], library_version: int, empty: bool) -> ReviewArtifact:
    """Deterministic list of the local hits (the LLM synthesis moved to A)."""
    if empty:
        content = "로컬 선행연구 DB가 비어 있어 비교를 수행하지 못했습니다."
    else:
        hits = pre.get("lit_hits") or []
        lines = ["- %s [%s, %s] %s (%s)" % (
            row["id"], row["document_id"], row.get("pages") or "-", row.get("title", ""),
            row.get("year") or "연도 미상") for row in hits]
        content = (
            "규칙 기반 검색어: %s\n\n%s\n\n선행연구 대비 판단은 이론·신규성 심사위원이 한다."
            % ("; ".join(pre.get("lit_queries", [])) or "없음",
               "\n".join(lines) or "검색 결과 없음")
        )
    return ReviewArtifact("literature_search", "선행연구 검색 에이전트", content, {
        "library_version": library_version, "queries": list(pre.get("lit_queries", [])),
        "provenance_warnings": [], "llm": False})


def novelty_artifact(pre: Dict[str, object], novelty: Sequence[dict]) -> ReviewArtifact:
    if not pre.get("lit_hits"):
        content = "검색된 선행연구 근거가 없어 신규성을 판단할 수 없습니다."
    elif not novelty:
        content = "이론·신규성 심사위원이 검증 가능한 선행연구 비교를 내지 못했습니다."
    else:
        pages = {str(row["id"]): row.get("pages") or "-" for row in pre["lit_hits"]}
        content = "\n".join("- %s [%s, %s]: %s" % (
            NOVELTY_LABELS[row["relation"]], row["document_id"], pages[row["hit_id"]],
            row["note"]) for row in novelty)
        content += "\n\nDB 검색 범위 밖의 신규성은 판단하지 않았다."
    return ReviewArtifact("novelty", "이론·신규성 심사위원", content, {
        "reviewer": "A", "novelty": list(novelty), "provenance_warnings": []})
