"""'편집 감수자' (v2 stage 4): audit, verification, disagreement resolution
and revision suggestions in one call (+1 JSON repair).

The inputs are deterministic: every validated observation (as O* ids),
`collect_verification_targets` (V*), `detect_disagreements` (D*) and the
pages those cite. The model only judges; each part of its output is
applied or rejected mechanically:

- audit[keep/downgrade/drop]: downgrade lowers confidence to 'low' (the
  observation id excludes confidence, so human verdicts keyed on it still
  match, and a low-confidence major no longer drives the verdict); drop
  removes the row from the report. Unknown ids or empty reasons = keep.
- verify[V*]: major/minor become new observations that must pass
  `validate_observations` on the target's pages (legacy
  `verification_round` artifact).
- disagreement[D*]: rendered in DISAGREEMENT_PROMPT's controlled format; a
  missing or undecided cluster is '판단 보류', which keeps the Iron Rule.
- revisions: `validate_revisions` (schema + specificity gate), O* links
  mapped back to observation ids.
"""

import json
import re
from typing import Dict, List, Optional, Sequence, Tuple

from ..budget import CallBudgetExceeded, ModelCallFailed
from ..models import ABSENCE_KINDS, Observation, Paper, ReviewArtifact
from ..observations import (
    _json_object, classify_validation_error, has_chinese_language, merge_observations,
    render_observations, validate_observations, validate_revisions,
)
from ..prompts import BASE_SYSTEM, EDITORIAL_PROMPT, EDITORIAL_PROMPT_V3
from ..knowledge.prompt_context import editorial_context
from ..limitations import normalize_assessments
from ..report_checks import term_defined_pages
from .reader_agent import _PAGE_MARK
from .reviewer_agents import _limited, _map_text

AUDIT_ACTIONS = {"keep", "downgrade", "drop"}
VERDICTS = {"major", "minor", "resolved", "verify"}
RESOLUTIONS = {
    "first": "A 리뷰어 판단 지지", "second": "B 리뷰어 판단 지지",
    "both": "둘 다 부분적으로 타당", "undecided": "판단 보류",
}
LOCAL_PAGE_CHARS = 4500
FULL_PAGE_CHARS = 40000
# A page only an observation cites is shown as the window around its quote.
QUOTE_WINDOW = {"local": 500, "full": 900}
TITLE = "편집 감수자"

LOCAL_REVISION_PROMPT = (
    "로컬 수정안은 다음 축소 JSON만 출력한다: "
    "{\"obs_id\":\"O1\",\"priority\":\"critical|important|optional\","
    "\"proposed_text\":\"대체 문장\"} 또는 "
    "{\"obs_id\":\"O1\","
    "\"analysis_direction\":\"원고 자료만 이용한 구체적 분석 방향\"}. "
    "priority는 심각도 규칙의 기본값과 다를 때만 쓰고 생략할 수 있다. "
    "대상 O*는 목록에서 고르고, rewrite는 원고에 넣을 구체적 대체 문장으로 쓴다. "
    "분석 방향은 원고에 이미 있는 변수·S*·표/그림을 구체적으로 지칭한다. "
    "필요한 경우 limitation_id만 추가할 수 있다. target, evidence, 인용, 페이지, 유형, 이유 등 다른 필드는 출력하지 않는다. "
    "최대 6개이며 수정 제안이 없으면 빈 배열로 둔다."
)


def _local_problem_type(text: str) -> str:
    value = text.casefold()
    rules = (
        ("overclaim", ("인과", "과장", "초과", "일반화", "단정", "causal", "overclaim")),
        ("scope_mismatch", ("범위", "표본", "대표", "외적 타당", "scope", "generaliz")),
        ("missing_report", ("미보고", "보고하지", "누락", "보고 여부", "missing report")),
        ("design_issue", ("설계", "측정", "신뢰도", "타당도", "표집", "분석 방법", "design")),
        ("terminology", ("용어", "개념 정의", "정의가", "terminolog", "개념 혼동")),
    )
    return next((kind for kind, words in rules if any(word in value for word in words)), "other")


def _local_domain(text: str, lens: str) -> str:
    value = text.casefold()
    if lens == "industry":
        if any(word in value for word in ("광고", "브랜드", "마케팅", "advertis")):
            return "advertising_marketing"
        if any(word in value for word in ("플랫폼", "알고리즘", "추천", "platform", "algorithm")):
            return "platform_algorithm"
        return "effects_journalism"
    if any(word in value for word in ("광고", "브랜드", "마케팅", "advertis")):
        return "advertising_marketing"
    if any(word in value for word in ("플랫폼", "알고리즘", "추천", "platform", "algorithm")):
        return "platform_algorithm"
    if any(word in value for word in ("뉴스", "언론", "저널리즘", "보도", "journalism")):
        return "effects_journalism"
    return "communication_theory"


def _citation(pages: Sequence[int]) -> str:
    pages = sorted(set(pages))
    if not pages:
        return "원고 전체"
    return "p.%d" % pages[0] if len(pages) == 1 else "pp.%d-%d" % (pages[0], pages[-1])


def resolution_content(clusters: Sequence[dict], resolved: Dict[str, dict]) -> str:
    """Controlled-format text read by `unresolved_disagreement_count`."""
    blocks = []
    for index, cluster in enumerate(clusters, start=1):
        row = resolved.get("D%d" % index, {})
        label = RESOLUTIONS[row.get("resolution", "undecided")]
        blocks.append("### 불일치 #%d 조정 %s\n- 판정: %s\n- 근거: %s" % (
            index, _citation(cluster["pages"]), label,
            row.get("reason") or "편집 감수자가 판정하지 않음"))
    return "\n\n".join(blocks)


def _norm(text: str) -> str:
    return " ".join(str(text).split()).casefold()


def _label_prior_limitation(row: dict, pre: Dict[str, object]) -> dict:
    row = dict(row)
    limitation_id = row.pop("limitation_id", None)
    item = next((item for item in pre.get("limitations", [])
                 if item.get("id") == limitation_id), None)
    if item is not None:
        tag = "원고 p.%s 한계에 이미 언급됨" % item.get("page", "?")
        action = str(row.get("reason", "")).strip()
        row["reason"] = tag + ("; 추가 조치: " + action if action else "")
    return row


def default_priority(obs: Optional[Observation]) -> str:
    """Rule-based revision priority; the model overrides only exceptions."""
    if obs is None or obs.evidence_kind in ABSENCE_KINDS:
        return "important"
    if obs.severity == "major" and obs.confidence != "low":
        return "critical"
    if obs.severity in {"major", "minor", "verify"}:
        return "important"
    return "optional"


_P_VALUE = re.compile(r"(?<![A-Za-z])p\s*([<=>≤≥])\s*(0?\.\d+)")
_N_VALUE = re.compile(r"[Nn]\s*=\s*(\d[\d,]*)|(\d[\d,]*)\s*명")
_SUPPORT_WORD = re.compile(r"지지|유의한|유의하게|영향을\s*미(?:쳤|친)|효과가\s*(?:있|나타)")
_NEGATED = re.compile(r"않|없|비유의|not\s+sig", re.I)


def _digits(value: str) -> int:
    return int(value.replace(",", ""))


def mechanical_audit(numbered, paper: Paper) -> Dict[str, str]:
    """Audit drops that need no judgement, keyed by O*: a quote observation
    none of whose pages is in the paper. (Repeats are already merged by
    `number`, which keys on the content-derived observation id.)"""
    return {oid: "근거 페이지가 원고에 없음 [자동]" for oid, _, obs in numbered
            if obs.evidence_kind not in ABSENCE_KINDS
            and not any(page in paper.page_texts for page in obs.pages)}


def decide_targets(targets: Sequence[dict], pre: Dict[str, object]) -> Dict[str, dict]:
    """V* verdicts reachable by comparing numbers with pre.json stats (S*)."""
    stats = pre.get("stats", [])
    decided = {}
    for index, row in enumerate(targets, start=1):
        vid = "V%d" % index
        quote = row["evidence_quote"]
        quote_ps = _P_VALUE.findall(quote)
        if quote_ps and _SUPPORT_WORD.search(quote) and not _NEGATED.search(quote) and all(
                not ((op in "<≤" and float(v) <= .05) or (op == "=" and float(v) < .05))
                for op, v in quote_ps):
            decided[vid] = {
                "target_id": vid, "verdict": "minor", "pages": list(row["pages"]),
                "evidence_quote": quote,
                "note": "자동 판정: 인용의 p값(%s)이 .05 이상인데 유의·지지로 서술 [자동]" % (
                    ", ".join("p%s%s" % pair for pair in quote_ps))}
            continue
        text = " ".join((row["claim"], quote, row["action"]))
        claimed = {_digits(a or b) for a, b in _N_VALUE.findall(text)}
        found = {_digits(m.group(1) or m.group(2)) for item in stats if item.get("kind") == "N"
                 for m in [_N_VALUE.search(item["text"])] if m}
        if claimed and len(found) == 1 and claimed <= found:
            decided[vid] = {"target_id": vid, "verdict": "resolved", "pages": [],
                            "note": "자동 판정: S* 표본수 값이 모두 %d로 일치 [자동]" % next(iter(found))}
    return decided


# -- context fit (deterministic; no model call) --------------------------------------
# A finding is dropped/downgraded when it demands something outside the
# manuscript's own type/aim/population, or says "missing X" about a term the
# manuscript defines. Every decision keeps a rule id and a [자동] reason, so
# rebuttal never reopens it and trace.json can list it.
_PRACTICAL_TYPE = re.compile(
    r"protocol|practical|practice|applied|case|trial|field|프로토콜|실무|사례|현장|적용", re.I)
_THEORY_TYPE = re.compile(r"theor|이론", re.I)
_THEORY_DEMAND = re.compile(
    r"이론적?\s*(?:틀|프레임워크?|기반|근거|토대|배경|정교화)|이론\s*(?:부재|없|결여|미흡|적\s*기여)|"
    r"theor(?:y|etical)[- ]\w*\s*(?:framework|grounding|foundation|lens|basis)|"
    r"(?:lack|absence|without)\w*\s+(?:of\s+)?(?:a\s+)?theor|theoretical\s+(?:framework|grounding|contribution)",
    re.I)
_GENERALISE = re.compile(r"일반화|외적\s*타당|대표성|generali[sz]|external\s+validity|representative", re.I)
_OWN_GENERAL_CLAIM = re.compile(
    r"일반화(?:할|될|가능)|모든\s|보편|generali[sz]\w*\s+to|applies?\s+to\s+all|universal", re.I)
_SCOPE_CANDIDATE = re.compile(
    r"일반화|외적\s*타당|대표성|범위|표본|모집단|지역|맥락|적용\s*범위|"
    r"generaliz|external\s+validity|representative|scope|population|contextualiz", re.I)
_SCOPE_ASSERTION = re.compile(
    r"\b(?:all|every|universal|generaliz\w*\s+to|appl(?:y|ies)\s+to\s+all|"
    r"the\s+population|society\s+as\s+a\s+whole)\b|모든\s*(?:(?:한국|국내)\s*)?(?:사람|이용자|소비자|집단|국민|독자)|"
    r"전국(?:의|적|민)|한국\s*(?:사회|전체)|사회\s*전반|일반화(?:할\s*수\s*있|가능하)", re.I)
_BOUNDED_SCOPE = re.compile(
    r"\b(?:convenience\s+sample|one\s+(?:city|country|platform|university|site)|"
    r"single\s+(?:city|country|platform|site)|recruited\s+(?:from|through)|"
    r"participants?\s+were|respondents?\s+were|sample\s+(?:consisted|comprised|was)|"
    r"n\s*=\s*\d{1,6})\b|편의\s*표집|한\s*(?:개|곳|곳의|개의)\s*(?:지역|국가|플랫폼|대학|기관)|"
    r"단일\s*(?:지역|국가|플랫폼|대학|기관)|(?:참여자|응답자|표본)\s*(?:는|은|를|을)\s*"
    r".{0,35}(?:모집|구성|대상)|\b\d{1,6}\s*(?:participants?|respondents?|명|개)\b", re.I)
_SCOPE_FAMILIES = {
    "sample": re.compile(r"표본|참여자|응답자|모집단|sample|participant|respondent|recruit", re.I),
    "geography": re.compile(r"지역|국가|한국|국내|해외|geograph|country|region|korea", re.I),
    "platform": re.compile(r"플랫폼|매체|틱톡|유튜브|인스타|platform|tiktok|youtube|instagram", re.I),
    "time": re.compile(r"시점|기간|횡단|종단|time\s*frame|cross.sectional|longitudinal|period", re.I),
}
_KOREA = re.compile(r"한국|국내|Korea", re.I)
_KOREAN_GENERALISATION_SCOPE = re.compile(
    r"(?:한국|국내|Korea).{0,100}(?:일반화|generali[sz]\w*|apply\s+to)|"
    r"(?:일반화|generali[sz]\w*).{0,100}(?:한국|국내|Korea)", re.I | re.S)
_KOREAN_NORM = re.compile(
    r"국내\s*(?:학술지|저널)|한국\s*(?:학술지|저널|언론학|학계|연구\s*관행)|KCI|"
    r"Korean\s+(?:journal|academic)|투고\s*규정", re.I)
_UNDEFINED = re.compile(
    r"정의(?:되지|가\s*없|하지|를\s*하지|\s*부재|\s*미흡|\s*불명)|미정의|불분명|"
    r"undefined|not\s+(?:clearly\s+)?defined|no\s+(?:clear\s+)?definition|"
    r"lack\w*\s+(?:a\s+)?(?:clear\s+)?definition", re.I)
_MISSING = re.compile(
    r"미보고|누락|보고하지|제시하지|명시하지|밝히지|missing|not\s+(?:reported|specified|described)|"
    r"fails?\s+to\s+(?:report|specify|describe)", re.I)
_QUOTED_TERM = re.compile(r"[“\"‘「『](.{2,30}?)[”\"’」』]|(?<!\w)'(.{2,30}?)'(?!\w)")
_HANGUL = re.compile(r"[가-힣]")
_LETTER = re.compile(r"[A-Za-z가-힣]")
_AIM_CUE = re.compile(
    r"목적|purpose|\baims?\b|objective|we\s+(?:seek|investigate|examine)|"
    r"this\s+(?:study|paper)\s+(?:aims|examines|investigates)", re.I)
MAX_CONTEXT_HINTS = 6


def _article_type(pre: Dict[str, object]) -> str:
    """pre['article_type'] (written by the type detector) read defensively:
    str, or a dict with type/label/id; anything else is 'unknown'."""
    value = pre.get("article_type")
    if isinstance(value, dict):
        value = value.get("type") or value.get("label") or value.get("id")
    value = value.strip() if isinstance(value, str) else ""
    return value or "unknown"


def context_profile(pre: Dict[str, object], paper: Paper) -> Dict[str, object]:
    """What the manuscript says about itself, from pre.json and its own text."""
    refs = {page for sec in pre.get("sections", []) if isinstance(sec, dict)
            and str(sec.get("name", "")).casefold() in {"references", "reference"}
            for page in range(sec.get("start_page", 1), sec.get("end_page", 0) + 1)}
    body = [page for page in sorted(paper.page_texts) if page not in refs]
    text = "\n".join(paper.page_texts[page] for page in body)
    letters = len(_LETTER.findall(text))
    korean_ms = letters > 0 and len(_HANGUL.findall(text)) / letters >= 0.05
    atype = _article_type(pre)
    practical = bool(_PRACTICAL_TYPE.search(atype)) and not _THEORY_TYPE.search(atype)
    korean_target = any(
        isinstance(row, dict) and (_HANGUL.search(str(row.get("name", "")))
                                   or re.search(r"korea", str(row.get("name", "")), re.I))
        for row in pre.get("journal_rank", []))
    aim = ""
    for page in body[:3]:
        for sentence in re.split(r"(?<=[.?!。])\s+|\n+", paper.page_texts[page]):
            if _AIM_CUE.search(sentence) and len(sentence.split()) >= 4:
                aim = " ".join(sentence.split())[:200]
                break
        if aim:
            break
    return {"article_type": atype, "practical": practical, "korean_manuscript": korean_ms,
            "korea_mentions": len(_KOREA.findall(text)), "korean_target_journal": korean_target,
            "korean_generalisation_scope": bool(_KOREAN_GENERALISATION_SCOPE.search(text)),
            "designs": [row.get("design") for row in pre.get("designs", [])
                        if isinstance(row, dict)],
            "aim": aim}


def _finding_text(obs: Observation) -> str:
    return " ".join((obs.claim, obs.impact, obs.action))


def _quoted_terms(obs: Observation) -> List[str]:
    return [a or b for a, b in _QUOTED_TERM.findall(obs.claim + " " + obs.action)]


def _neighbour_pages(obs: Observation, paper: Paper) -> List[int]:
    pages = {p + d for p in obs.pages for d in (-1, 0, 1)}
    return sorted(page for page in pages if page in paper.page_texts)


def context_fit(numbered, pre: Dict[str, object], paper: Paper,
                skip: Sequence[str] = ()) -> Tuple[Dict[str, dict], List[dict]]:
    """Returns ({O*: {action drop|downgrade, reason, rule}}, hints). Hints are
    findings whose 'missing X' term does appear nearby: not decided by code,
    passed to the editorial call as extra context."""
    profile = context_profile(pre, paper)
    decisions: Dict[str, dict] = {}
    hints: List[dict] = []
    for oid, _, obs in numbered:
        if oid in skip:
            continue
        text = _finding_text(obs)
        quote = obs.evidence_quote
        rule = action = reason = None
        if obs.evidence_kind in ABSENCE_KINDS:
            pass  # backed by an R* check; code never overrules that
        elif profile["practical"] and _THEORY_DEMAND.search(text) and not _THEORY_TYPE.search(quote):
            rule, action = "theory_demand_for_practical", "downgrade"
            reason = "논문 유형(%s)에 이론 틀을 요구하는 지적: 맥락 불일치 [자동]" % profile["article_type"]
        elif (profile["korean_generalisation_scope"]
              and _KOREA.search(text) and _GENERALISE.search(text)):
            if len(hints) < MAX_CONTEXT_HINTS:
                hints.append({"obs_id": oid, "observation_id": obs.observation_id,
                              "term": "원고의 한국 일반화 범위", "pages": obs.pages})
        elif (not profile["korean_manuscript"] and not profile["korean_target_journal"]
              and _KOREAN_NORM.search(text)):
            rule, action = "korean_norm_without_korean_target", "drop"
            reason = "한국어 원고도 한국 대상 저널도 아님: 국내 학술지 규범 요구는 맥락 불일치 [자동]"
        elif (profile["practical"] and _GENERALISE.search(text)
              and (not _KOREA.search(text) or profile["korean_generalisation_scope"])
              and not _OWN_GENERAL_CLAIM.search(quote)):
            rule, action = "generalisation_for_practical", "downgrade"
            reason = "원고가 주장하지 않은 집단으로의 일반화 요구(유형 %s): 맥락 불일치 [자동]" % (
                profile["article_type"])
        elif _UNDEFINED.search(text):
            pages = _neighbour_pages(obs, paper)
            for term in dict.fromkeys(_quoted_terms(obs)):
                found = term_defined_pages(term, paper.page_texts, pages)
                if found:
                    rule, action = "term_defined_in_manuscript", "drop"
                    reason = "원고 p.%d가 '%s'를 이미 정의함 [자동]" % (found[0], term)
                    break
        elif _MISSING.search(text):
            pages = _neighbour_pages(obs, paper)
            for term in dict.fromkeys(_quoted_terms(obs)):
                hit = [p for p in pages if term.casefold() in " ".join(
                    paper.page_texts[p].split()).casefold()]
                if hit and len(hints) < MAX_CONTEXT_HINTS:
                    hints.append({"obs_id": oid, "observation_id": obs.observation_id,
                                  "term": term, "pages": hit})
                    break
        if action:
            decisions[oid] = {"action": action, "reason": reason, "rule": rule}
    if pre.get("scope_guard"):
        scoped = [(oid, obs) for oid, _, obs in numbered
                  if _SCOPE_CANDIDATE.search(_finding_text(obs))
                  and obs.evidence_kind not in ABSENCE_KINDS and oid not in skip]
        limitation_rows = list(pre.get("limitations", []) or [])
        limitation_text = [(row, str(row.get("text", ""))) for row in limitation_rows
                           if isinstance(row, dict)]
        candidates = []
        full_text = "\n".join(str(text) for text in paper.page_texts.values())
        for oid, obs in scoped:
            quote = " ".join(str(obs.evidence_quote or "").split())
            quote_source = any(page in paper.page_texts and quote and
                               quote.casefold() in " ".join(str(paper.page_texts[page]).split()).casefold()
                               for page in obs.pages)
            if not quote_source or len(quote.split()) < 5:
                decisions[oid] = {"action": "drop", "rule": "scope_claim_without_page_quote",
                                  "reason": "범위·일반화 지적에 원문 페이지의 구체 인용이 없어 제외 [자동]"}
                continue
            if not _SCOPE_ASSERTION.search(quote) or not _BOUNDED_SCOPE.search(full_text):
                decisions[oid] = {"action": "drop", "rule": "scope_overreach_not_demonstrated",
                                  "reason": "인용한 주장과 자료 범위의 구체적 불일치가 확인되지 않아 제외 [자동]"}
                continue
            finding_text = _finding_text(obs)
            matched_limit = None
            for row, text in limitation_text:
                families = [key for key, rx in _SCOPE_FAMILIES.items() if rx.search(finding_text)]
                if families and any(_SCOPE_FAMILIES[key].search(text) for key in families):
                    matched_limit = row
                    break
            if matched_limit is not None:
                decisions[oid] = {"action": "drop", "rule": "scope_already_acknowledged",
                                  "reason": "같은 범위 제한을 원고 p.%s 한계에서 이미 인정해 제외 [자동]" %
                                  matched_limit.get("page", "?")}
                continue
            # Prefer a finding that names a specific scope dimension and cites
            # a longer, directly supporting sentence; ties preserve source order.
            detail = sum(bool(rx.search(finding_text)) for rx in _SCOPE_FAMILIES.values())
            candidates.append((detail, min(len(quote), 500), oid))
        if candidates:
            winner = max(candidates, key=lambda row: (row[0], row[1]))[2]
            for _, _, oid in candidates:
                if oid != winner:
                    decisions[oid] = {"action": "drop", "rule": "scope_duplicate_type_limit",
                                      "reason": "같은 유형의 범위·일반화 지적 중 가장 구체적인 한 건만 유지 [자동]"}
    return decisions, hints


def context_note(profile: Dict[str, object], hints: Sequence[dict]) -> str:
    """Prompt block for the editorial call (replaces no existing field)."""
    lines = ["<맥락 점검>",
             "- 논문 유형 %s; 설계 %s; 한국어 원고 %s; 한국 대상 저널 %s%s" % (
                 profile["article_type"], ", ".join(map(str, profile["designs"])) or "미감지",
                 "예" if profile["korean_manuscript"] else "아니오",
                 "있음" if profile["korean_target_journal"] else "없음",
                 ("; 연구 목적: " + profile["aim"]) if profile["aim"] else ""),
             "- 원고의 유형·목적·표본 범위 밖의 요구(예: 실무·프로토콜 논문에 이론 틀, 주장하지 않은 "
             "집단으로의 일반화, 대상 저널이 아닌 규범)는 downgrade 또는 drop하고 reason에 "
             "'맥락 불일치'와 [p.N]을 쓴다. 원고가 스스로 한 주장에 대한 비판은 유지한다."]
    lines += ["- %s: '미보고/누락' 지적의 용어 '%s'가 %s에 나타남. 원고를 확인해 이미 보고됐으면 drop." % (
        hint["obs_id"], hint["term"], ", ".join("[p.%d]" % p for p in hint["pages"]))
        for hint in hints]
    lines.append("</맥락 점검>")
    return "\n".join(lines)


class EditorialAgent:
    agent_id = "adversarial_audit"
    title = TITLE

    def __init__(self, llm, profile: str = "local", max_tokens: Optional[int] = None,
                 compact_prompt: bool = True, dedup: bool = False,
                 full_input: bool = False, full_input_chars: int = 20000):
        if profile not in {"local", "full"}:
            raise ValueError("profile must be local or full")
        self.llm = llm
        self.profile = profile
        self.max_tokens = max_tokens or (900 if profile == "local" else 3000)
        self.compact_prompt = bool(compact_prompt)
        self.dedup = bool(dedup)
        # Opt-in (--full-input): quoted-page source excerpts reach the prompt
        # even in the compact layout, within full_input_chars.
        self.full_input = bool(full_input)
        self.full_input_chars = max(1000, int(full_input_chars))

    # -- input (deterministic) -------------------------------------------------
    @staticmethod
    def number(reviews: Sequence[ReviewArtifact]) -> List[Tuple[str, ReviewArtifact, Observation]]:
        rows, seen = [], set()
        for review in reviews:
            for obs in review.observations:
                if obs.observation_id in seen:
                    continue
                seen.add(obs.observation_id)
                rows.append(("O%d" % (len(rows) + 1), review, obs))
        return rows

    def pages(self, paper: Paper, cited: Sequence[int],
              windows: Optional[Dict[int, List[str]]] = None) -> Tuple[List[int], str, List[int]]:
        """Cited pages in order under the profile's char budget; pages that
        did not fit are returned so they are reported, not hidden. A page in
        `windows` is only an observation's evidence: its quotes plus
        context are shown instead of the whole page."""
        budget = LOCAL_PAGE_CHARS if self.profile == "local" else FULL_PAGE_CHARS
        if self.full_input:
            budget = min(budget, self.full_input_chars)
        kept, parts, cut, used = [], [], [], 0
        for page in sorted(set(cited)):
            if page not in paper.page_texts:
                continue
            flat = " ".join(paper.page_texts[page].split())
            if windows and page in windows:
                flat = self._window(flat, windows[page]) or flat
            block = _PAGE_MARK % page + flat
            if used + len(block) + 1 > budget:
                cut.append(page)
                continue
            kept.append(page)
            parts.append(block)
            used += len(block) + 1
        return kept, "\n".join(parts), cut

    def _window(self, flat: str, quotes: Sequence[str]) -> str:
        """Merged spans around each quote; "" when a quote is not found."""
        pad, lowered, spans = QUOTE_WINDOW[self.profile], flat.casefold(), []
        for quote in quotes:
            at = lowered.find(_norm(quote))
            if at < 0:
                return ""
            spans.append((max(0, at - pad), min(len(flat), at + len(_norm(quote)) + pad)))
        merged = []
        for start, end in sorted(spans):
            if merged and start <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        if merged == [[0, len(flat)]]:
            return flat
        return " … ".join(flat[start:end] for start, end in merged)

    def prompt(self, numbered, targets, clusters, pre, reading, page_text, cut,
               auto_audit=None, auto_targets=None, context_text: str = "") -> str:
        auto_audit, auto_targets = auto_audit or {}, auto_targets or {}
        obs_ids = {obs.observation_id: oid for oid, _, obs in numbered}
        def short(value, limit):
            value = " ".join(str(value or "").split())
            return value if len(value) <= limit else value[:limit].rstrip()

        observations = []
        shown_quotes: Dict[Tuple[str, Tuple[int, ...]], str] = {}
        for oid, review, obs in numbered:
            if oid in auto_audit:
                continue
            quote_text = short(obs.evidence_quote, 240)
            if self.dedup and quote_text:
                key = (_norm(quote_text), tuple(obs.pages))
                if key in shown_quotes:
                    # Same quote on the same pages: point at the first row
                    # (claim and [p.N] stay on every row).
                    quote_text = "(%s과 동일)" % shown_quotes[key]
                else:
                    shown_quotes[key] = oid
            source = "%s/%s" % (review.title, review.metadata.get("lens", review.agent_id))
            if self.compact_prompt:
                observations.append("%s [%s] priority=%s severity=%s: %s; quote=%s [%s]" % (
                    oid, source, default_priority(obs), obs.severity, obs.claim,
                    quote_text, _citation(obs.pages)))
            else:
                observations.append("%s [%s] %s/%s: %s quote=%s [%s]" % (
                    oid, source, obs.severity, obs.confidence, obs.claim,
                    quote_text if self.dedup else obs.evidence_quote, _citation(obs.pages)))

        target_lines = []
        for index, row in enumerate(targets, start=1):
            if "V%d" % index in auto_targets:
                continue
            oid = obs_ids.get(row["observation_id"], "-")
            if self.compact_prompt:
                target_lines.append("V%d (%s) [%s] action: %s" % (
                    index, oid, _citation(row["pages"]), short(row["action"], 180)))
            else:
                target_lines.append("V%d (%s) [%s] %s quote=%s / action: %s" % (
                    index, oid, _citation(row["pages"]), row["claim"],
                    row["evidence_quote"], row["action"]))

        cluster_lines = []
        for index, row in enumerate(clusters, start=1):
            first, second = row["items"]
            if self.compact_prompt:
                cluster_lines.append("D%d [%s] %s(%s): %s / %s(%s): %s" % (
                    index, _citation(row["pages"]), first["agent"], first["severity"],
                    short(first["claim"], 140), second["agent"], second["severity"],
                    short(second["claim"], 140)))
            else:
                cluster_lines.append("D%d [%s] %s(%s): %s / %s(%s): %s" % (
                    index, _citation(row["pages"]), first["agent"], first["severity"],
                    first["claim"], second["agent"], second["severity"], second["claim"]))
        refs = ["%s [p.%d] %s" % (row["id"], row["page"], row["text"])
                for row in pre.get("stats", [])]
        limitations = ["%s [p.%d] %s" % (row["id"], row["page"], row["text"])
                       for row in pre.get("limitations", [])]
        limit = 1500 if self.profile == "local" else 8000
        scope_note = ("- 다음 페이지는 길이 한도로 넣지 못했다: %s. 보지 못한 페이지의 관찰은 "
                      "keep으로 둔다." % ", ".join(str(page) for page in cut) if cut else "")
        absent = ["%s %s" % (row["id"], row["label"]) for row in pre.get("report_checks", [])
                  if row.get("status") == "absent"]
        if absent:
            scope_note += (
                "\n- 미보고 수정안(예: '방법 섹션에 코더 2인 Krippendorff α 보고')은 revisions의 "
                "evidence에 {\"kind\":\"absence\",\"check_id\":\"R*\"}를 쓸 수 있다. 쓸 수 있는 "
                "R*: " + ", ".join(absent) + ". 이 목록 밖의 '없다'는 자동 탈락하고, 부재 근거 "
                "수정안은 사람 확인 필요로 표시되며 critical은 important로 낮아진다. target은 "
                "그대로 원문 인용이어야 한다.")
        if auto_audit or auto_targets:
            scope_note += ("\n- 코드가 이미 판정한 항목(관찰 %d건, 확인 요청 %d건)은 목록에서 뺐다. "
                           "남은 ID는 그대로 쓴다." % (len(auto_audit), len(auto_targets)))
        routes = ["%s: %s→A 전달 대기(독립 A 재검토는 미수행). 기존 감수에서 근거 대조." %
                  (oid, route["from"]) for oid, review, obs in numbered
                  for route in review.metadata.get("routing", [])
                  if route["observation_id"] == obs.observation_id]
        pairs = ["%s 대조 근거 [p.%s]: %s" % (oid, pair["page"], pair["quote"])
                 for oid, review, obs in numbered
                 for pair in review.metadata.get("comparison_evidence", {}).get(obs.observation_id, [])]
        if routes or pairs:
            scope_note += "\n<전달·대조 근거>\n" + "\n".join(routes + pairs) + "\n</전달·대조 근거>"
        if context_text:
            scope_note += "\n" + context_text
        show_pages = self.full_input or not self.compact_prompt
        prompt_page_text = page_text if show_pages else ""
        if self.full_input and page_text:
            scope_note += ("\n- <원문 페이지>에는 각 지적이 인용한 [p.N] 쪽의 원문 발췌가 있다. "
                           "발췌를 보고 지적을 확정·기각하고, 확인 요청(verify)은 발췌로 해소한다.")
        prompt = (EDITORIAL_PROMPT_V3 if pre.get("prompt_v3") else EDITORIAL_PROMPT).format(
            scope_note=scope_note, paper_map=_map_text(reading),
            observations=_limited(observations, limit * 2),
            targets="\n".join(target_lines) or "(없음)",
            disagreements="\n".join(cluster_lines) or "(없음)",
            refs=_limited(refs, limit), pages=prompt_page_text or "(없음)",
            limitations=_limited(limitations, limit) or "(한계 항목 없음)",
        )
        if self.profile == "local":
            prompt = re.sub(
                r"4\. revisions: 수정안 최대 6개\..*?(?=\n5\. limitation_assessments:)",
                "4. revisions: 각 검증된 O* 지적에 대한 구체적 수정 제안. "
                + LOCAL_REVISION_PROMPT + "\n",
                prompt, count=1, flags=re.DOTALL,
            )
            prompt = prompt.split("반드시 아래 JSON 객체 하나만 출력하라.", 1)[0]
            prompt += (
                "반드시 JSON 객체 하나만 출력한다. revisions의 각 항목은 obs_id, priority와 "
                "proposed_text 또는 analysis_direction만 가진다. 다른 편집 결과는 기존 형식을 따른다.\n"
                '{"audit":[{"obs_id":"O1","action":"keep|downgrade|drop","reason":"이유 [p.N]"}],'
                '"verify":[],"disagreement":[],"revisions":[{"obs_id":"O1",'
                '"priority":"critical|important|optional","proposed_text":"대체 조치",'
                '"limitation_id":"L1"}],"limitation_assessments":[]}'
            )
        prompt += ("\n\nLanguage requirement: Write all generated natural-language fields, "
                   "including verification impact and revision reason, in Korean. "
                   "Do not use Chinese prose or Han-heavy text.")
        return prompt + "\n" + editorial_context(pre, prompt_page_text)

    # -- output (mechanical) ---------------------------------------------------
    @staticmethod
    def parse(raw: str) -> Tuple[Optional[dict], List[str]]:
        try:
            payload = _json_object(raw)
        except (ValueError, TypeError):
            return None, ["유효한 JSON 객체가 아님"]
        if not isinstance(payload, dict) or not any(
                isinstance(payload.get(key), list)
                for key in ("audit", "verify", "disagreement", "revisions")):
            return None, ["observations가 배열이 아님: audit/verify/disagreement/revisions 없음"]
        return payload, []

    @staticmethod
    def reapply(reviews, edited: Dict[str, object]) -> List[ReviewArtifact]:
        """Apply stored audit decisions (by observation id) to fresh reviews;
        used for both a new and a cached editorial result."""
        decisions = {row["observation_id"]: row["action"] for row in edited.get("audit", [])}
        result = []
        for review in reviews:
            kept = []
            for obs in review.observations:
                action = decisions.get(obs.observation_id, "keep")
                if action == "drop":
                    continue
                if action == "downgrade":
                    obs = Observation(**{**obs.as_dict(), "confidence": "low"})
                kept.append(obs)
            if not review.observations or (len(kept) == len(review.observations) and all(
                    a is b for a, b in zip(kept, review.observations))):
                result.append(review)
                continue
            result.append(ReviewArtifact(
                review.agent_id, review.title, render_observations(kept),
                metadata=review.metadata, observations=kept))
        return result

    @staticmethod
    def verification_from(edited: Dict[str, object]) -> ReviewArtifact:
        rows = [Observation(**row) for row in edited.get("verification", [])]
        failures = [row for row in edited.get("failures", [])
                    if row["agent_id"] == "verification_round"]
        content = render_observations(rows) if rows else (
            "확인 요청을 편집 감수자가 판정하지 않았습니다." if edited["status"] != "completed"
            else "확인 요청 중 문제로 확정된 항목이 없습니다.")
        return ReviewArtifact("verification_round", TITLE, content, observations=rows,
                              metadata={"validation_failures": failures,
                                        "verdicts": edited.get("verdicts", []),
                                        "reviewer": "editorial"})

    @classmethod
    def apply_audit(cls, reviews, numbered, payload,
                    auto: Optional[Dict[str, str]] = None) -> Tuple[List[ReviewArtifact], List[dict]]:
        by_oid = {oid: obs.observation_id for oid, _, obs in numbered}
        auto = auto or {}
        decisions: Dict[str, dict] = {}
        for oid, reason in auto.items():
            row = reason if isinstance(reason, dict) else {"action": "drop", "reason": reason}
            decisions[by_oid[oid]] = {"obs_id": oid, "observation_id": by_oid[oid],
                                      "action": row["action"], "reason": row["reason"]}
        for row in payload.get("audit") or []:
            if not isinstance(row, dict):
                continue
            oid, action = str(row.get("obs_id", "")).strip(), row.get("action")
            reason = str(row.get("reason", "")).strip()
            if oid in by_oid and oid not in auto and action in AUDIT_ACTIONS and reason:
                decisions[by_oid[oid]] = {"obs_id": oid, "observation_id": by_oid[oid],
                                          "action": action, "reason": reason}
        result = cls.reapply(reviews, {"audit": list(decisions.values())})
        return result, list(decisions.values())

    @staticmethod
    def apply_verify(targets, payload, paper: Paper, seen_pages, source_text,
                     preset: Optional[Dict[str, dict]] = None):
        rows, errors, verdicts = [], [], []
        by_vid = {"V%d" % index: row for index, row in enumerate(targets, start=1)}
        preset = preset or {}
        items = list(preset.values()) + [
            item for item in payload.get("verify") or []
            if not (isinstance(item, dict) and item.get("target_id") in preset)]
        for item in items:
            if not isinstance(item, dict):
                continue
            target = by_vid.get(str(item.get("target_id", "")).strip())
            verdict = item.get("verdict")
            if target is None or verdict not in VERDICTS:
                errors.append("verify 항목 제외: %s" % item.get("target_id", "target_id 없음"))
                continue
            if has_chinese_language(item.get("note", "")):
                errors.append("output_language_error")
                continue
            verdicts.append({"target_id": item["target_id"], "verdict": verdict,
                             "observation_id": target["observation_id"],
                             "note": str(item.get("note", "")).strip()})
            if verdict not in {"major", "minor"}:
                continue
            allowed = [page for page in target["pages"] if page in seen_pages]
            pages = item.get("pages") if isinstance(item.get("pages"), list) else allowed
            candidate = {
                "severity": verdict, "claim": target["claim"], "pages": pages,
                "evidence_quote": str(item.get("evidence_quote") or target["evidence_quote"]),
                "impact": str(item.get("note") or "편집 감수자가 원문으로 확인함"),
                "action": target["action"],
                "confidence": item.get("confidence") if item.get("confidence") in
                {"high", "medium", "low"} else "medium",
            }
            valid, row_errors = validate_observations(
                json.dumps({"observations": [candidate]}, ensure_ascii=False),
                allowed, source_text, {page: paper.page_texts[page] for page in allowed})
            rows.extend(valid)
            errors.extend(re.sub(r"^1번", "%s번" % item["target_id"], message)
                          for message in row_errors)
        return merge_observations(rows), errors, verdicts

    @staticmethod
    def resolutions(clusters, payload) -> Dict[str, dict]:
        known = {"D%d" % index for index in range(1, len(clusters) + 1)}
        resolved = {}
        for row in payload.get("disagreement") or []:
            if not isinstance(row, dict):
                continue
            cid = str(row.get("cluster_id", "")).strip()
            if cid in known and row.get("resolution") in RESOLUTIONS:
                resolved[cid] = {"resolution": row["resolution"],
                                 "reason": str(row.get("reason", "")).strip()}
        return resolved

    @staticmethod
    def revisions(payload, numbered, kept_obs, paper: Paper, pre,
                  profile: str = "full"):
        by_oid = {oid: obs.observation_id for oid, _, obs in numbered}
        # A downgraded row keeps its id; a dropped row cannot be linked.
        rows = []
        rejections = {}
        kept_by_id = {obs.observation_id: obs for obs in kept_obs}
        numbered_by_oid = {oid: (review, obs) for oid, review, obs in numbered}
        for row in payload.get("revisions") or []:
            if profile == "local":
                if not isinstance(row, dict):
                    rejections["revision_schema_invalid"] = rejections.get("revision_schema_invalid", 0) + 1
                    continue
                oid = str(row.get("obs_id", "")).strip()
                pair = numbered_by_oid.get(oid)
                if pair is None:
                    rejections["revision_schema_invalid"] = rejections.get("revision_schema_invalid", 0) + 1
                    continue
                review, source_obs = pair
                source_obs = kept_by_id.get(source_obs.observation_id)
                if source_obs is None:
                    rejections["revision_schema_invalid"] = rejections.get("revision_schema_invalid", 0) + 1
                    continue
                proposed_text = row.get("proposed_text")
                analysis_direction = row.get("analysis_direction")
                if bool(proposed_text) == bool(analysis_direction):
                    rejections["revision_schema_invalid"] = rejections.get("revision_schema_invalid", 0) + 1
                    continue
                is_absence = source_obs.evidence_kind == "absence"
                if is_absence:
                    # Absence has no source quote/page by design. Anchor the
                    # revision target to real text in the section this R* check
                    # covers, while the evidence itself remains the R* code.
                    check = next((item for item in pre.get("report_checks", [])
                                  if item.get("id") == source_obs.check_id), {})
                    check_name = (str(check.get("check", "")) + " "
                                  + str(check.get("label", ""))).casefold()
                    preferred = ("literature_review", "references") if any(
                        term in check_name for term in ("citation", "reference", "인용", "참고문헌")) else (
                        "method", "methods")
                    sections = pre.get("sections", [])
                    section = next((item for name in preferred for item in sections
                                    if str(item.get("name", "")).casefold() == name), None)
                    section_pages = range(section.get("start_page", 1),
                                          section.get("end_page", max(paper.page_texts)) + 1) if section else sorted(paper.page_texts)
                    page_quote = None
                    for candidate_page in section_pages:
                        page_text = paper.page_texts.get(candidate_page, "")
                        candidate = next((part.strip() for part in re.split(r"(?<=[.!?。])\s+|\n+", page_text)
                                          if len(part.strip()) >= 8), "")
                        if candidate:
                            page_quote = (candidate_page, candidate)
                            break
                else:
                    page_quote = next((
                        (page, source_obs.evidence_quote)
                        for page in sorted(set(source_obs.pages))
                        if page in paper.page_texts and source_obs.evidence_quote.strip()
                        and " ".join(source_obs.evidence_quote.split()).casefold()
                        in " ".join(paper.page_texts[page].split()).casefold()
                    ), None)
                if page_quote is None:
                    rejections["revision_no_evidence"] = rejections.get("revision_no_evidence", 0) + 1
                    continue
                page, quote = page_quote
                text = str(proposed_text or analysis_direction).strip()
                context = " ".join((source_obs.claim, source_obs.impact, source_obs.action))
                priority = row.get("priority")
                if priority not in {"critical", "important", "optional"}:
                    priority = default_priority(source_obs)
                limitation = next((item for item in pre.get("limitations", [])
                                   if item.get("id") == row.get("limitation_id")), None)
                reason = source_obs.impact or source_obs.action or source_obs.claim
                if limitation is not None:
                    reason = "원고 p.%s 한계에 이미 언급됨; 추가 조치: %s" % (
                        limitation.get("page", "?"), reason)
                rows.append({
                    "target": {"page": page, "quote": quote},
                    "problem_type": "missing_report" if is_absence else _local_problem_type(context),
                    "domain": _local_domain(context, review.metadata.get("lens", review.agent_id)),
                    "reason": reason,
                    "revision_type": "rewrite" if proposed_text else "supplementary_analysis",
                    "proposed_text": text,
                    "priority": priority,
                    "needs_human_judgment": is_absence,
                    "evidence": ([{"kind": "absence", "check_id": source_obs.check_id}]
                                 if is_absence else [{"page": page, "quote": quote}]),
                    "needs_verification": is_absence,
                    **({"request": "저자에게 %s 보고 여부 확인 요청" % source_obs.check_id}
                       if is_absence else {}),
                    "linked_observation_ids": [source_obs.observation_id],
                })
                continue
            if isinstance(row, dict) and isinstance(row.get("linked_observation_ids"), list):
                row = _label_prior_limitation(row, pre)
                row = {**row, "linked_observation_ids": [
                    by_oid.get(str(link), link) for link in row["linked_observation_ids"]]}
                if row.get("priority") not in {"critical", "important", "optional"}:
                    linked = [kept_by_id.get(link) for link in row["linked_observation_ids"]]
                    row["priority"] = default_priority(
                        next((o for o in linked if o is not None), None))
            rows.append(row)
        valid, rejected = validate_revisions(
            json.dumps({"revisions": rows}, ensure_ascii=False), paper.page_texts,
            kept_obs, stat_ids=[row["id"] for row in pre.get("stats", [])],
            report_checks=pre.get("report_checks", []))
        for category, count in rejected.items():
            rejections[category] = rejections.get(category, 0) + count
        return valid, rejections

    # -- run -------------------------------------------------------------------
    def review(self, paper: Paper, pre: Dict[str, object], reading: Dict[str, object],
               reviews: Sequence[ReviewArtifact], targets: Sequence[dict],
               clusters: Sequence[dict]) -> Dict[str, object]:
        """One call (+1 repair). Returns a dict the pipeline applies:
        reviews (post-audit), verification, resolution, revisions, ..."""
        numbered = self.number(reviews)
        outcome = {"reviews": list(reviews), "audit": [], "verification": None,
                   "verdicts": [], "resolved": {}, "revisions": [],
                   "rejections": {}, "failures": [], "llm_calls": 0,
                   "status": "completed", "input": {},
                   "limitation_assessments": normalize_assessments(pre.get("limitations", [])) ,
                   "limitation_failure": None, "context_fit": [], "context_profile": {}}
        if not numbered:
            outcome["status"] = "no_observations"
            return outcome
        auto_audit = mechanical_audit(numbered, paper)
        profile = context_profile(pre, paper)
        fit, hints = context_fit(numbered, pre, paper, skip=set(auto_audit))
        auto_audit.update(fit)
        auto_targets = decide_targets(targets, pre)
        deep = {page for index, row in enumerate(targets, start=1)
                if "V%d" % index not in auto_targets for page in row["pages"]}
        deep.update(page for row in clusters for page in row["pages"])
        windows: Dict[int, List[str]] = {}
        for oid, review, obs in numbered:
            for pair in review.metadata.get("comparison_evidence", {}).get(obs.observation_id, []):
                windows.setdefault(pair["page"], []).append(pair["quote"])
            if oid in auto_audit:
                continue
            for page in obs.pages:
                if obs.evidence_quote.strip():
                    windows.setdefault(page, []).append(obs.evidence_quote)
                else:
                    deep.add(page)
        cited = set(windows) | deep
        windows = {page: quotes for page, quotes in windows.items() if page not in deep}
        seen, page_text, cut = self.pages(paper, cited, windows)
        outcome["input"] = {"profile": self.profile, "pages": seen, "cut_pages": cut,
                            "observations": len(numbered), "targets": len(targets),
                            "disagreements": len(clusters),
                            "auto_audit": len(auto_audit), "auto_targets": len(auto_targets),
                            "page_chars": len(page_text),
                            "prompt_page_chars": len(page_text) if (self.full_input or not self.compact_prompt) else 0}
        outcome["context_profile"] = profile
        by_oid = {oid: obs.observation_id for oid, _, obs in numbered}
        outcome["context_fit"] = [
            {"obs_id": oid, "observation_id": by_oid[oid], "rule": row["rule"],
             "action": row["action"], "reason": row["reason"]} for oid, row in fit.items()
        ] + [{"obs_id": h["obs_id"], "observation_id": h["observation_id"],
              "rule": "term_present_nearby", "action": "hint",
              "reason": "용어 '%s'가 p.%s에 있음" % (h["term"], ",".join(map(str, h["pages"])))}
             for h in hints]
        context = context_note(profile, hints)
        disputed = [{"id": oid, "reasons": review.metadata["graph_disputed"][obs.observation_id]}
                    for oid, review, obs in numbered if oid not in auto_audit
                    and obs.observation_id in review.metadata.get("graph_disputed", {})]
        if disputed:
            context += "\n<교차 심사 논쟁 중>\n%s\n</교차 심사 논쟁 중>" % json.dumps(
                disputed, ensure_ascii=False)
        prompt = self.prompt(numbered, targets, clusters, pre, reading, page_text, cut,
                             auto_audit, auto_targets, context)
        try:
            raw = self.llm.chat(BASE_SYSTEM, prompt, max_tokens=self.max_tokens,
                                json_mode=True)
        except CallBudgetExceeded as exc:
            outcome["status"] = "skipped"
            outcome["limitation_failure"] = ("editorial timeout" if
                isinstance(exc, ModelCallFailed) and exc.reason == "timeout" else
                "editorial call limit" if not isinstance(exc, ModelCallFailed) else
                "editorial CLI error: %s" % exc.reason)
            outcome["limitation_assessments"] = normalize_assessments(
                pre.get("limitations", []), failure_reason=outcome["limitation_failure"])
            return outcome
        outcome["llm_calls"] = 1
        payload, errors = self.parse(raw)
        if payload is None:
            repair = (prompt + "\n\n이전 출력은 다음 검증에 실패했다: " + "; ".join(errors)
                      + "\naudit·verify·disagreement·revisions 배열과 limitation_assessments 배열을 가진 JSON 객체 "
                      "하나만 다시 출력하라.")
            try:
                raw = self.llm.chat(BASE_SYSTEM, repair, max_tokens=self.max_tokens,
                                    json_mode=True)
                outcome["llm_calls"] = 2
                payload, repair_errors = self.parse(raw)
            except CallBudgetExceeded:
                repair_errors = ["수리 호출 미수행: 호출 상한"]
            self._fail(outcome, errors, "first", payload is not None)
            if payload is None:
                self._fail(outcome, repair_errors, "repair", False)
                outcome["status"] = "invalid"
                outcome["limitation_failure"] = "editorial JSON validation failed"
                outcome["limitation_assessments"] = normalize_assessments(
                    pre.get("limitations", []), failure_reason=outcome["limitation_failure"])
                return outcome
        reviewed, decisions = self.apply_audit(reviews, numbered, payload, auto_audit)
        verified, verify_errors, verdicts = self.apply_verify(
            targets, payload, paper, set(seen), page_text, auto_targets)
        self._fail(outcome, verify_errors, "first", False, "verification_round")
        kept = [obs for review in reviewed for obs in review.observations] + verified
        revisions, rejections = self.revisions(
            payload, numbered, kept, paper, pre, profile=self.profile)
        outcome.update({
            "reviews": reviewed, "audit": decisions, "verdicts": verdicts,
            "verification": verified, "resolved": self.resolutions(clusters, payload),
            "revisions": revisions, "rejections": rejections,
            "limitation_assessments": normalize_assessments(
                pre.get("limitations", []), payload.get("limitation_assessments", []),
                ),
        })
        return outcome

    def _fail(self, outcome, errors, attempt, recovered, agent_id=None) -> None:
        outcome["failures"].extend({
            "agent_id": agent_id or self.agent_id, "attempt": attempt,
            "category": classify_validation_error(message), "message": message,
            "recovered": recovered,
        } for message in errors)

    # -- artifacts ---------------------------------------------------------------
    @staticmethod
    def audit_content(outcome: Dict[str, object]) -> str:
        status = outcome["status"]
        if status == "skipped":
            return ("편집 감수 미수행: LLM 호출 상한에 도달했다. 심사위원 관찰을 감수 없이 "
                    "그대로 썼고, 불일치는 판단 보류로, 수정안은 없음으로 남겼다.")
        if status == "no_observations":
            return "검토할 관찰이 없어 편집 감수를 생략했다."
        if status == "invalid":
            return ("편집 감수 출력이 JSON 검증에 실패했다. 심사위원 관찰을 감수 없이 "
                    "그대로 썼다.")
        counts = {action: 0 for action in AUDIT_ACTIONS}
        for row in outcome["audit"]:
            counts[row["action"]] += 1
        lines = ["관찰 %d건 감수: 유지 %d, 확신도 낮춤 %d, 제외 %d (판정 없는 관찰은 유지)." % (
            outcome["input"].get("observations", 0),
            outcome["input"].get("observations", 0) - counts["downgrade"] - counts["drop"],
            counts["downgrade"], counts["drop"])]
        lines += ["- %s %s: %s" % (row["obs_id"], {"downgrade": "확신도 낮춤",
                                                   "drop": "제외"}[row["action"]], row["reason"])
                  for row in outcome["audit"] if row["action"] != "keep"]
        if outcome["verdicts"]:
            lines.append("확인 요청 판정: " + ", ".join(
                "%s=%s" % (row["target_id"], row["verdict"]) for row in outcome["verdicts"]))
        lines.append("수정안 %d건 통과, %d건 탈락." % (
            len(outcome["revisions"]), sum(outcome["rejections"].values())))
        return "\n".join(lines)
