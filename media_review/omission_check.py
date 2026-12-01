"""Deterministic gate for omission findings (--referee-mode). Never calls a model.

A reviewer may say "X is not reported" (evidence_kind=omission) after naming the sections and
pages it searched and the words X would be written with. The claim survives only if none of
those words, nor a built-in synonym group matching the claim, occurs anywhere in the
manuscript outside its reference list.
"""
from __future__ import annotations

import hashlib
import re
from typing import Iterable, List, Mapping, Optional, Sequence, Tuple

from .sections import detect_sections

OMISSION_INVALID = "omission_invalid"
OMISSION_PRESENT = "omission_present_in_source"
OMISSION_TRUNCATED = "omission_input_truncated"
_REFERENCE_NAMES = {"references", "reference", "bibliography"}

ETHICS_CONSENT_TERMS: Tuple[str, ...] = (
    "irb", "institutional review board", "ethic", "ethical approval", "ethics committee",
    "ethics approval", "approved by", "was approved", "were approved", "informed consent",
    "written consent", "verbal consent", "oral consent", "implied consent", "consent was",
    "consented", "consent to", "assent", "waiver", "waived", "taken as consent", "declarations",
    "ethics statement", "exempt", "윤리", "심의", "동의서", "동의를", "동의 ", "서면 동의", "구두 동의",
    "승인번호", "승인 번호", "승인을", "면제")
SAMPLING_TERMS: Tuple[str, ...] = (
    "recruit", "sampling", "sampled", "purposive", "snowball", "convenience sample", "inclusion criteria",
    "eligibility criteria", "were invited", "were selected", "invitation", "모집", "표집", "눈덩이",
    "편의 표집", "선정 기준", "포함 기준")

# claim/action pattern -> terms that would appear if the element were reported
SYNONYM_GROUPS: Tuple[Tuple[re.Pattern, Tuple[str, ...]], ...] = tuple(
    (re.compile(pattern, re.I), terms) for pattern, terms in (
        (r"응답률|회수율|response rate|return rate",
         ("응답률", "회수율", "response rate", "completion rate", "return rate")),
        (r"참여자 특성|응답자 특성|인구통계|demographic|participant characteristics|respondent profile",
         ("인구통계", "인구학적", "demographic", "participant characteristics", "respondent characteristics",
          "sample characteristics", "참여자 특성", "응답자 특성")),
        (r"표본 크기|표본 수|표본 규모|검정력|sample size|power analysis|saturation|포화",
         ("검정력", "power analysis", "g*power", "sample size justif", "표본 크기 산정", "표본 수 산정",
          "saturation", "포화", "정보력", "information power")),
        (r"면담 질문|질문지|면담 지침|interview guide|interview protocol|questionnaire",
         ("interview guide", "interview protocol", "interview questions", "면담 질문", "면담 지침",
          "인터뷰 질문", "질문지", "questionnaire items")),
        (r"연구 ?질문|연구 ?문제|가설|research question|hypothes",
         ("연구 질문", "연구질문", "연구 문제", "연구문제", "research question", "hypothes", "가설")),
        (r"윤리|심의|동의|irb|ethic|institutional review|approval|승인",
         ("irb", "institutional review board", "ethics committee", "research ethics committee",
          "ethical approval", "ethics approval", "approved by", "approval no", "approval number",
          "ethical clearance", "ethics statement", "ethics and consent", "윤리", "심의",
          "윤리위원회", "윤리 심의", "승인번호", "승인 면제", "면제 근거",
          "informed consent", "written consent", "verbal consent", "oral consent", "assent",
          "consent was obtained", "consent was waived", "waiver of consent", "동의서",
          "서면 동의", "구두 동의", "동의 면제", "동의를 얻", "동의 절차")),
        (r"자료 공개|코드 공개|데이터 공개|data availability|code availability|open data|repository",
         ("data availability", "code availability", "open data", "osf", "github", "zenodo", "repository",
          "자료 공개", "데이터 공개", "코드 공개", "available upon request", "요청 시")),
        (r"코드북|코딩 ?(?:체계|절차|기준|틀)|codebook|coding scheme|coding procedure|intercoder|코더",
         ("codebook", "coding scheme", "coding procedure", "coding manual", "intercoder", "inter-coder",
          "코드북", "코딩 체계", "코딩 절차", "코딩 기준", "코더")),
        (r"기술통계|descriptive stat|표준편차",
         ("descriptive statistic", "기술통계", "standard deviation", "표준편차", "means and")),
        (r"모집|표집|sampling|recruit|표본 추출|선정 기준|inclusion criteria|eligibility",
         ("recruit", "recruited", "recruitment", "sampling", "sampling strategy", "sampling frame",
          "모집", "표집", "표집 방법", "snowball", "purposive", "convenience sample",
          "convenience sampling", "inclusion criteria", "exclusion criteria", "eligibility criteria",
          "eligible participants", "participants were recruited", "대상자를 모집", "참여자를 모집",
          "눈덩이 표집", "목적 표집", "편의 표집", "포함 기준", "제외 기준")),
        (r"표본 대표성|대표성|representativeness|representative",
         ("representative", "대표성", "generaliz", "일반화 가능")),
        (r"선정 (?:기준|이유|근거)|selection criteria|inclusion criteria|case selection|사례 선정",
         ("selection criteria", "inclusion criteria", "exclusion criteria", "case selection", "선정 기준",
          "포함 기준", "제외 기준", "사례 선정")),
    ))

# A missingness finding based on a clipped prompt is not a manuscript-level
# finding. Reject it before searching: the reviewer must assert absence from
# the full source, not infer absence from an excerpt.
_TRUNCATION_PATTERNS = tuple(re.compile(pattern, re.I) for pattern in (
    r"\btruncat(?:ed|ion|ing)?\b",
    r"\b(?:not|cannot|can't|unable to)\b.{0,50}\b(?:provided|available|shown|included|verified)\b.{0,35}\b(?:excerpt|extract|input|text|pages?)\b",
    r"\b(?:cannot|can't|unable to)\s+(?:be\s+)?(?:confirm(?:ed)?|verify|determine|assess|find|identify).{0,50}\b(?:provided|available|supplied|excerpt|extract|input|text|pages?)\b",
    r"\b(?:in|from|within)\s+(?:the\s+)?(?:provided|supplied|available|selected)\s+(?:excerpt|extract|portion|pages?|text)\b",
    r"\b(?:only|limited to)\s+(?:the\s+)?(?:provided|supplied|available)\s+(?:excerpt|extract|portion|pages?|text)\b",
    r"입력.{0,18}(?:잘리|일부|발췌|제공된 부분|확인 불가|확인할 수 없)",
    r"(?:입력|본문|내용|자료|근거).{0,16}제공되지 않",
    r"(?:잘린|잘려|잘렸|발췌|일부만 제공|제공된 부분|제공된 발췌).{0,24}(?:입력|원고|본문|자료|확인|포함|제공|수록|보이)",
    r"(?:제공된|주어진).{0,12}(?:페이지|쪽).{0,30}(?:찾을 수 없|확인 불가|확인할 수 없|보이지 않)",
    r"(?:제공된|주어진|현재 제공된).{0,18}(?:부분|발췌|입력|자료|원문|텍스트).{0,24}(?:없|확인 불가|확인할 수 없|수록되지 않|포함되지 않)",
    r"(?:이|해당)?\s*발췌(?:문)?(?:에서는|에는|에서|만).{0,24}(?:없|확인 불가|확인할 수 없|보이지 않|제공되지 않)",
))


def _norm(text: object) -> str:
    return " ".join(str(text or "").split()).casefold()


def omission_id(claim: object) -> str:
    return "OM-" + hashlib.sha256(_norm(claim).encode("utf-8")).hexdigest()[:8]


def parse_searched_sections(value: object, allowed_pages: Iterable[int]) -> List[dict]:
    """[{"section": str, "pages": [int]}] with pages inside the reviewer's input; [] when invalid."""
    allowed = set(allowed_pages)
    if not isinstance(value, list) or not value:
        return []
    rows = []
    for item in value:
        if not isinstance(item, dict):
            return []
        section = str(item.get("section", "")).strip()
        pages = item.get("pages")
        if not section or not isinstance(pages, list) or not pages or not all(
                type(page) is int and page in allowed for page in pages):
            return []
        rows.append({"section": section, "pages": sorted(set(pages))})
    return rows


def search_terms(row: Mapping[str, object]) -> List[str]:
    """Reviewer-supplied terms plus built-in synonyms for the element the claim names."""
    raw = row.get("search_terms")
    terms = [str(item).strip() for item in raw if isinstance(item, (str, int))] if isinstance(raw, list) else []
    terms = [term for term in terms if 2 <= len(term) <= 40][:10]
    claim = "%s %s" % (row.get("claim", ""), row.get("action", ""))
    for pattern, group in SYNONYM_GROUPS:
        if pattern.search(claim):
            terms.extend(group)
    return list(dict.fromkeys(terms))


_REF_HEADING_LINE = re.compile(
    r"(?im)^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(?:references?|bibliography|works\s+cited|참고\s*문헌)\s*$")
_DECLARATION_HEADING = re.compile(
    r"(?im)^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(?:declarations?|ethics(?:\s+(?:statement|approval|and consent))?|"
    r"ethical\s+(?:approval|considerations?|statement)|consent(?:\s+statement)?|data\s+availability|"
    r"competing\s+interests?|funding|author\s+contributions?|appendix|supplementary|"
    r"윤리|동의|부록|선언)\b[^\n]{0,40}$")


def _searchable_pages(page_texts: Mapping[int, str]) -> dict:
    """Pages outside the reference list. Text before the reference heading on its own page and
    declaration/ethics/appendix blocks that follow it still count: only cited titles are excluded."""
    pages = {int(page): str(text or "") for page, text in page_texts.items()}
    try:
        skip = {page for span in detect_sections(dict(pages)) if span.name in _REFERENCE_NAMES
                for page in range(span.start_page, span.end_page + 1)}
    except Exception:  # noqa: BLE001 - section detection is best effort
        skip = set()
    kept = {page: text for page, text in pages.items() if page not in skip}
    for page in sorted(skip):
        text = pages[page]
        heading = _REF_HEADING_LINE.search(text)
        head = text[:heading.start()] if heading else ""
        declaration = _DECLARATION_HEADING.search(text, heading.end() if heading else 0)
        tail = text[declaration.start():] if declaration else ""
        merged = (head + "\n" + tail).strip()
        if merged:
            kept[page] = merged
    return kept or pages


def _term_pattern(term: str) -> re.Pattern:
    escaped = re.escape(_norm(term))
    if re.fullmatch(r"[a-z0-9*][a-z0-9 .*-]*", _norm(term)):
        # ASCII words match on a left boundary only so that stems (hypothes, ethic) still hit.
        return re.compile(r"(?<![a-z0-9])" + escaped)
    return re.compile(escaped)


def find_in_source(terms: Sequence[str], page_texts: Mapping[int, str]) -> Optional[Tuple[str, int]]:
    """First (term, page) found in the manuscript, or None."""
    pages = _searchable_pages(page_texts)
    flat = {page: _norm(text) for page, text in sorted(pages.items())}
    for term in terms:
        pattern = _term_pattern(term)
        for page, text in flat.items():
            if pattern.search(text):
                return term, page
    return None


def omission_text(sections: Sequence[Mapping[str, object]], terms: Sequence[str]) -> str:
    """Report wording built from validated fields, never from free model text."""
    where = "; ".join("%s (%s)" % (item["section"], ", ".join("p.%d" % page for page in item["pages"]))
                      for item in sections)
    return "찾아본 절: %s. 원문 전체에서 %s 미발견(자동 확인)" % (where, ", ".join(terms[:6]))


def check_omission(row: Mapping[str, object], allowed_pages: Iterable[int],
                   page_texts: Mapping[int, str]) -> Tuple[Optional[dict], Optional[str]]:
    """(accepted fields, None) or (None, error message). `page_texts` must be the whole manuscript."""
    sections = parse_searched_sections(row.get("searched_sections"), allowed_pages)
    if not sections:
        return None, "누락 근거 오류: searched_sections에 입력의 절과 쪽이 필요함"
    screened = screen_unverifiable(row, page_texts)
    if screened:
        return None, screened
    terms = search_terms(row)
    if not terms:
        return None, "누락 근거 오류: search_terms가 없어 원문 검색 불가"
    hit = find_in_source(terms, page_texts)
    if hit:
        return None, "%s: '%s'가 p.%d에 있음" % (OMISSION_PRESENT, hit[0], hit[1])
    return {"sections": sections, "terms": terms, "check_id": omission_id(row.get("claim")),
            "pages": sorted({page for item in sections for page in item["pages"]}),
            "evidence_quote": omission_text(sections, terms)}, None


# ---- unverifiable / truncation screening (--referee-mode) -------------------------------------
# A finding is screened only when ONE sentence both says "cannot be confirmed / not reported" and
# blames the input (cut off, excerpt, not provided) or names a topic the manuscript demonstrably
# covers. Sentence scope keeps findings that merely use words like "제공된 발췌" elsewhere.
_TRUNCATION = re.compile(
    r"입력(?:이|에서|의|은|는)?\s*잘[려렸리린]|잘림|잘려|잘린|절단|"
    r"(?:제외된|제외한)\s*(?:이번\s*)?입력|입력에서\s*제외|입력\s*밖|"
    r"(?:제공|입력)\s*(?:된|한|받은)\s*(?:\S+\s*)?(?:발췌|부분|구절|문장|입력|본문|텍스트|범위)|"
    r"제공\s*발췌|발췌(?:본)?\s*(?:만|에서|에는|안)|"
    r"(?:절|부분|발췌|입력|구절|본문|텍스트|내용)[^.。\n]{0,14}제공되지\s*않|"
    r"제공되지\s*않은\s*(?:\S+\s*)?(?:절|부분|발췌|입력|구절|본문|텍스트)|"
    r"중간에서\s*끝|"
    r"truncat|cut\s*off|excerpt|"
    r"(?:not|n't)\s+(?:been\s+)?(?:provided|included|available|shown)\s+(?:in|to)\s+(?:the\s+)?"
    r"(?:input|excerpt|text|portion|provided)|provided\s+(?:text|portion|section|input)", re.I)
_UNVERIFIABLE = re.compile(
    r"확인\s*(?:불가|할\s*수\s*없|되지\s*않)|판단(?:할)?\s*수\s*없|알\s*수\s*없|검토할\s*수\s*없|"
    r"(?:보고|제시|기술|서술|명시|언급|설명)되지\s*(?:않|못)|밝혀지지\s*않|"
    r"not\s+(?:reported|stated|described|verifiable)|cannot\s+(?:be\s+)?(?:verif|confirm|assess|determin)|"
    r"unable\s+to\s+(?:verify|confirm|assess)|unverifiable|no\s+(?:information|evidence|mention)\s+(?:of|on|about)",
    re.I)
# "Not reported" wording: enough on its own to challenge a major/minor finding. "Cannot confirm" wording
# only counts when the whole finding is a verify item (a quote finding with a side caveat stays).
_ABSENT_CUE = re.compile(
    r"(?:보고|제시|기술|서술|명시|언급|설명)되지\s*(?:않|못)|밝혀지지\s*않|not\s+(?:reported|stated|described)", re.I)


def _is_unverifiable_sentence(sentence: str, row: Mapping[str, object]) -> bool:
    if row.get("evidence_kind") == "omission" or row.get("severity") == "verify":
        return bool(_UNVERIFIABLE.search(sentence))
    return bool(_ABSENT_CUE.search(sentence))


# Topics whose presence anywhere in the manuscript refutes an "unverifiable / not reported" sentence.
_SCREEN_TOPICS: Tuple[Tuple[re.Pattern, Tuple[str, ...]], ...] = (
    (re.compile(
        r"윤리\s*(?:승인|심의|검토|위원회|절|근거)|(?:연구|윤리)?\s*승인[^.]{0,6}(?:면제|근거|여부|번호)|면제|"
        r"동의(?:서|\s*(?:절차|근거|범위|여부|획득|면제|조건|철회))|동의[·/,]|동의를|동의와|동의 또는|"
        r"서면 동의|구두 동의|인용 동의|irb|ethic|consent|assent|waiver|ethics approval", re.I),
     ETHICS_CONSENT_TERMS),
    (re.compile(
        r"표집|모집\s*(?:경로|방법|절차|과정)|참여자\s*선정|선정\s*전략|참여자\s*구성|표본\s*구성|"
        r"sampling|recruit|purposive|snowball|convenience", re.I),
     SAMPLING_TERMS),
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.。!?])\s+(?=[^\s\[\]\d])|\n+")


def _sentences(row: Mapping[str, object], fields: Sequence[str]) -> List[str]:
    out: List[str] = []
    for field in fields:
        value = row.get(field)
        text = " ".join(map(str, value)) if isinstance(value, list) else str(value or "")
        out.extend(part for part in _SENTENCE_SPLIT.split(text) if part.strip())
    return out


def is_unverifiable_claim(row: Mapping[str, object]) -> bool:
    return any(_is_unverifiable_sentence(s, row) for s in _sentences(row, ("claim", "impact")))


def truncation_basis(row: Mapping[str, object]) -> Optional[str]:
    """The matched wording when a non-strength finding says 'cannot be confirmed' and blames the input
    being cut off or not provided. An omission is judged against the whole manuscript, never against
    what one reviewer happened to see. A quote finding's evidence_quote is manuscript text: not scanned."""
    if row.get("severity") == "strength":
        return None
    omission = row.get("evidence_kind") == "omission"
    fields = ["claim", "impact", "action"] + (["evidence_quote", "search_terms"] if omission else [])
    patterns = (_TRUNCATION,) + _TRUNCATION_PATTERNS
    for sentence in _sentences(row, fields):
        if not omission and not _is_unverifiable_sentence(sentence, row):
            continue
        for pattern in patterns:
            match = pattern.search(sentence)
            if match:
                return match.group(0)
    return None


def screen_unverifiable(row: Mapping[str, object],
                        page_texts: Optional[Mapping[int, str]]) -> Optional[str]:
    """Error message when the finding must be dropped, else None. Deterministic, no model call."""
    if row.get("severity") == "strength":
        return None
    basis = truncation_basis(row)
    if basis:
        return "%s: '%s' - 누락은 원문 전체 검색으로만 판정" % (OMISSION_TRUNCATED, basis)
    if page_texts:
        for sentence in _sentences(row, ("claim", "impact")):
            if not _is_unverifiable_sentence(sentence, row):
                continue
            for pattern, terms in _SCREEN_TOPICS:
                if pattern.search(sentence):
                    hit = find_in_source(terms, page_texts)
                    if hit:
                        return "%s: '%s'가 p.%d에 있음" % (OMISSION_PRESENT, hit[0], hit[1])
    return None
