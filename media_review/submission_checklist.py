"""Conservative, deterministic checks against the bundled journal rules only.

Text extraction cannot certify layout, metadata, language or APA compliance.
Those checks retain measurements but deliberately return ``check``.
"""

import re

from .knowledge import load_knowledge


_HEAD = re.compile(
    r"^\s*(?:\d+[.)]?\s*)?(국문\s*초록|영문\s*초록|초록|abstract|"
    r"핵심어|주제어|키워드|key\s*words?|서론|introduction|본문|"
    r"참고\s*문헌|references|부록|appendix)\s*[:：]?\s*(.*)$", re.I)


def _words(text):
    # Whitespace-delimited tokens, punctuation alone excluded; not a linguistic
    # tokenizer. Keep this definition stable and visible in the output.
    return len(re.findall(r"\S*[^\W_]\S*", text, re.UNICODE))


def _measure(page_texts):
    lines = [(p, line) for p, text in sorted(page_texts.items())
             for line in text.splitlines()]
    blocks = []
    for p, line in lines:
        match = _HEAD.match(line)
        if match:
            blocks.append({"heading": match[1].lower().replace(" ", ""),
                           "pages": [p], "text": match[2], "page": p})
        elif blocks:
            blocks[-1]["text"] += "\n" + line
            if p not in blocks[-1]["pages"]:
                blocks[-1]["pages"].append(p)
    abstracts = {}
    keywords = []
    for b in blocks:
        heading = b["heading"]
        if "초록" in heading or heading == "abstract":
            text = b["text"].strip()
            hangul = len(re.findall(r"[가-힣]", text))
            latin = len(re.findall(r"[A-Za-z]", text))
            lang = ("en" if heading in {"영문초록", "abstract"} else
                    "ko" if heading == "국문초록" else
                    "ko" if hangul > latin else "en")
            abstracts.setdefault(lang, []).append({
                **b, "words": _words(text), "characters": len(text),
                "hangul_characters": hangul, "latin_characters": latin})
        if heading in {"핵심어", "주제어", "키워드", "keyword", "keywords"}:
            # A keyword line ends at the newline, even without a later heading.
            text = b["text"].split("\n", 1)[0].strip()
            terms = [s.strip() for s in re.split(r"[,;，；·]", text) if s.strip()]
            keywords.append({"count": len(terms), "terms": terms,
                             "page": b["page"], "text": text})
    text = "\n".join(page_texts[p] for p in sorted(page_texts))
    return {"pages": len(page_texts), "words": _words(text),
            "characters": len(text), "abstracts": abstracts,
            "keywords": keywords, "blocks": blocks,
            "author_year_signals": len(re.findall(r"\((?:[^\n()]{1,80},?\s*)?(?:19|20)\d{2}[a-z]?\)", text)),
            "identity_signals": [dict(page=p, signals=sorted(set(re.findall(
                r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|교신저자|corresponding author|ORCID",
                value, re.I)))) for p, value in sorted(page_texts.items())
                if re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|교신저자|corresponding author|ORCID", value, re.I)]}


def build_submission_checklist(paper, target_journal):
    """Return sourced checks; no selected/known journal means no invented rules.

    Missing sections are detection uncertainty, not proven absence. ``pages``
    then denotes the actual searched scope, never a fabricated location.
    """
    if not target_journal:
        return None
    journal = next((j for j in load_knowledge("journal_requirements")
                    if target_journal in (j["journal_id"], j["name"])), None)
    if journal is None:
        return {"target_journal": target_journal, "status": "check",
                "message": "선택한 학술지의 규정이 지식 데이터에 없습니다.", "items": []}
    pages = {p: text for p, text in paper.page_texts.items()
             if type(p) is int and 1 <= p <= paper.page_count and text.strip()}
    m = _measure(pages)
    rows = []

    def add(rule, category, value, status="check", evidence=None, note=""):
        evidence = sorted(set(evidence if evidence is not None else pages))
        if not evidence:
            return  # no page evidence, no finding
        rows.append({"id": rule["id"] + ":" + category, "rule_id": rule["id"],
                     "category": category, "status": status, "measured": value,
                     "rule": rule["text"], "source_url": journal["source_url"],
                     "accessed": journal["accessed"], "pages": evidence,
                     "evidence": " ".join("[p.%d]" % p for p in evidence),
                     "note": note})

    for rule in journal["items"]:
        text = rule["text"]
        if re.search(r"분량|원고지|A4|제작비", text):
            add(rule, "length", {"page_count": paper.page_count,
                                  "extracted_pages": m["pages"], "words": m["words"],
                                  "characters": m["characters"]},
                note="단어는 공백 단위입니다. 원고지 환산·A4 크기·제외 범위·추가 비용은 수동 확인합니다. 대략적인 분량을 최대 제한으로 해석하지 않습니다.")
        if "초록" in text:
            for lang in ("ko", "en"):
                # Only evaluate languages actually mentioned by the rule.
                explicit = ("국문" in text if lang == "ko" else "영문" in text)
                if not explicit and not (lang == "ko" and "초록은 필수" in text):
                    continue
                found = m["abstracts"].get(lang, [])
                b = found[0] if found else None
                value = {"language": lang, "detected": bool(b),
                         "words": b["words"] if b else 0,
                         "characters": b["characters"] if b else 0,
                         "hangul_characters": b["hangul_characters"] if b else 0,
                         "latin_characters": b["latin_characters"] if b else 0}
                status = "check"
                note = "표제 기반 추정입니다. 초록 범위·언어와 대략적인 길이는 수동 확인합니다."
                # This exact upper bound is present in KJA's stored rule.
                limit = re.search(r"국문 초록은\s*([\d,]+)단어 이내", text)
                if b and lang == "ko" and limit and b["hangul_characters"]:
                    status = "pass" if b["words"] <= int(limit[1].replace(",", "")) else "fail"
                    note = "국문 초록 표제 아래의 공백 단위 단어 수 비교입니다."
                add(rule, "abstract_" + lang, value, status,
                    b["pages"] if b else None, note)
        if re.search(r"핵심어|키워드", text):
            bounds = re.search(r"(\d+)\s*[~～–-]\s*(\d+)개", text)
            if bounds:
                found = m["keywords"]
                for i, kw in enumerate(found or [None]):
                    count = kw["count"] if kw else 0
                    status = ("pass" if int(bounds[1]) <= count <= int(bounds[2]) else "fail") if kw else "check"
                    add(rule, "keywords_%d" % i, kw or {"count": 0, "detected": False},
                        status, [kw["page"]] if kw else None,
                        "쉼표·세미콜론·가운뎃점 구분 개수입니다. 초록 아래 배치와 키워드 분리 방식은 수동 확인합니다.")
        if "APA" in text or "논문 작성 지침" in text or "논문작성규정" in text:
            add(rule, "reference_style", {"author_year_signals": m["author_year_signals"],
                "reference_headings": sum(b["heading"] in {"참고문헌", "references"} for b in m["blocks"])},
                note="저자·연도 인용 신호만 측정합니다. APA 판본·정렬·인용과 목록의 일치는 수동 확인합니다.")
        if "구성 순서" in text or "별도 쪽" in text:
            add(rule, "required_sections", {"detected_headings": [
                {"heading": b["heading"], "page": b["page"]} for b in m["blocks"]]},
                note="규정에 명시된 구성·순서와 대조하십시오. 표제 미탐지는 부재를 뜻하지 않습니다.")
        if re.search(r"저자.*(?:삭제|제거)|개인정보를 제거|이중 맹검", text):
            signals = m["identity_signals"]
            add(rule, "anonymization", {"identity_signals": signals,
                "metadata_checked": False, "filename_checked": False},
                evidence=[s["page"] for s in signals] if signals else None,
                note="식별 신호는 저자 정보라는 확증이 아닙니다. 이름·소속·파일명·문서 속성을 직접 확인하십시오.")
    return {"target_journal": journal["journal_id"], "journal_name": journal["name"],
            "source_url": journal["source_url"], "accessed": journal["accessed"],
            "status": "fail" if any(r["status"] == "fail" for r in rows) else
                      "check" if not rows or any(r["status"] == "check" for r in rows) else "pass",
            "measurement_note": "PDF 추출 텍스트의 공백 단위 단어 수; 전체 길이는 초록·참고문헌 포함. 탐지 실패는 수동 확인.",
            "items": rows}


_DISPLAY_CATEGORY = {
    "length": "원고 분량", "abstract_ko": "국문 초록",
    "abstract_en": "영문 초록", "keywords_0": "키워드",
    "reference_style": "참고문헌 형식", "required_sections": "필수 구성",
    "anonymization": "익명성",
}


def _display_value(value):
    if value is None:
        return "미확인"
    if isinstance(value, (list, tuple, set)):
        return ", ".join(filter(None, (_display_value(item) for item in value)))
    if isinstance(value, dict):
        return "; ".join("%s: %s" % (key, _display_value(item))
                         for key, item in value.items())
    if isinstance(value, bool):
        return "예" if value else "아니오"
    return str(value)


def render_submission_checklist(checklist):
    if not checklist:
        return ""
    lines = ["# 투고 전 체크리스트", "", checklist.get("journal_name", checklist["target_journal"]),
             "", checklist.get("measurement_note", checklist.get("message", ""))]
    for row in checklist["items"]:
        lines += ["", "## %s · %s" % (
                      row["status"], _DISPLAY_CATEGORY.get(row["category"], row["category"])), "",
                  row["evidence"] + " · " + row["rule"], "",
                  "측정: " + _display_value(row["measured"]), "",
                  row["note"], "", "출처: " + row["source_url"]]
    return "\n".join(lines) + "\n"
