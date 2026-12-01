"""Design-specific reporting checklist (`report_checks[]`, ids `R*`).

Each check is a plain existence test over the whole manuscript: was the
item reported at all, and on which pages. Whether the report is adequate
stays a reviewer judgement; absence is only a fact about the text.
"""

import re
from typing import Dict, List, Optional, Sequence

DESIGN_PATTERNS = {
    "mediation_moderation": re.compile(r"매개|조절|mediat\w*|moderat\w*|간접\s*효과|상호작용", re.I),
    "cfa_measurement": re.compile(r"확인적\s*요인|\bCFA\b|측정\s*모형|measurement\s+model|\bAVE\b|판별\s*타당|집중\s*타당", re.I),
    "survey": re.compile(r"설문|survey|응답자|questionnaire|리커트|likert", re.I),
    "experiment": re.compile(
        r"실험\s*(?:설계|집단|조건|참가자|연구)|experiment|처치\s*(?:집단|조건)|"
        r"통제\s*집단|자극물|stimul|between-subjects|within-subjects", re.I),
    "content_analysis": re.compile(
        r"내용\s*분석|content\s+analysis|코딩\s*(?:북|지침|유목)|코더|coder|codebook", re.I),
    "qualitative": re.compile(
        r"심층\s*(?:인터뷰|면접)|포커스\s*그룹|focus\s+group|근거\s*이론|"
        r"주제\s*분석|thematic\s+analysis|in-depth\s+interview", re.I),
    "platform_data": re.compile(
        r"크롤링|크롤러|crawl|scrap|\bAPI\b|빅데이터|수집한\s*(?:게시물|댓글|영상|트윗)|"
        r"(?:게시물|댓글|트윗)\s*데이터|algorithm\s+audit|알고리즘\s*감사|sock.?puppet|\bbots?\b", re.I),
}
DESIGN_MIN_HITS = 2

HUMAN_SUBJECT_DESIGNS = {"survey", "experiment", "qualitative"}

# (check id, label, designs it applies to (None = always), presence pattern)
CHECKS = (
    ("scale_source", "척도 출처", {"survey", "experiment"}, re.compile(
        r"(?:척도|문항|scale|measure)[^.\n]{0,80}(?:(?:19|20)\d{2}|개발|사용|수정|차용|"
        r"adapted|developed)|(?:(?:19|20)\d{2})\)?[^.\n]{0,40}(?:척도|문항|scale)", re.I)),
    ("scale_translation", "척도 번안·역번역", {"survey", "experiment"}, re.compile(
        r"번안|역번역|back[- ]?translat|번역\s*(?:하여|한|후|과정)", re.I)),
    ("reliability_value", "신뢰도 값", {"survey", "experiment"}, re.compile(
        r"(?:α|alpha|신뢰도|reliability|크론바흐|cronbach)[^.\n]{0,40}0?\.\d{2}", re.I)),
    ("factor_analysis", "요인분석·타당도", {"survey"}, re.compile(
        r"요인\s*분석|\bCFA\b|\bEFA\b|factor\s+analysis|판별\s*타당|집중\s*타당|"
        r"discriminant\s+validity|\bAVE\b", re.I)),
    ("intercoder_reliability", "코더 간 신뢰도", {"content_analysis"}, re.compile(
        r"코더\s*간\s*신뢰도|코더간|intercoder|inter-coder|krippendorff|"
        r"cohen'?s?\s*(?:κ|kappa)|scott'?s?\s*(?:π|pi)|\bICC\b|κ\s*=", re.I)),
    ("manipulation_check", "조작 점검", {"experiment"}, re.compile(
        r"조작\s*(?:점검|확인|검증)|manipulation\s+check", re.I)),
    ("attention_check", "주의 점검", {"experiment", "survey"}, re.compile(
        r"주의\s*(?:점검|확인)\s*문항|주의력\s*(?:점검|확인)|attention\s+check|"
        r"불성실\s*응답", re.I)),
    ("random_assignment", "무작위 배정", {"experiment"}, re.compile(
        r"무작위\s*(?:로\s*)?(?:할당|배정)|random(?:ly)?\s+assign", re.I)),
    ("common_method_bias", "공통방법편의 검정", {"survey"}, re.compile(
        r"공통\s*방법\s*편(?:의|향)|동일\s*방법\s*편(?:의|향)|common\s+method|harman", re.I)),
    ("irb", "IRB·연구윤리 승인", HUMAN_SUBJECT_DESIGNS, re.compile(
        r"\bIRB\b|생명\s*윤리|기관\s*윤리|윤리\s*위원회|연구\s*윤리\s*(?:심의|승인)|"
        r"ethics\s+(?:committee|board|approval)|informed\s+consent|(?:사전|서면)\s*동의", re.I)),
    ("collection_period", "수집 기간", {"platform_data", "content_analysis", "survey"},
     re.compile(
        r"(?:수집|조사|collected|기간|period)[^.\n]{0,60}(?:19|20)\d{2}\s*(?:년|[.\-/])\s*\d{1,2}|"
        r"(?:19|20)\d{2}\s*(?:년|[.\-/])\s*\d{1,2}[^.\n]{0,60}(?:수집|조사|collected|기간)", re.I)),
    ("collection_tool", "수집 도구", {"platform_data"}, re.compile(
        r"\bAPI\b|크롤러|크롤링|python|파이썬|selenium|beautifulsoup|scrap|"
        r"수집\s*도구|R\s*패키지", re.I)),
)

SENTENCE_SPLIT = re.compile(r"(?<=[.?!。])\s+|\n+")


def detect_designs(page_texts: Dict[int, str]) -> List[Dict[str, object]]:
    rows = []
    for design, pattern in DESIGN_PATTERNS.items():
        pages, hits = [], 0
        for page in sorted(page_texts):
            count = len(pattern.findall(page_texts[page]))
            if count:
                hits += count
                pages.append(page)
        if hits >= DESIGN_MIN_HITS:
            rows.append({"design": design, "hits": hits, "pages": pages[:10]})
    return sorted(rows, key=lambda row: -row["hits"])


def _find(pattern, page_texts: Dict[int, str], skip: set):
    pages, evidence = [], ""
    for page in sorted(page_texts):
        if page in skip:
            continue
        for sentence in SENTENCE_SPLIT.split(page_texts[page]):
            if pattern.search(sentence):
                if page not in pages:
                    pages.append(page)
                if not evidence:
                    evidence = " ".join(sentence.split())[:200]
    return pages, evidence


def _citation_check(citations: Sequence[Dict[str, object]], has_references: bool):
    unmatched = [
        "%s(%s) [p.%d]" % (row["author"], row["year"], row["page"])
        for row in citations if row.get("in_references") is False
    ]
    status = "present" if has_references and not unmatched else "absent"
    return status, unmatched


def run_report_checks(
    page_texts: Dict[int, str], designs: Sequence[Dict[str, object]],
    reference_pages: Sequence[int] = (),
    citations: Optional[Sequence[Dict[str, object]]] = None,
) -> List[Dict[str, object]]:
    """Existence checks for every item that applies to a detected design.

    Status is `present` (with the pages where it was found) or `absent`
    (pages empty: the whole manuscript outside the reference list was
    scanned). Checks for designs that were not detected are omitted.
    """
    detected = {row["design"] for row in designs}
    skip = set(reference_pages)
    rows = []
    for check, label, applies_to, pattern in CHECKS:
        matched = sorted(detected & applies_to) if applies_to else []
        if applies_to and not matched:
            continue
        pages, evidence = _find(pattern, page_texts, skip)
        rows.append({
            "check": check, "label": label, "designs": matched,
            "status": "present" if pages else "absent",
            "pages": pages[:5], "evidence": evidence,
        })
    if citations is None:
        from .preprocess import extract_citations

        citations = extract_citations(page_texts, list(reference_pages))
    if citations:
        status, unmatched = _citation_check(citations, bool(reference_pages))
        rows.append({
            "check": "citation_reference", "label": "본문 인용-참고문헌 대응",
            "designs": [], "status": status,
            "pages": list(reference_pages)[:5],
            "evidence": "참고문헌에서 찾지 못한 인용: " + ", ".join(unmatched[:10])
                        if unmatched else
                        ("참고문헌 절을 찾지 못함" if not reference_pages else ""),
        })
    return [dict(id="R%d" % index, **row) for index, row in enumerate(rows, start=1)]


def render_report_checks(rows: Sequence[Dict[str, object]]) -> str:
    """Compact text form for prompts and the final report."""
    if not rows:
        return "- 감지된 설계 유형이 없어 보고 점검 항목이 없음"
    lines = []
    for row in rows:
        if row["status"] == "present":
            where = ", ".join("[p.%d]" % page for page in row["pages"])
            lines.append("- %s %s: 보고됨 %s" % (row["id"], row["label"], where))
        else:
            note = " (%s)" % row["evidence"] if row.get("evidence") else ""
            lines.append("- %s %s: 원고에서 찾지 못함%s" % (row["id"], row["label"], note))
    return "\n".join(lines)


def render_automatic_checks(rows: Sequence[Dict[str, object]]) -> str:
    """Render deterministic statistics and reference checks with page evidence."""
    if not rows:
        return "- 자동 점검에서 확인할 후보가 없습니다."
    severity = {"important": "중요", "optional": "선택"}
    lines = []
    for row in rows:
        evidence = str(row.get("evidence", ""))
        if not re.search(r"\[p\.\d+\]", evidence):
            continue
        detail = row.get("message") or row.get("check") or row.get("kind") or "자동 점검 후보"
        lines.append("- **%s** %s: %s — %s" % (
            severity.get(row.get("severity"), "선택"), row.get("id", ""), detail, evidence))
    return "\n".join(lines) if lines else "- 자동 점검에서 확인할 후보가 없습니다."


SUFFICIENCY_QUESTIONS = {
    "survey": "표본 추출·응답/제외 흐름과 척도 타당도, 측정 시점이 주장 범위를 받치는가?",
    "experiment": "무작위로 조작한 변수와 측정만 한 변수를 구분하는가? 동시 처치와 조건별 제외를 보고했는가?",
    "content_analysis": "코딩 단위·범주와 코더 간 신뢰도를 재현할 수 있는가?",
    "platform_data": "좋아요·재시청·팔로우·시청시간의 복합 처치를 개별 신호 효과로 해석하는가? "
                     "영상 제외가 조건·시점별 노출 분포에 미치는 영향과 민감도를 확인했는가? "
                     "변화점의 입력(이진/비율 시계열), 비용함수·벌점·튜닝·불확실성을 재현할 수 있는가?",
}


def sufficiency_questions(pre, source_text: str) -> str:
    """Design-triggered questions, never assertions of absence. No LLM call."""
    designs = {row.get("design") for row in pre.get("designs", [])}
    if re.search(r"algorithm|recommend|sock.?puppet|\bbots?\b|알고리즘|추천", source_text, re.I):
        designs.add("platform_data")
    lines = ["- %s: %s" % (key, question) for key, question in SUFFICIENCY_QUESTIONS.items()
             if key in designs]
    if re.search(r"mediat|간접효과|매개", source_text, re.I):
        lines.append("- 매개: 조건별 간접효과의 유의성과 조건 간 간접효과 차이를 구분한다. "
                     "조절된 매개 지수/차이의 신뢰구간이 있는가? 상호작용이 없다고 확대하지 않는다.")
    if not lines:
        return ""
    if pre.get("referee_mode"):
        return ("<설계별 보고 충분성>\n" + "\n".join(lines) +
                "\npresent는 언급 존재이지 보고 충분성이 아니다. 설명이 일부 존재하나 세부 절차를 "
                "확인할 수 없으면 실제 설명 구절과 [p.N]을 인용해 보고 보완을 요구한다(원문으로 판단할 수 있으면 "
                "minor/major, verify는 원고 밖 정보가 필요할 때만). 입력의 해당 절에 아예 없는 항목은 "
                "R* absent면 evidence_kind=absence, 그 밖이면 evidence_kind=omission으로 쓴다. "
                "입력에서 잘린 쪽은 미보고로 단정하지 않고, 저자가 인정한 한계와 연구 목적을 함께 고려한다.\n"
                "</설계별 보고 충분성>")
    return ("<설계별 보고 충분성>\n" + "\n".join(lines) +
            "\npresent는 언급 존재이지 보고 충분성이 아니다. 설명이 일부 존재하나 세부 절차를 "
            "확인할 수 없으면 실제 설명 구절과 [p.N]을 인용한 severity=verify, evidence_kind=quote로 "
            "확인 요청을 남긴다. R* absent가 아니면 absence로 만들지 않는다. "
            "미열람을 미보고로 단정하지 않고, 저자가 인정한 한계와 연구 목적을 함께 고려한다.\n"
            "</설계별 보고 충분성>")


# -- manuscript-contradicts-finding checks (used by the editorial context-fit) ----
_DEFINE_AFTER = re.compile(
    r"^[\s\"'”’)\]」』]*(?:\([^)]{0,40}\)\s*)?(?:은|는|이란|란|을|를|이|가)?[\s,]*"
    r"(?:(?:은|는|이란|란)\s*)?(?:[^.\n]{0,60}?(?:으?로\s*정의|를\s*의미|을\s*의미|뜻한다|"
    r"말한다|이라\s*함|라고\s*정의|refers?\s+to|is\s+defined\s+as|are\s+defined\s+as|"
    r"means|is\s+operationali[sz]ed|defined\s+as|denotes))", re.I)
_DEFINE_BEFORE = re.compile(
    r"(?:정의(?:하|한다|하였|했)|define[sd]?|operationali[sz]e[sd]?|we\s+use\s+the\s+term|"
    r"본\s*연구에서(?:는)?)\s*[^.\n]{0,30}$", re.I)


def term_defined_pages(term: str, page_texts: Dict[int, str],
                       pages: Sequence[int]) -> List[int]:
    """Pages among `pages` where the manuscript itself defines `term`:
    the term followed by a definition cue, or a definition cue right before
    it. A plain mention is not a definition."""
    folded = " ".join(term.split())
    if len(folded) < 2:
        return []
    pattern = re.compile(re.escape(folded), re.I)
    found = []
    for page in pages:
        text = " ".join(page_texts.get(page, "").split())
        for match in pattern.finditer(text):
            after = text[match.end(): match.end() + 100]
            before = text[max(0, match.start() - 60): match.start()]
            if _DEFINE_AFTER.search(after) or _DEFINE_BEFORE.search(before):
                found.append(page)
                break
    return found
