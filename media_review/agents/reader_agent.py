"""Reader ('원고 분석가'): one LLM call (+1 JSON repair) replacing the
fact cards, the dossier and per-chunk claim extraction.

Input is the manuscript plus a digest of `pre.json` ids (S*, C*, H*, R*).
The high-performance profile (codex/claude CLI) gets up to 18k characters of
section-distributed page excerpts; the local profile (ollama) gets up to
LOCAL_TEXT_LIMIT characters. Every cut is recorded. Output is
validated mechanically, then rendered into the legacy artifacts
(`global_dossier.md`, `evidence_cards.json`) so the UI and evaluation keep
working unchanged.
"""

import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from ..claims import EvidenceCard
from ..fields import FIELDS, _ALIASES
from ..budget import CallBudgetExceeded
from ..llm import LocalOllama
from ..models import Chunk, Paper
from ..prompts import BASE_SYSTEM, READER_PROMPT, referee_reader_template
from ..rules import EVIDENCE_INDEX_HEADING, page_evidence_index


MAP_KEYS = ("question", "theory", "design", "findings", "contribution")
MAP_LABELS = {
    "question": "연구 질문", "theory": "이론", "design": "설계(자료·표본·측정·분석)",
    "findings": "핵심 결과", "contribution": "기여와 한계",
}
LOCAL_TEXT_LIMIT = 6000
LOCAL_PRE_LIMIT = 2000
FULL_TEXT_LIMIT = 18000
FULL_PRE_LIMIT = 6000
FULL_READER_CACHE_NAME = "reader.full-sections-v2.json"
# Local compression plan: (section names merged in order, char budget, keep).
# Unused budget carries to the next part; "tail" keeps the end of the
# introduction where the research question usually sits.
LOCAL_PLAN = (
    ("abstract", ("abstract",), 900, "head"),
    ("introduction", ("introduction", "literature_review", "theory"), 1000, "tail"),
    ("method", ("method",), 1400, "head"),
    ("results", ("results",), 1500, "head"),
    ("conclusion", ("discussion", "conclusion"), 1200, "head"),
)
FULL_PLAN = (
    ("front_matter", ("abstract", "unknown"), 1800, "head"),
    ("introduction", ("introduction", "literature_review", "theory"), 4000, "tail"),
    ("method", ("method",), 3200, "balanced"),
    ("results", ("results", "appendix"), 5600, "balanced"),
    ("conclusion", ("discussion", "conclusion"), 3000, "head"),
)
SECTION_EVIDENCE_TYPE = {
    "method": "method", "results": "result", "discussion": "implication",
    "conclusion": "implication",
}
_PAGE_MARK = "[p.%d]\n"


def _norm(text: str) -> str:
    return " ".join(str(text).split()).lower()


def _page_sections(pre: Dict[str, object]) -> Dict[int, str]:
    mapping: Dict[int, str] = {}
    for span in pre.get("sections", []):
        for page in range(int(span["start_page"]), int(span["end_page"]) + 1):
            mapping.setdefault(page, span["name"])
    return mapping


def full_text_input(paper: Paper) -> str:
    return "\n".join(_PAGE_MARK % page + paper.page_texts[page].strip()
                     for page in sorted(paper.page_texts))


def _clip(pages: List[Tuple[int, str]], budget: int, keep: str) -> str:
    """Whole pages first; the page that overflows is cut but keeps its
    [p.N] marker, so every retained sentence stays citable."""
    ordered = list(reversed(pages)) if keep == "tail" else list(pages)
    kept: List[str] = []
    used = 0
    for page, text in ordered:
        block = _PAGE_MARK % page + text
        room = budget - used - (1 if kept else 0)
        if len(block) <= room:
            kept.append(block)
            used += len(block) + (1 if len(kept) > 1 else 0)
            continue
        marker = _PAGE_MARK % page
        if room > len(marker) + 20:
            body = room - len(marker)
            kept.append(marker + (text[-body:] if keep == "tail" else text[:body]))
        break
    if keep == "tail":
        kept.reverse()
    return "\n".join(kept)


def _clip_distributed(pages: List[Tuple[int, str]], budget: int, keep: str) -> str:
    """Keep a page-marked excerpt from every page in a long section."""
    if not pages:
        return ""
    marker_chars = sum(len(_PAGE_MARK % page) for page, _ in pages) + len(pages) - 1
    body_budget = max(0, budget - marker_chars)
    base, extra = divmod(body_budget, len(pages))
    rows = []
    for index, (page, text) in enumerate(pages):
        allowance = base + (1 if index < extra else 0)
        if len(text) <= allowance:
            excerpt = text
        elif allowance > 0 and keep == "tail":
            excerpt = text[-allowance:]
        elif allowance > 0 and keep == "balanced":
            head = max(1, allowance * 2 // 3)
            tail = max(0, allowance - head - 1)
            excerpt = text[:head] + ("…" + text[-tail:] if tail else "")
        else:
            excerpt = text[:allowance]
        rows.append(_PAGE_MARK % page + excerpt)
    return "\n".join(rows)


def compact_input(
    paper: Paper, pre: Dict[str, object], limit: int = LOCAL_TEXT_LIMIT,
    plan=LOCAL_PLAN,
) -> Tuple[str, List[Dict[str, object]]]:
    """Deterministic section-wise compression; returns (text, cuts).

    Every plan part that is shortened or missing, and every non-reference
    page left out, is listed in `cuts` so the report can say what the
    reader never saw.
    """
    page_section = _page_sections(pre)
    used_pages: set = set()
    parts, cuts, carry = [], [], 0
    plan_total = sum(row[2] for row in plan)
    header_room = sum(len("## %s\n\n\n" % row[0]) for row in plan)
    scale = (limit - header_room) / float(plan_total)
    distributed = plan is FULL_PLAN
    for part, names, budget, keep in plan:
        budget = int(budget * scale) + carry
        pages = [page for page in sorted(paper.page_texts)
                 if page_section.get(page) in names and page not in used_pages]
        used_pages.update(pages)
        if not pages:
            cuts.append({"section": part, "pages": [], "kept_chars": 0,
                         "total_chars": 0, "status": "missing"})
            carry = budget
            continue
        page_rows = [(page, " ".join(paper.page_texts[page].split())) for page in pages]
        full = "\n".join(_PAGE_MARK % page + text for page, text in page_rows)
        if len(full) <= budget:
            text = full
        elif distributed:
            text = _clip_distributed(page_rows, budget, keep)
        else:
            text = _clip(page_rows, budget, keep)
        if text != full:
            cuts.append({"section": part, "pages": pages, "kept_chars": len(text),
                         "total_chars": len(full), "status": "truncated", "kept": keep})
        carry = max(0, budget - len(text))
        parts.append("## %s\n%s" % (part, text))
    skipped = [page for page in sorted(paper.page_texts)
               if page not in used_pages and page_section.get(page) != "references"]
    if not parts:
        # No usable section headings: fall back to the document head.
        page_rows = [(page, " ".join(paper.page_texts[page].split()))
                     for page in sorted(paper.page_texts)]
        full = "\n".join(_PAGE_MARK % page + text for page, text in page_rows)
        kept = _clip(page_rows, limit, "head")
        return kept, [{"section": "document", "pages": [row[0] for row in page_rows],
                       "kept_chars": len(kept), "total_chars": len(full),
                       "status": "truncated" if kept != full else "complete"}]
    if skipped:
        cuts.append({"section": "other", "pages": skipped, "kept_chars": 0,
                     "total_chars": sum(len(paper.page_texts[page]) for page in skipped),
                     "status": "skipped"})
    return "\n\n".join(parts)[:limit], cuts


def pre_digest(pre: Dict[str, object], limit: int) -> Tuple[str, bool]:
    """One line per referable id; returns (text, truncated)."""
    lines = []
    for row in pre.get("hypotheses", []):
        lines.append("%s [p.%d] %s" % (row["id"], row["page"], row["text"]))
    for row in pre.get("stats", []):
        lines.append("%s [p.%d] %s: %s" % (row["id"], row["page"], row["kind"], row["text"]))
    for row in pre.get("claim_candidates", []):
        lines.append("%s [p.%d] %s" % (row["id"], row["page"], row["text"]))
    for row in pre.get("report_checks", []):
        pages = ",".join(str(page) for page in row.get("pages", []))
        lines.append("%s %s: %s%s" % (row["id"], row["label"], row["status"],
                                      " [p.%s]" % pages if pages else ""))
    kept, used = [], 0
    for line in lines:
        if used + len(line) + 1 > limit:
            return "\n".join(kept), True
        kept.append(line)
        used += len(line) + 1
    return "\n".join(kept), False


def known_ids(pre: Dict[str, object]) -> Dict[str, Dict[str, object]]:
    rows = {}
    for key in ("hypotheses", "stats", "claim_candidates", "report_checks"):
        for row in pre.get(key, []):
            rows[str(row["id"])] = row
    return rows


def _json_object(text: str) -> Dict[str, object]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        return json.loads(text)
    except ValueError:
        # CLI backends may wrap the object in stray text: take the outermost
        # braces only.
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise
        return json.loads(text[start:end + 1])


def validate_reader(
    raw: str, pre: Dict[str, object], pages: Sequence[int],
) -> Tuple[Optional[Dict[str, object]], List[str], bool]:
    """Returns (result, errors, fatal). Invalid claims are dropped."""
    try:
        payload = _json_object(raw)
    except (ValueError, TypeError):
        return None, ["유효한 JSON 객체가 아님"], True
    if not isinstance(payload, dict):
        return None, ["JSON 최상위가 객체가 아님"], True
    errors: List[str] = []
    raw_map = payload.get("map")
    if not isinstance(raw_map, dict):
        return None, ["map이 객체가 아님"], True
    paper_map = {}
    for key in MAP_KEYS:
        value = raw_map.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append("map.%s 누락" % key)
            value = ""
        paper_map[key] = value.strip()
    rows = payload.get("claims")
    if not isinstance(rows, list):
        return None, errors + ["claims가 배열이 아님"], True
    ids = known_ids(pre)
    allowed_pages = set(pages)
    claims = []
    for index, row in enumerate(rows, start=1):
        if not isinstance(row, dict):
            errors.append("%d번 주장이 객체가 아님" % index)
            continue
        text = str(row.get("text", "")).strip()
        claim_pages = row.get("pages")
        support = row.get("support")
        if not text:
            errors.append("%d번 text 누락" % index)
            continue
        if (not isinstance(claim_pages, list) or not claim_pages or not all(
                isinstance(page, int) and page in allowed_pages for page in claim_pages)):
            errors.append("%d번 pages 오류" % index)
            continue
        if not isinstance(support, list):
            errors.append("%d번 support가 배열이 아님" % index)
            continue
        valid_support = [str(item) for item in support if str(item) in ids]
        unknown = [str(item) for item in support if str(item) not in ids]
        if unknown:
            errors.append("%d번 없는 근거 ID 제거: %s" % (index, ", ".join(unknown[:5])))
        if not valid_support:
            errors.append("%d번 유효한 근거 ID 없음" % index)
            continue
        claims.append({
            "id": "K%d" % (len(claims) + 1), "text": text,
            "pages": sorted(set(claim_pages)),
            "support": list(dict.fromkeys(valid_support)),
        })
    hints = []
    raw_hints = payload.get("field_hint", [])
    for value in raw_hints if isinstance(raw_hints, list) else []:
        key = _ALIASES.get(str(value).strip())
        if key and key not in hints:
            hints.append(key)
        elif not key:
            errors.append("알 수 없는 field_hint 제거: %s" % value)
    summary = payload.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        errors.append("summary 누락")
        summary = ""
    result = {"map": paper_map, "claims": claims, "field_hint": hints[:2],
              "summary": summary.strip()}
    if pre.get("align_check"):
        raw_alignment = payload.get("alignment", {})
        alignment = {}
        for key in ("purpose", "measurement", "conclusion"):
            row = raw_alignment.get(key, {}) if isinstance(raw_alignment, dict) else {}
            text = str(row.get("text", "")).strip() if isinstance(row, dict) else ""
            cited_pages = row.get("pages", []) if isinstance(row, dict) else []
            valid_pages = sorted({page for page in cited_pages if isinstance(page, int)
                                  and page in allowed_pages}) if isinstance(cited_pages, list) else []
            if text and not valid_pages:
                errors.append("alignment.%s 페이지 근거 없음" % key)
                text = ""
            alignment[key] = {"text": text[:500], "pages": valid_pages[:4]}
        result["alignment"] = alignment
    # A reply with claims that all failed is worth one repair call; a few
    # dropped rows or an empty map field are not.
    fatal = bool(rows) and not claims
    return result, errors, fatal


def _cut_note(row: Dict[str, object]) -> str:
    if row["status"] == "missing":
        return "섹션 없음"
    where = "[pp.%d-%d]" % (row["pages"][0], row["pages"][-1])
    if row["status"] == "skipped":
        return "압축본에 넣지 않음 %s" % where
    return "%d자 중 %d자만 읽음 %s" % (row["total_chars"], row["kept_chars"], where)


def render_dossier(result: Dict[str, object], chunks: Sequence[Chunk]) -> str:
    """Render the reader output in the legacy `global_dossier.md` shape."""
    hints = [FIELDS[key] for key in result.get("field_hint", [])]
    lines = ["- 연구 분야: %s" % (", ".join(hints) if hints else "확인 필요")]
    if result.get("summary"):
        lines += ["", "## 전체 논지", result["summary"]]
    lines += ["", "## 논문 지도"]
    lines += ["- %s: %s" % (MAP_LABELS[key], result["map"].get(key) or "원고에서 확인 불가")
              for key in MAP_KEYS]
    if result.get("claims"):
        lines += ["", "## 주장 카드"]
        lines += ["- %s %s %s (근거: %s)" % (
            row["id"], row["text"], " ".join("[p.%d]" % page for page in row["pages"]),
            ", ".join(row["support"])) for row in result["claims"]]
    cuts = [row for row in result.get("input", {}).get("cuts", [])
            if row["status"] != "complete"]
    if cuts:
        lines += ["", "## 독해 범위 (로컬 압축본)"]
        lines += ["- %s: %s" % (row["section"], _cut_note(row)) for row in cuts]
    dossier = "\n".join(lines)
    evidence_index = page_evidence_index(list(chunks))
    if evidence_index:
        dossier += (
            "\n\n%s\n아래 문구는 원문에서 직접 가져온 페이지별 탐색용 발췌다.\n"
            % EVIDENCE_INDEX_HEADING + evidence_index
        )
    return dossier


def evidence_cards(
    result: Dict[str, object], pre: Dict[str, object], paper: Paper,
) -> List[EvidenceCard]:
    """Turn claims into Evidence Cards whose quote is a pre.json sentence
    that literally appears on its page (same guard as `validate_claims`)."""
    ids = known_ids(pre)
    page_section = _page_sections(pre)
    page_chunk = {}
    for chunk in paper.chunks:
        for page in chunk.pages:
            page_chunk.setdefault(page, chunk)
    cards = []
    for claim in result.get("claims", []):
        for support_id in claim["support"]:
            row = ids[support_id]
            quote = str(row.get("text") or row.get("evidence") or "").strip()
            page = row.get("page") or (row.get("pages") or [None])[0]
            if not quote or page not in paper.page_texts:
                continue
            if _norm(quote) not in _norm(paper.page_texts[page]):
                continue
            section = page_section.get(page) or (
                page_chunk[page].section if page in page_chunk else "unknown")
            evidence_type = SECTION_EVIDENCE_TYPE.get(section, "theory")
            if re.search(r"한계|limitation", claim["text"], re.I):
                evidence_type = "limitation"
            cards.append(EvidenceCard(
                claim_id=claim["id"], claim_text=claim["text"],
                evidence_text=quote, page=page, section=section or "unknown",
                chunk_id=page_chunk[page].chunk_id if page in page_chunk else "",
                confidence="high" if len(claim["support"]) > 1 else "medium",
                evidence_type=evidence_type,
            ))
            break
    return cards


class ReaderAgent:
    """'원고 분석가': map + claim cards + field hint + summary in one call."""

    agent_id = "reader"
    title = "원고 분석가"

    def __init__(self, llm: LocalOllama, profile: str = "local",
                 max_tokens: Optional[int] = None):
        if profile not in {"local", "full"}:
            raise ValueError("profile must be local or full")
        self.llm = llm
        self.profile = profile
        self.max_tokens = max_tokens or (700 if profile == "local" else 2000)

    def _prompt(self, paper: Paper, pre: Dict[str, object]) -> Tuple[str, Dict[str, object]]:
        if self.profile == "full":
            text, cuts = compact_input(
                paper, pre, limit=FULL_TEXT_LIMIT, plan=FULL_PLAN)
            digest, pre_cut = pre_digest(pre, FULL_PRE_LIMIT)
            scope = "관련 섹션별 페이지 발췌"
        else:
            text, cuts = compact_input(paper, pre)
            digest, pre_cut = pre_digest(pre, LOCAL_PRE_LIMIT)
            scope = "섹션별 결정적 압축본"
        missing = [row["section"] for row in cuts if row["status"] != "complete"]
        truncation = (
            "- 다음 부분은 압축본에서 잘렸거나 없다: %s. 보지 못한 내용은 "
            "'원고에서 확인 불가'로 쓴다.\n" % ", ".join(missing) if missing else ""
        )
        template = referee_reader_template(READER_PROMPT) if pre.get("referee_mode") else READER_PROMPT
        prompt = template.format(
            scope=scope, fields=", ".join(FIELDS), truncation=truncation,
            pre=digest or "(없음)", text=text,
        )
        if pre.get("align_check"):
            prompt = prompt.replace(
                '"field_hint":["media-effects-journalism"],"summary":"전체 논지 요약"}',
                '"field_hint":["media-effects-journalism"],"summary":"전체 논지 요약",'
                '"alignment":{"purpose":{"text":"목적/RQ 요약","pages":[1]},'
                '"measurement":{"text":"핵심 측정 요약","pages":[2]},'
                '"conclusion":{"text":"주요 결론 주장 요약","pages":[3]}}',
            )
            prompt = prompt.replace(
                "- summary는 논문 전체 논지를 3문장 이내로 요약한다.",
                "- summary는 논문 전체 논지를 3문장 이내로 요약한다.\n"
                "- alignment에는 연구 목적/RQ, 핵심 측정(변수·자료), 주요 결론 주장을 짧게 추출한다. "
                "각 항목은 원문 근거가 있는 text와 페이지 정수 pages를 넣고, 확인되지 않으면 빈 text와 빈 배열을 쓴다.",
            )
        info = {"profile": self.profile, "text_chars": len(text), "cuts": cuts,
                "pre_truncated": pre_cut}
        return prompt, info

    def read(
        self, paper: Paper, pre: Dict[str, object], cache_path: Optional[Path] = None,
    ) -> Dict[str, object]:
        if cache_path and cache_path.exists():
            return json.loads(cache_path.read_text(encoding="utf-8"))
        prompt, info = self._prompt(paper, pre)
        pages = sorted(paper.page_texts)
        try:
            raw = self.llm.chat(BASE_SYSTEM, prompt, max_tokens=self.max_tokens, json_mode=True)
        except CallBudgetExceeded:
            raise
        except (RuntimeError, OSError, TimeoutError) as exc:
            result = {"map": {key: "" for key in MAP_KEYS}, "claims": [],
                      "field_hint": [], "summary": ""}
            failure = getattr(exc, "reason", "cli_error")
            detail = getattr(exc, "stderr", "")
            result.update({
                "input": info,
                "errors": ["독해자 모델 호출 실패: %s%s" % (
                    failure, (" (%s)" % detail) if detail else "")],
                "llm_calls": 1, "failure": failure,
            })
            return result
        result, errors, fatal = validate_reader(raw, pre, pages)
        calls = 1
        failure = ""
        if fatal:
            repair = (
                prompt + "\n\n이전 출력은 다음 검증에 실패했다: " + "; ".join(errors[:10])
                + "\n목록에 있는 근거 ID와 원고의 페이지 정수만 써서 JSON 전체를 다시 출력하라."
            )
            try:
                calls += 1
                raw = self.llm.chat(BASE_SYSTEM, repair, max_tokens=self.max_tokens,
                                    json_mode=True)
            except CallBudgetExceeded as exc:
                # Call cap reached: keep the first attempt, never cache it.
                if not getattr(exc, "reason", None):
                    calls -= 1  # cap is checked before an actual backend call
                failure = getattr(exc, "reason", "call_limit")
                errors = errors + ["수리 호출 미수행: %s" % failure]
                cache_path = None
            else:
                repaired, repair_errors, _ = validate_reader(raw, pre, pages)
                if repaired is not None:
                    result, errors = repaired, repair_errors
        if result is None:
            # Both attempts unusable: keep an empty, clearly-marked result so
            # deterministic stages still produce a report.
            result = {"map": {key: "" for key in MAP_KEYS}, "claims": [],
                      "field_hint": [], "summary": ""}
            errors = errors + ["독해자 출력 사용 불가: 빈 지도로 진행"]
        result.update({"input": info, "errors": errors, "llm_calls": calls})
        if failure:
            result["failure"] = failure
        if cache_path:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        return result
