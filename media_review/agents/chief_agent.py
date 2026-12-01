"""'총괄 편집장' (chief editor): the LLM judges, the code enforces choices,
budget and evidence (architecture_v2 section 7).

Three LLM stages, each one call at most, each validated mechanically:

1. Review plan (after the reader, before the reviewers): which reviewers
   run, each reviewer's focus lenses and design criteria, two field
   rubrics, whether to use the rebuttal stage, priority sections. Every
   value comes from a whitelist; a value outside it or past a cap falls
   back to the deterministic default plan, and `plan.json` records the
   model's draft, the adopted plan and every substitution.
2. Targeted re-review (after the audit, 0~1 call): the *code* picks the
   candidate (a major finding the audit left at low confidence, a verify
   finding, or a design check absent from the text that no reviewer
   raised); one reviewer re-reads those pages once, with no repair call.
   Its rows go through the same validate_observations, dedup and audit
   rules as any other observation.
3. Chief letter (0~1 call): basis of the verdict, the three most important
   revisions, disagreements among reviewers. The verdict stays
   `deterministic_decision`; a different verdict is only shown next to it
   as '편집장 조정 제안'. Every sentence must cite [p.N] or an observation
   id; a sentence without one, or with a number or a literature citation
   the sources do not contain, is removed by the code.

`ChiefOrchestrator` holds the deterministic part (no LLM): stage records,
one retry on a stage failure before '미수행', and the cross-mode model of
each chief stage (never the auditor's model for the letter).
"""

import hashlib
import json
import re
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from ..budget import SKIPPED, CallBudgetExceeded, ModelCallFailed, skipped_stage
from ..dedup import dedup_rows, similar
from ..fields import FIELDS, normalize_fields
from ..models import ABSENCE_KINDS, Observation, Paper, ReviewArtifact
from ..rules import DECISION_RANK
from .editorial_agent import mechanical_audit
from .reader_agent import MAP_KEYS, MAP_LABELS, _json_object
from .reviewer_agents import LENS_FOCUS, REVIEWERS, ReviewerAgent, reviewer_keys

TITLE = "총괄 편집장"
AGENT_ID = "chief"

# Design criteria a reviewer may be told to apply (keys = report_checks
# designs). The text is what the reviewer prompt receives.
DESIGN_CRITERIA = {
    "survey": ("설문 기준", "표본 추출과 응답률, 척도 출처·번안, 신뢰도·타당도, 공통방법편의"),
    "experiment": ("실험 기준", "무작위 배정, 조작 점검, 주의 점검, 자극물 동등성, 집단 사전 동질성"),
    "content_analysis": ("내용분석 기준", "표집 단위·기간, 코딩 범주 정의, 코더 훈련, 코더 간 신뢰도"),
    "qualitative": ("질적연구 기준", "참여자 선정 근거, 자료 포화, 코딩·주제 도출 절차, "
                    "연구자 성찰성, 신빙성 확보 전략"),
    "platform_data": ("플랫폼 데이터 기준", "수집 도구·기간, 표본 대표성과 봇·중복 처리, "
                      "플랫폼 약관·연구 윤리"),
}
SECTION_LABELS = {
    "abstract": "초록", "introduction": "서론", "literature_review": "선행연구",
    "theory": "이론", "method": "연구 방법", "results": "연구 결과",
    "discussion": "논의", "conclusion": "결론",
}
MAX_FOCUS = 2
MAX_CRITERIA = 2
MAX_FIELDS = 2
MAX_SECTIONS = 3
MAX_REASON = 300
MAX_LETTER_ITEMS = {"summary": 4, "top_revisions": 3, "disagreements": 3}
LETTER_OBS_LIMIT = 40
REVIEWER_LENSES = {"argument", "theory", "methods", "evidence", "industry"}

_PAGE_REF = re.compile(r"\[p\.(\d+)\]")
_OBS_ID = re.compile(r"\b[0-9a-f]{12}\b")
_NUMBER = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?|\.\d+)")
_LIT_CITE = re.compile(
    r"([A-Za-z][A-Za-z\-]+|[가-힣]{2,4})(?:\s+(?:et\s+al\.?|외|등))?\s*[,(]\s*((?:19|20)\d{2})")
# Split after . ? ! unless a [p.N] / (ID) follows, so the citation stays
# with its sentence.
_SENTENCE = re.compile(r"(?<=[.?!])\s+(?=[^\s\[(])")


def _digest(value) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def _clip(text: object, limit: int = MAX_REASON) -> str:
    text = " ".join(str(text or "").split())
    return text[:limit]


# -- 1. review plan ------------------------------------------------------------

def reviewer_lenses(key: str, mode: str) -> Tuple[str, ...]:
    lenses = tuple(REVIEWERS[key]["lenses"])
    if key == "A" and mode == "fast":
        lenses += ("industry",)  # C is folded into A in fast
    return lenses


def default_plan(mode: str, pre: Dict[str, object], fields: Sequence[str]) -> Dict[str, object]:
    """The plan the run uses without (or instead of) the model's draft:
    every reviewer of the mode on all of its lenses, B on the detected
    designs, the keyword fields, no rebuttal, no priority sections."""
    keys = reviewer_keys(mode)
    designs = [row["design"] for row in pre.get("designs", [])
               if row.get("design") in DESIGN_CRITERIA][:MAX_CRITERIA]
    return {
        "reviewers": list(keys),
        "focus": {key: list(reviewer_lenses(key, mode)) for key in keys},
        "design_criteria": {key: (list(designs) if key == "B" else []) for key in keys},
        "fields": list(normalize_fields(fields))[:MAX_FIELDS],
        "rebuttal": False,
        "priority_sections": [],
        "reason": "기본 계획(규칙)",
    }


def validate_plan(raw: object, mode: str, default: Dict[str, object]) -> Tuple[
        Dict[str, object], List[Dict[str, str]]]:
    """Whitelist each field of the model's draft. A field outside the
    whitelist or past its cap is replaced by the default plan's value and
    the replacement is recorded; it is never repaired by guessing."""
    subs: List[Dict[str, str]] = []

    def sub(field: str, reason: str) -> None:
        subs.append({"field": field, "reason": reason})

    if not isinstance(raw, dict):
        sub("*", "계획이 JSON 객체가 아님")
        return json.loads(json.dumps(default)), subs
    allowed = reviewer_keys(mode)
    plan = json.loads(json.dumps(default))

    reviewers = raw.get("reviewers")
    if isinstance(reviewers, list) and reviewers:
        names = list(dict.fromkeys(str(item).strip().upper() for item in reviewers))
        if any(name not in allowed for name in names):
            sub("reviewers", "목록 밖 검토자: %s (허용 %s)" % (
                ",".join(name for name in names if name not in allowed), "/".join(allowed)))
        elif not {"A", "B"} <= set(names):
            # Two independent reviews are the minimum disagreement needs,
            # and B alone owns the statistical checks.
            sub("reviewers", "A와 B는 생략할 수 없음")
        else:
            plan["reviewers"] = [key for key in allowed if key in names]
    elif reviewers is not None:
        sub("reviewers", "배열이 아니거나 비어 있음")

    focus = raw.get("focus")
    if isinstance(focus, dict):
        for key in plan["reviewers"]:
            value = focus.get(key)
            if value is None:
                continue
            lenses = reviewer_lenses(key, mode)
            items = list(dict.fromkeys(str(item).strip() for item in value)) \
                if isinstance(value, list) else []
            if not items or len(items) > MAX_FOCUS or any(item not in lenses for item in items):
                sub("focus.%s" % key, "허용 렌즈 %s 중 1~%d개가 아님: %s" % (
                    "/".join(lenses), MAX_FOCUS, _clip(value, 80)))
            else:
                plan["focus"][key] = items
    elif focus is not None:
        sub("focus", "객체가 아님")

    criteria = raw.get("design_criteria")
    if isinstance(criteria, dict):
        for key in plan["reviewers"]:
            value = criteria.get(key)
            if value is None:
                continue
            items = list(dict.fromkeys(str(item).strip() for item in value)) \
                if isinstance(value, list) else None
            if items is None or len(items) > MAX_CRITERIA or any(
                    item not in DESIGN_CRITERIA for item in items):
                sub("design_criteria.%s" % key, "허용 기준 %s 중 %d개 이하가 아님: %s" % (
                    "/".join(DESIGN_CRITERIA), MAX_CRITERIA, _clip(value, 80)))
            else:
                plan["design_criteria"][key] = items
    elif criteria is not None:
        sub("design_criteria", "객체가 아님")
    for key in list(plan["focus"]):
        if key not in plan["reviewers"]:
            plan["focus"].pop(key)
            plan["design_criteria"].pop(key, None)

    fields = raw.get("fields")
    if fields is not None:
        items = list(dict.fromkeys(str(item).strip() for item in fields)) \
            if isinstance(fields, list) else None
        if not items or len(items) > MAX_FIELDS or any(item not in FIELDS for item in items):
            sub("fields", "허용 분야 중 1~%d개가 아님: %s" % (MAX_FIELDS, _clip(fields, 80)))
        else:
            plan["fields"] = items

    rebuttal = raw.get("rebuttal")
    if isinstance(rebuttal, bool):
        plan["rebuttal"] = rebuttal
    elif rebuttal is not None:
        sub("rebuttal", "true/false가 아님")

    sections = raw.get("priority_sections")
    if sections is not None:
        items = list(dict.fromkeys(str(item).strip() for item in sections)) \
            if isinstance(sections, list) else None
        if items is None or len(items) > MAX_SECTIONS or any(
                item not in SECTION_LABELS for item in items):
            sub("priority_sections", "허용 섹션 중 %d개 이하가 아님: %s" % (
                MAX_SECTIONS, _clip(sections, 80)))
        else:
            plan["priority_sections"] = items
    plan["reason"] = _clip(raw.get("reason")) or default["reason"]
    return plan, subs


def plan_prompt(mode: str, pre: Dict[str, object], reading: Dict[str, object],
                auto_fields: Sequence[str], chars: int) -> str:
    designs = ", ".join("%s(%d회)" % (row["design"], row.get("hits", 0))
                        for row in pre.get("designs", [])) or "감지 없음"
    absent = ", ".join("%s %s" % (row["id"], row["label"])
                       for row in pre.get("report_checks", [])
                       if row.get("status") == "absent") or "없음"
    sections = ", ".join(dict.fromkeys(
        "%s(p.%s-%s)" % (row["name"], row["start_page"], row["end_page"])
        for row in pre.get("sections", []))) or "식별 안 됨"
    paper_map = "\n".join("- %s: %s" % (MAP_LABELS[key], (reading.get("map") or {}).get(key)
                                        or "확인 불가") for key in MAP_KEYS)
    options = {
        "reviewers": "/".join(reviewer_keys(mode)) + " (A와 B는 필수)",
        "focus": {key: list(reviewer_lenses(key, mode)) for key in reviewer_keys(mode)},
        "design_criteria": {key: "%s 중 %d개 이하" % ("/".join(DESIGN_CRITERIA), MAX_CRITERIA)
                            for key in reviewer_keys(mode)},
        "fields": list(FIELDS),
        "priority_sections": list(SECTION_LABELS),
    }
    return (
        "당신은 '총괄 편집장'이다. 아래 원고 요약을 보고 이번 검토 계획을 정한다. "
        "선택지 밖의 값은 코드가 버리고 기본 계획으로 대체한다.\n"
        "<원고 요약>\n- 검토 모드: %s\n- 분량: %d쪽, 약 %d자\n- 감지된 설계: %s\n"
        "- 키워드 분야: %s\n- 보고 점검표 부재 항목: %s\n- 섹션: %s\n</원고 요약>\n"
        "<원고 분석가 지도>\n%s\n</원고 분석가 지도>\n"
        "<선택지>\n%s\n- 검토자별 focus는 1~%d개, fields는 1~%d개, priority_sections는 %d개 이하, "
        "rebuttal은 true/false\n</선택지>\n"
        "rebuttal은 감수자가 근거 부족으로 다수 탈락시킬 것으로 보이는 쟁점 많은 원고에만 true, "
        "그 밖에는 false.\n"
        "반드시 JSON 객체만 출력하라:\n"
        '{"reviewers":["A","B","C"],"focus":{"B":["methods"]},"design_criteria":{"B":["experiment"]},'
        '"fields":["%s"],"rebuttal":false,"priority_sections":["method"],"reason":"한 문장"}'
    ) % (mode, int(pre.get("page_count") or 0), chars, designs,
         ", ".join(auto_fields) or "없음", absent, sections, paper_map,
         json.dumps(options, ensure_ascii=False), MAX_FOCUS, MAX_FIELDS, MAX_SECTIONS,
         next(iter(FIELDS)))


def directive(plan: Dict[str, object], key: str, mode: str) -> str:
    """Reviewer prompt block for the adopted plan; empty when the plan is
    the reviewer's default focus with no criteria and no sections."""
    focus = plan.get("focus", {}).get(key) or list(reviewer_lenses(key, mode))
    criteria = plan.get("design_criteria", {}).get(key) or []
    sections = plan.get("priority_sections") or []
    lines = []
    if focus != list(reviewer_lenses(key, mode)):
        lines.append("- 중점 관점: %s" % ", ".join(focus))
    for name in criteria:
        label, text = DESIGN_CRITERIA[name]
        lines.append("- 설계별 기준(%s): %s" % (label, text))
    if sections:
        lines.append("- 우선 점검 섹션: %s" % ", ".join(
            "%s(%s)" % (SECTION_LABELS[name], name) for name in sections))
    if not lines:
        return ""
    return ("<총괄 편집장 지시>\n%s\n- 지시는 중점일 뿐이다. 담당 관점의 다른 문제도 놓치지 않는다.\n"
            "</총괄 편집장 지시>" % "\n".join(lines))


# -- 2. targeted re-review -------------------------------------------------------

def _reviewer_key(review: ReviewArtifact) -> str:
    return str(review.metadata.get("reviewer", "")).split("-")[0]


def rereview_candidate(reviews: Sequence[ReviewArtifact], pre: Dict[str, object],
                       plan: Dict[str, object], paper: Paper) -> Optional[Dict[str, object]]:
    """Deterministic choice of the one re-review (None = no call):
    1) a major finding left at low confidence, 2) a verify finding,
    3) a design check absent from the text that no reviewer raised."""
    used = set(plan.get("reviewers") or ())
    rows = [(review, row) for review in reviews if review.agent_id in REVIEWER_LENSES
            and _reviewer_key(review) in used and not review.metadata.get("secondary")
            for row in review.observations]
    for rank, test in (("weak_major", lambda o: o.severity == "major" and o.confidence == "low"),
                       ("verify", lambda o: o.severity == "verify")):
        for review, row in rows:
            pages = [page for page in row.pages if page in paper.page_texts]
            if row.evidence_kind in ABSENCE_KINDS or not pages or not test(row):
                continue
            return {
                "kind": "weak_important", "rule": rank, "reviewer": _reviewer_key(review),
                "lens": review.agent_id, "target_id": row.observation_id, "pages": pages,
                "question": "다음 쟁점의 근거를 이 페이지에서 다시 확인하고, 근거가 있으면 "
                            "인용문과 함께 판단을 확정하라: %s" % row.claim,
                "reason": "중요하지만 근거가 약한 쟁점(%s, 확신도 %s)" % (row.severity, row.confidence),
            }
    raised = {row.check_id for _, row in rows if row.evidence_kind in ABSENCE_KINDS}
    for design in pre.get("designs", []):
        name = design.get("design")
        missing = [row for row in pre.get("report_checks", [])
                   if row.get("status") == "absent" and name in (row.get("designs") or [])
                   and row["id"] not in raised]
        pages = [page for page in design.get("pages", []) if page in paper.page_texts][:4]
        if name in DESIGN_CRITERIA and missing and pages and "B" in used:
            label, text = DESIGN_CRITERIA[name]
            return {
                "kind": "missed_design", "rule": name, "reviewer": "B", "lens": "methods",
                "target_id": "", "pages": pages,
                "question": "%s(%s)으로 이 페이지를 다시 점검하라. 보고되지 않은 항목: %s" % (
                    label, text, ", ".join("%s %s" % (row["id"], row["label"]) for row in missing)),
                "reason": "검토자가 다루지 않은 설계 기준(%s)" % label,
            }
    return None


def merge_rereview(reviews: List[ReviewArtifact], outcome_rows, candidate: Dict[str, object],
                   paper: Paper) -> Tuple[List[ReviewArtifact], Dict[str, object]]:
    """Apply the re-review rows like ordinary observations: dedup among
    themselves, the mechanical audit rule, then against existing rows. A
    row matching the weak target replaces it; one matching any other
    existing row is dropped as a duplicate; the rest are added."""
    rows, merges = dedup_rows(list(outcome_rows))
    numbered = [("N%d" % index, None, obs) for index, (_, obs, _) in enumerate(rows, 1)]
    dropped = mechanical_audit(numbered, paper)
    record = {"added": [], "replaced": [], "duplicates": [], "audit_dropped": [],
              "dedup": merges}
    by_lens: Dict[str, List[Observation]] = {}
    for index, (lens, obs, _) in enumerate(rows, 1):
        if "N%d" % index in dropped:
            record["audit_dropped"].append(obs.observation_id)
            continue
        target = None
        duplicate = False
        for review in reviews:
            for existing in review.observations:
                if not similar(obs, existing):
                    continue
                if existing.observation_id == candidate.get("target_id"):
                    target = (review, existing)
                else:
                    duplicate = True
        if target and not duplicate:
            review, existing = target
            review.observations = [row for row in review.observations if row is not existing]
            record["replaced"].append({"from": existing.observation_id,
                                       "to": obs.observation_id})
        elif duplicate:
            record["duplicates"].append(obs.observation_id)
            continue
        else:
            record["added"].append(obs.observation_id)
        by_lens.setdefault(lens, []).append(obs)
    for review in reviews:
        if review.agent_id in by_lens and _reviewer_key(review) == candidate["reviewer"] \
                and not review.metadata.get("secondary"):
            review.observations = list(review.observations) + by_lens.pop(review.agent_id)
    if by_lens:  # lens not present in this run's artifacts
        for lens, items in by_lens.items():
            reviews.append(ReviewArtifact(lens, TITLE, "", metadata={
                "reviewer": candidate["reviewer"], "chief_rereview": True},
                observations=items))
    return reviews, record


# -- 3. chief letter -----------------------------------------------------------

def letter_prompt(decision: str, majors: Sequence[str], numbered, disagreements) -> str:
    lines = ["%s | %s | %s/%s | %s | %s | \"%s\"" % (
        obs.observation_id, title, obs.severity, obs.confidence, obs.claim,
        " ".join("[p.%d]" % page for page in obs.pages) or "부재 지적(%s)" % obs.check_id,
        _clip(obs.evidence_quote, 120)) for title, obs in numbered]
    conflicts = ["D%d %s: %s" % (
        index, " ".join("[p.%d]" % page for page in row.get("pages", [])),
        " / ".join("%s(%s) %s" % (item.get("agent"), item.get("severity"),
                                  _clip(item.get("claim"), 120))
                   for item in row.get("items", [])))
        for index, row in enumerate(disagreements or [], 1)]
    return (
        "당신은 '총괄 편집장'이다. 검증을 통과한 관찰만으로 편집장 총평을 쓴다.\n"
        "규칙: 각 항목은 한 문장이고, 문장마다 [p.N] 또는 관찰 ID를 붙인다. 아래 목록에 없는 "
        "수치·문헌·사실은 쓰지 않는다. 판정은 코드가 정한 '%s'이며 바꾸지 않는다. 다른 판정이 "
        "타당하다고 보면 proposed_decision에 근거(관찰 ID)와 함께 제안만 한다.\n"
        "<판정 근거(규칙)>\n%s\n</판정 근거(규칙)>\n"
        "<관찰 목록 (ID | 심사위원 | 심각도/확신도 | 판단 | 페이지 | 인용)>\n%s\n</관찰 목록>\n"
        "<심사위원 간 불일치>\n%s\n</심사위원 간 불일치>\n"
        "반드시 JSON 객체만 출력하라:\n"
        '{"summary":[{"text":"판정 근거 요약 한 문장 [p.N]","refs":["관찰ID"]}],'
        '"top_revisions":[{"text":"가장 중요한 수정 한 문장","refs":["관찰ID"]}],'
        '"disagreements":[{"text":"이견 정리 한 문장","refs":["관찰ID"]}],'
        '"proposed_decision":null}'
        "  (top_revisions는 최대 3개, proposed_decision은 null 또는 "
        '{"decision":"%s","reason":"한 문장","refs":["관찰ID"]})'
    ) % (decision, "\n".join("- " + item for item in majors) or "- 검증된 중대 문제 없음",
         "\n".join(lines) or "(없음)", "\n".join(conflicts) or "(없음)",
         "|".join(DECISION_RANK))


def _sources(refs: Sequence[str], obs_by_id: Dict[str, Observation],
             pages: Sequence[int], paper: Paper) -> str:
    parts = []
    for ref in refs:
        obs = obs_by_id[ref]
        parts.extend((obs.claim, obs.evidence_quote, obs.impact, obs.action))
    parts.extend(paper.page_texts.get(page, "") for page in pages)
    return "\n".join(parts)


def check_sentence(text: str, refs: Sequence[str], obs_by_id: Dict[str, Observation],
                   paper: Paper, manuscript: str) -> Tuple[bool, str]:
    """(kept, reason). Kept only with a valid [p.N] or a known observation
    id, no invalid page, and every number / literature citation present in
    the cited observations or pages."""
    pages = [int(value) for value in _PAGE_REF.findall(text)]
    if any(page not in paper.page_texts for page in pages):
        return False, "원고에 없는 페이지 인용"
    inline = [value for value in _OBS_ID.findall(text) if value in obs_by_id]
    refs = list(dict.fromkeys([ref for ref in refs if ref in obs_by_id] + inline))
    if not pages and not refs:
        return False, "근거([p.N] 또는 관찰 ID) 없음"
    source = _sources(refs, obs_by_id, pages, paper)
    for ref in refs:
        source += "\n" + " ".join(str(page) for page in obs_by_id[ref].pages)
    plain = _OBS_ID.sub(" ", _PAGE_REF.sub(" ", text))
    for name, year in _LIT_CITE.findall(plain):
        if not re.search(re.escape(name) + r".{0,60}" + year, manuscript, re.S):
            return False, "원고에 없는 문헌: %s(%s)" % (name, year)
    for value in _NUMBER.findall(plain):
        if re.fullmatch(r"\d", value):
            continue  # single-digit counts and ordinals ("수정 3개")
        if value not in source and value.lstrip("0") not in source:
            return False, "근거에 없는 수치: %s" % value
    return True, ""


def validate_letter(raw: object, decision: str, obs_by_id: Dict[str, Observation],
                    paper: Paper) -> Tuple[Dict[str, object], List[Dict[str, str]]]:
    manuscript = "\n".join(paper.page_texts[page] for page in sorted(paper.page_texts))
    removed: List[Dict[str, str]] = []
    letter: Dict[str, object] = {key: [] for key in MAX_LETTER_ITEMS}
    letter["proposed_decision"] = None
    if not isinstance(raw, dict):
        removed.append({"section": "*", "text": "", "reason": "JSON 객체가 아님"})
        return letter, removed

    def keep(section: str, item) -> Optional[Dict[str, object]]:
        if isinstance(item, str):
            item = {"text": item, "refs": []}
        if not isinstance(item, dict):
            return None
        text = " ".join(str(item.get("text", "")).split())
        refs = [str(ref) for ref in item.get("refs", [])] if isinstance(
            item.get("refs"), list) else []
        refs = [ref for ref in dict.fromkeys(refs) if ref in obs_by_id]
        kept_sentences = []
        for position, sentence in enumerate(part for part in _SENTENCE.split(text) if part):
            # Only the first sentence may rely on the item's refs; later
            # ones need their own [p.N] or observation id.
            ok, reason = check_sentence(sentence, refs if position == 0 else [],
                                        obs_by_id, paper, manuscript)
            if ok:
                kept_sentences.append(sentence)
            else:
                removed.append({"section": section, "text": sentence, "reason": reason})
        if not kept_sentences:
            return None
        # Pages of the cited (validated) observations, shown with the item.
        pages = sorted({page for ref in refs for page in obs_by_id[ref].pages})
        return {"text": " ".join(kept_sentences), "refs": refs, "pages": pages}

    for section, cap in MAX_LETTER_ITEMS.items():
        items = raw.get(section) if isinstance(raw.get(section), list) else []
        for item in items:
            if len(letter[section]) >= cap:
                removed.append({"section": section, "text": _clip(item, 120),
                                "reason": "상한 %d개 초과" % cap})
                continue
            row = keep(section, item)
            if row:
                letter[section].append(row)
    proposal = raw.get("proposed_decision")
    if isinstance(proposal, dict):
        value = str(proposal.get("decision", "")).strip()
        row = keep("proposed_decision", {"text": proposal.get("reason", ""),
                                         "refs": proposal.get("refs", [])})
        if value not in DECISION_RANK:
            removed.append({"section": "proposed_decision", "text": value,
                            "reason": "허용 판정이 아님"})
        elif value == decision:
            pass  # agrees with the rule: nothing to show
        elif not row or not row["refs"]:
            removed.append({"section": "proposed_decision", "text": value,
                            "reason": "관찰 ID 근거 없음"})
        else:
            letter["proposed_decision"] = {"decision": value, "reason": row["text"],
                                           "refs": row["refs"]}
    return letter, removed


def template_letter(major_rows) -> Dict[str, object]:
    """Deterministic letter when the LLM letter did not run."""
    def pages(obs):
        return " ".join("[p.%d]" % page for page in obs.pages)
    return {
        "summary": [], "disagreements": [], "proposed_decision": None,
        "top_revisions": [{"text": ("%s %s" % (obs.action or obs.claim, pages(obs))).strip(),
                           "refs": [obs.observation_id], "pages": list(obs.pages)}
                          for _, obs in major_rows[:3]],
    }


def render_letter(record: Dict[str, object]) -> str:
    letter = record.get("letter") or {}
    decision = record.get("decision", "")

    def items(rows, numbered=False):
        lines = []
        for index, row in enumerate(rows, 1):
            shown = set(int(page) for page in _PAGE_REF.findall(row["text"]))
            cites = " ".join("[p.%d]" % page for page in row.get("pages", [])
                             if page not in shown)
            refs = " (관찰 %s%s)" % (", ".join(row["refs"]), " " + cites if cites else "") \
                if row.get("refs") else ""
            lines.append(("%d. " % index if numbered else "- ") + row["text"] + refs)
        return "\n".join(lines)

    parts = ["판정(규칙 기반): '%s'%s" % (decision, "" if record.get("status") == "completed"
                                         else " — 편집장 총평 LLM 단계 %s, 규칙 요약만 표시"
                                         % record.get("status_label", SKIPPED))]
    if letter.get("summary"):
        parts.append("## 판정 근거 요약\n" + items(letter["summary"]))
    parts.append("## 가장 중요한 수정 3개\n" + (items(letter.get("top_revisions", []), True)
                                           or "- 검증된 중대 수정 사항 없음"))
    if letter.get("disagreements"):
        parts.append("## 심사위원 간 이견\n" + items(letter["disagreements"]))
    proposal = letter.get("proposed_decision")
    if proposal:
        parts.append("## 편집장 조정 제안\n- 제안 판정: '%s' (공식 판정 '%s'은 그대로 둔다). %s "
                     "(관찰 %s)" % (proposal["decision"], decision, proposal["reason"],
                                   ", ".join(proposal["refs"])))
    if record.get("removed"):
        parts.append("_근거 검증으로 제거된 문장 %d개 (chief_letter.json 참조)_"
                     % len(record["removed"]))
    return "# 편집장 총평\n\n" + "\n\n".join(parts) + "\n"


# -- 4. deterministic orchestration -----------------------------------------------

class ChiefOrchestrator:
    """Stage runner for the chief stages: one retry on a stage failure,
    then '미수행' (never on the call cap or a cross CLI failure, which do
    not improve on a retry and must not switch model)."""

    def __init__(self, llm, mode: str, profile: str, cross_models: Optional[dict] = None):
        self.llm = llm
        self.mode = mode
        self.profile = profile
        self.cross_models = cross_models  # pipeline.cross_stage_models or None
        self.skipped: List[dict] = []
        self.attempts: Dict[str, int] = {}

    def assign(self, stage: str, model: str) -> None:
        if self.cross_models is not None:
            self.cross_models[stage] = model

    def run(self, stage: str, fn: Callable[[], object]) -> Tuple[bool, object]:
        for attempt in (1, 2):
            self.attempts[stage] = attempt
            try:
                with self.llm.stage(stage):
                    return True, fn()
            except CallBudgetExceeded as exc:
                reason = "model_failure" if isinstance(exc, ModelCallFailed) else "call_limit"
                self.skipped.append(skipped_stage(stage, TITLE, reason=reason))
                return False, None
            except (RuntimeError, OSError, TimeoutError) as exc:
                if attempt == 2:
                    self.skipped.append(skipped_stage(
                        stage, "%s: %s" % (TITLE, type(exc).__name__), reason="stage_failure"))
                    return False, None
        return False, None

    # 1 ---------------------------------------------------------------------
    def plan(self, pre, reading, auto_fields, paper: Paper, cache_path) -> Dict[str, object]:
        default = default_plan(self.mode, pre, auto_fields)
        if cache_path.exists():
            return json.loads(cache_path.read_text(encoding="utf-8"))
        chars = sum(len(text) for text in paper.page_texts.values())
        prompt = plan_prompt(self.mode, pre, reading, auto_fields, chars)
        ok, raw = self.run("chief_plan", lambda: self.llm.chat(
            TITLE, prompt, max_tokens=600, json_mode=True))
        draft = None
        if ok:
            try:
                draft = _json_object(raw)
            except (ValueError, TypeError):
                draft = None
        adopted, subs = validate_plan(draft, self.mode, default) if ok else (default, [])
        if ok and draft is None:
            subs = [{"field": "*", "reason": "유효한 JSON 객체가 아님"}]
        record = {
            "status": "completed" if ok else SKIPPED,
            "attempts": self.attempts.get("chief_plan", 0),
            "llm_draft": draft if ok else None, "raw_excerpt": _clip(raw, 600) if ok else "",
            "default": default, "adopted": adopted, "substitutions": subs,
            "digest": _digest(adopted),
        }
        if ok:
            cache_path.write_text(json.dumps(record, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
        return record

    # 2 ---------------------------------------------------------------------
    def rereview(self, reviews, paper, pre, reading, plan, fields, cache_path,
                 model_for: Optional[Callable[[str], str]] = None):
        candidate = rereview_candidate(reviews, pre, plan, paper)
        record = {"status": "not_needed", "candidate": candidate, "calls": 0}
        if candidate is None:
            return reviews, record
        if cache_path.exists():
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            outcome_rows = [(row["lens"], Observation(**row["observation"]), row["refs"])
                            for row in cached["rows"]]
            record.update(status="completed", calls=0, cached=True)
        else:
            stage = "chief_rereview"
            if model_for:
                self.assign(stage, model_for(candidate["reviewer"]))
            agent = ReviewerAgent(self.llm, candidate["reviewer"], mode=self.mode,
                                  profile=self.profile, fields=fields,
                                  directive=("<총괄 편집장 재검토 지시>\n- %s\n- 지시 사유: %s\n"
                                             "</총괄 편집장 재검토 지시>" % (
                                                 candidate["question"], candidate["reason"])))
            ok, outcome = self.run(stage, lambda: agent.review(
                paper, pre, reading, pages=candidate["pages"], allow_repair=False))
            if not ok or outcome["skipped_chunks"]:
                if ok:
                    self.skipped.append(skipped_stage(stage, TITLE))
                record.update(status=SKIPPED)
                return reviews, record
            outcome_rows = outcome["rows"]
            record.update(status="completed", calls=outcome["llm_calls"],
                          validation_failures=agent.validation_failures)
            cache_path.write_text(json.dumps({"rows": [
                {"lens": lens, "observation": obs.as_dict(), "refs": refs}
                for lens, obs, refs in outcome_rows]}, ensure_ascii=False, indent=2),
                encoding="utf-8")
        reviews, merged = merge_rereview(reviews, outcome_rows, candidate, paper)
        record["result"] = merged
        return reviews, record

    # 3 ---------------------------------------------------------------------
    def letter(self, reviews, decision, majors, disagreements, paper, dismissed,
               cache_path) -> Dict[str, object]:
        dismissed = set(dismissed)
        numbered = [(review.title, obs) for review in reviews for obs in review.observations
                    if obs.observation_id not in dismissed]
        major_rows = [(title, obs) for title, obs in numbered if obs.severity == "major"
                      and obs.confidence in {"high", "medium"}]
        obs_by_id = {obs.observation_id: obs for _, obs in numbered}
        base = {"decision": decision, "decision_source": "deterministic_decision",
                "observation_count": len(numbered)}
        if not numbered:
            # Nothing to cite: no call (every sentence would be removed).
            return dict(base, status="not_needed", status_label="생략(관찰 없음)",
                        letter=template_letter([]), removed=[])
        if cache_path.exists():
            return json.loads(cache_path.read_text(encoding="utf-8"))
        order = {"major": 0, "minor": 1, "verify": 2, "strength": 3}
        numbered.sort(key=lambda row: order.get(row[1].severity, 4))
        prompt = letter_prompt(decision, majors, numbered[:LETTER_OBS_LIMIT], disagreements)
        ok, raw = self.run("chief_letter", lambda: self.llm.chat(
            TITLE, prompt, max_tokens=900, json_mode=True))
        if not ok:
            return dict(base, status=SKIPPED, status_label=SKIPPED,
                        letter=template_letter(major_rows), removed=[])
        try:
            draft = _json_object(raw)
        except (ValueError, TypeError):
            draft = None
        letter, removed = validate_letter(draft, decision, obs_by_id, paper)
        if not any(letter[key] for key in MAX_LETTER_ITEMS):
            letter["top_revisions"] = template_letter(major_rows)["top_revisions"]
        record = dict(base, status="completed", letter=letter, removed=removed,
                      raw_excerpt=_clip(raw, 600))
        cache_path.write_text(json.dumps(record, ensure_ascii=False, indent=2),
                              encoding="utf-8")
        return record
