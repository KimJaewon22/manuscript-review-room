"""Opt-in, deterministic checks for common reporting elements."""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Mapping

from .models import Observation, ReviewArtifact
from .refcheck import check_references
from .sections import detect_sections

_HUMAN = re.compile(
    r"\b(?:participants?|respondents?|patients?|interviewees|human\s+subjects?|"
    r"survey(?:ed|s)?|questionnaire|focus\s+groups?)\b|"
    r"(?<![가-힣])(?:참여자|응답자|환자|면담|인터뷰|설문|조사대상자)(?![가-힣])", re.I)
_ETHICS = re.compile(
    r"\b(?:ethics?|ethical)\b.{0,55}\b(?:approv\w*|committee|board|clearance|waiv\w*|consent)\b|"
    r"\binstitutional\s+review\s+board\b|\birb\b|\binformed\s+consent\b|"
    r"\bethics\s+statement\b|"
    r"(?<![가-힣])(?:연구)?윤리.{0,15}(?:승인|심의|위원회|면제|동의)(?![가-힣])|"
    r"(?<![가-힣) ])동의(?:서|를|가)?\s*(?:받|확보|얻)(?![가-힣])", re.I)
_COUNT = re.compile(
    r"\b(?:n|N)\s*=\s*\d[\d,]*|\b(?:sample|total)\s+(?:size|of\s+\d)|"
    r"\b\d[\d,]*\s+(?:participants?|respondents?|subjects?|interviews?|interviewees|"
    r"patients?|videos?|articles?|posts?|tweets?|cases?|documents?|items?)\b|"
    r"(?<![\w])\d[\d,]*\s*명(?![가-힣])|"
    r"(?<![가-힣])(?:표본|참여자|응답자|면담|인터뷰).{0,16}\d[\d,]*\s*(?:명|건|개|편)?", re.I)
_CONTENT_ANALYSIS = re.compile(
    r"content\s+analys(?:is|es)|content-analytic|content\s+coding|codebook|coding\s+scheme|"
    r"intercoder|inter-coder|coded\s+(?:the\s+)?(?:articles?|posts?|videos?|news|documents?|tweets?|items?)|"
    r"(?<![가-힣])(?:내용분석|코드북|코딩\s*체계|코딩\s*틀)(?![가-힣])", re.I)
_RELIABILITY = re.compile(
    r"(?:inter[- ]?coder|inter[- ]?rater|coding)\s+(?:reliability|agreement)"
    r".{0,35}(?:=|:|was|of)?\s*0?\.\d+|"
    r"(?:krippendorff.?s?\s+alpha|cohen.?s\s+kappa|\bkappa\b|percent\s+agreement)"
    r".{0,25}(?:=|:|was|of)?\s*0?\.\d+|"
    r"(?<![가-힣])(?:코더|코딩|평정자).{0,16}(?:신뢰도|일치도|카파|크리펜도르프)"
    r".{0,20}(?:0?\.\d+|\d+\s*%)", re.I)
_QUAL = re.compile(r"qualitative|thematic\s+analys|focus\s+group|in-depth\s+interview|질적|주제\s*분석|심층\s*면담", re.I)
_EMPIRICAL = re.compile(r"survey|experiment|cohort|cross-sectional|participants?|respondents?|sample|interviews?|content\s+analys|설문|실험|참여자|응답자|표본|면담|인터뷰|내용분석", re.I)
_ABSTRACT = re.compile(r"(?im)^\s*abstract\s*[:.]?\s*$")
_END_ABSTRACT = re.compile(r"(?im)^\s*(?:introduction|background|methods?|methodology|results?|findings|목적|방법|결과)\s*[:.]?\s*$")
_METRIC = re.compile(
    r"(?P<metric>\b(?:n|N)\s*=\s*\d[\d,]*|\b\d+(?:\.\d+)?\s*%|"
    r"\b(?:OR|RR|HR|CI)\s*[=:]?\s*\d+(?:\.\d+)?(?:\s*[-–]\s*\d+(?:\.\d+)?)?)", re.I)
_METRIC_STOP = {"the", "and", "for", "was", "were", "with", "from", "this", "that", "these",
                "those", "among", "overall", "results", "reported", "showed", "found", "study",
                "participants", "respondents", "sample", "group", "groups", "percent", "percentage"}


def _flat(text: str) -> str:
    return " ".join(str(text or "").split())


def _sections(page_texts):
    spans = detect_sections(dict(page_texts))
    by_name = {}
    for span in spans:
        by_name.setdefault(span.name, []).extend(range(span.start_page, span.end_page + 1))
    return spans, {name: sorted(set(pages)) for name, pages in by_name.items()}


def _quote(page_texts, page):
    text = str(page_texts.get(page, ""))
    for line in text.splitlines():
        line = _flat(line)
        if 2 <= len(line) <= 200:
            return line[:200]
    return _flat(text)[:200]


def _context(page_texts, sections, names, cue=None):
    pages = sorted({page for name in names for page in sections.get(name, [])})
    if not pages:
        return [], "", ""
    first, last = pages[0], pages[-1]
    label = "/".join(names)
    page_range = "p.%d" % first if first == last else "pp.%d-%d" % (first, last)
    return pages, _quote(page_texts, first), "%s (%s)" % (label, page_range)


def _validated_missing_citation(item, page_texts, reference_pages):
    """Keep only a source-verifiable author-year citation absent by surname from refs."""
    page = int(item.get("page", 0))
    evidence = re.sub(r"^\[p\.\d+\]\s*", "", str(item.get("evidence", "")))
    match = re.fullmatch(r"(?P<author>.+?)\s*\((?P<year>(?:19|20)\d{2}[a-z]?)\)", evidence, re.I)
    if not match or page not in page_texts:
        return ""
    author, year = match.group("author").strip(), match.group("year")
    # This check concerns author-year pairs only, and the exact citation must
    # occur on its cited page. Never substitute an unrelated page heading.
    source = _flat(page_texts[page])
    citation_pattern = re.compile(re.escape(author) + r"\s*\(\s*" + re.escape(year) + r"\s*\)", re.I)
    cited = citation_pattern.search(source)
    if not cited:
        return ""
    surnames = re.findall(r"[A-Z\u00C0-\u024F][A-Za-z\u00C0-\u024F'’.-]{2,}", author)
    if not surnames:
        return ""
    refs = _flat(" ".join(page_texts.get(ref_page, "") for ref_page in reference_pages))
    surname_pattern = re.compile(r"(?<![A-Za-z\u00C0-\u024F])" + re.escape(surnames[0])
                                 + r"(?![A-Za-z\u00C0-\u024F])", re.I)
    if surname_pattern.search(refs):
        return ""
    return source[max(0, cited.start() - 90):min(len(source), cited.end() + 90)]


def _observation(check_id, claim, pages, quote, impact, action, confidence="medium"):
    return Observation(severity="verify", claim=claim, pages=pages,
                       evidence_quote=quote, impact=impact, action=action,
                       confidence=confidence)


def _numeric_mentions(text, page):
    rows = []
    for line in str(text or "").splitlines():
        clean = _flat(line)
        if not clean:
            continue
        for match in _METRIC.finditer(clean):
            context = clean[max(0, match.start() - 60):match.start()] + clean[match.end():match.end() + 45]
            words = {word.casefold() for word in re.findall(r"[A-Za-z]{3,}|[가-힣]{2,}", context)
                     if word.casefold() not in _METRIC_STOP}
            metric = match.group("metric").replace(" ", "").replace(",", "").casefold()
            unit = "percent" if "%" in metric else "n" if re.match(r"n=", metric, re.I) else "ratio"
            rows.append({"page": page, "metric": metric, "unit": unit,
                         "context": words, "quote": clean[:260]})
    return rows


def _abstract_pages(page_texts):
    for page, text in sorted(page_texts.items()):
        start = _ABSTRACT.search(str(text))
        if not start:
            continue
        tail = str(text)[start.end():]
        end = _END_ABSTRACT.search(tail)
        block = tail[:end.start()] if end else tail[:5000]
        return {page: block} if block.strip() else {}
    return {}


def _abstract_result_mismatches(page_texts, section_pages):
    abstracts = _abstract_pages(page_texts)
    results_pages = [page for page in section_pages.get("results", [])]
    if not abstracts or not results_pages:
        return []
    abstract_rows = [row for page, text in abstracts.items() for row in _numeric_mentions(text, page)]
    body_rows = [row for page in results_pages for row in _numeric_mentions(page_texts.get(page, ""), page)]
    candidates = []
    for left in abstract_rows:
        for right in body_rows:
            if left["unit"] != right["unit"] or left["metric"] == right["metric"]:
                continue
            shared = left["context"] & right["context"]
            union = left["context"] | right["context"]
            similarity = len(shared) / max(1, len(union))
            if len(shared) >= 2 and similarity >= 0.45:
                candidates.append((similarity, left, right))
    if not candidates:
        return []
    candidates.sort(key=lambda item: (-item[0], item[1]["page"], item[2]["page"]))
    # One strongest candidate only; this detector is a review prompt, not a full audit.
    similarity, left, right = candidates[0]
    return [{"abstract": left, "body": right, "similarity": round(similarity, 3)}]


def check_elements(page_texts: Mapping[int, str], pre: Mapping[str, object] | None = None) -> dict:
    """Return deterministic reporting checks; findings are all page-grounded and require review."""
    page_texts = {int(page): str(text or "") for page, text in page_texts.items()}
    pre = pre or {}
    spans, section_pages = _sections(page_texts)
    full_text = "\n".join(page_texts[page] for page in sorted(page_texts))
    article = pre.get("article_type") or {}
    article_kind = article.get("type", "unknown") if isinstance(article, dict) else str(article)
    design_text = " ".join(str(item) for item in pre.get("designs", []))
    empirical = article_kind == "empirical" or bool(_EMPIRICAL.search(full_text + " " + design_text))
    qualitative = bool(_QUAL.search(full_text + " " + design_text))
    rows = []
    checked = {}

    if empirical and article_kind not in {"review", "protocol", "conceptual", "commentary", "methods"}:
        has_humans = bool(_HUMAN.search(full_text))
        checked["ethics_approval"] = {"applicable": has_humans, "present": bool(_ETHICS.search(full_text))}
        if has_humans and not checked["ethics_approval"]["present"]:
            pages, quote, where = _context(page_texts, section_pages, ("method", "appendix"), _HUMAN)
            if pages and quote:
                obs = _observation("ethics_approval", f"{where}에서 연구 윤리 심의·동의 진술을 찾지 못했습니다.",
                                   pages, quote, "사람 대상 자료의 승인 또는 동의 여부를 확인할 수 없습니다.",
                                   "윤리 심의, 면제 또는 동의 절차를 해당 절에 명시하고 상태를 확인하세요.")
                rows.append({"check": "ethics_approval", "status": "not_found", "searched_pages": pages,
                             "section": where, "observation": obs})

        has_size = bool(_COUNT.search(full_text))
        checked["sample_size"] = {"applicable": has_humans, "present": has_size,
                                  "qualitative_relaxed": qualitative}
        if has_humans and not has_size:
            pages, quote, where = _context(page_texts, section_pages, ("method", "appendix"), _HUMAN)
            if pages and quote:
                confidence = "low" if qualitative else "medium"
                obs = _observation("sample_size", f"{where}에서 표본 또는 자료 규모 수치를 확인하지 못했습니다.",
                                   pages, quote, "표본의 규모와 분석 대상 수를 판단하기 어렵습니다.",
                                   "정량 연구는 N과 제외 기준을, 질적 연구는 참여자·자료 수와 선정 기준을 보고했는지 확인하세요.", confidence)
                rows.append({"check": "sample_size", "status": "not_found", "searched_pages": pages,
                             "section": where, "observation": obs})

    is_content_analysis = bool(_CONTENT_ANALYSIS.search(full_text))
    has_reliability = bool(_RELIABILITY.search(full_text))
    checked["intercoder_reliability"] = {"applicable": is_content_analysis, "present": has_reliability}
    if is_content_analysis and not has_reliability:
        pages, quote, where = _context(page_texts, section_pages, ("method", "appendix"), _CONTENT_ANALYSIS)
        if pages and quote:
            obs = _observation("intercoder_reliability", f"{where}에서 내용 코딩의 코더 간 신뢰도 수치를 찾지 못했습니다.",
                               pages, quote, "코딩 결과의 재현성과 일치도를 평가하기 어렵습니다.",
                               "코더 간 신뢰도 지표와 산출 대상·절차를 보고했는지 확인하세요.")
            rows.append({"check": "intercoder_reliability", "status": "not_found", "searched_pages": pages,
                         "section": where, "observation": obs})

    mismatches = _abstract_result_mismatches(page_texts, section_pages)
    checked["abstract_body_numeric_mismatch"] = {"applicable": bool(_abstract_pages(page_texts) and section_pages.get("results")),
                                                  "candidate_count": len(mismatches)}
    for item in mismatches:
        left, right = item["abstract"], item["body"]
        pages = sorted({left["page"], right["page"]})
        quote = left["quote"] + " | " + right["quote"]
        obs = _observation("abstract_body_numeric_mismatch",
                           f"초록의 {left['metric']}와 결과 절의 {right['metric']}가 서로 다릅니다.",
                           pages, quote, "요약 수치가 본문 결과와 다르면 독자가 결과를 잘못 이해할 수 있습니다.",
                           "원자료와 표를 대조해 초록 또는 본문 수치를 바로잡으세요.")
        rows.append({"check": "abstract_body_numeric_mismatch", "status": "candidate", "searched_pages": pages,
                     "section": "Abstract/Results", "similarity": item["similarity"], "observation": obs})

    reference_pages = section_pages.get("references", [])
    refs = check_references(page_texts, reference_pages)
    cited_missing = [row for row in refs if row.get("kind") == "cited_but_missing"]
    valid_missing = []
    for item in cited_missing:
        page = int(item["page"])
        quote = _validated_missing_citation(item, page_texts, reference_pages)
        if not quote:
            continue
        valid_missing.append((item, quote))
    checked["cited_reference_missing"] = {"applicable": bool(reference_pages),
                                            "candidate_count": len(valid_missing)}
    for item, quote in valid_missing:
        page = int(item["page"])
        obs = _observation("cited_reference_missing", f"본문 인용 {quote}와 일치하는 참고문헌 항목을 찾지 못했습니다.",
                           [page], quote, "독자가 해당 인용의 근거 문헌을 추적할 수 없습니다.",
                           "인용 저자·연도를 참고문헌 목록과 대조하고 누락된 항목을 추가하세요.")
        rows.append({"check": "cited_reference_missing", "status": "candidate", "searched_pages": reference_pages,
                     "section": "References", "observation": obs})

    observations = [row["observation"] for row in rows]
    artifact_lines = ["# 결정적 요소 점검", "", "자동 점검 후보입니다. 표시된 절과 쪽을 원문에서 확인하세요.", ""]
    if not rows:
        artifact_lines.append("보고 요소 부재 또는 불일치 후보를 찾지 못했습니다.")
    for row in rows:
        obs = row["observation"]
        page_refs = ", ".join(f"p.{page}" for page in obs.pages)
        artifact_lines.append(f"- **{row['check']}** — {row['section']}; 검색 범위: {page_refs}. {obs.claim} 근거: “{obs.evidence_quote}”")
    artifact = ReviewArtifact("element_checks", "결정적 요소 점검", "\n".join(artifact_lines),
                              metadata={"checks": checked}, observations=observations)
    return {"checked": checked, "findings": rows, "observations": observations,
            "artifact": artifact, "section_pages": section_pages}
