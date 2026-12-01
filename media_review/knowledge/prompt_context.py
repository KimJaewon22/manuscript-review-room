"""Bounded static guidance; never manuscript evidence or an extra model call."""

from itertools import zip_longest
import re

from . import load_knowledge

MAX_CONTEXT_CHARS = 1500
MAX_REPORT_ITEMS = 12
# Same check covered by a fetched source. Other fallback checks stay distinct.
VERIFIED_COVERAGE = {
    "RS-QUANT-02": {"RS-SVY-01", "RS-EXP-02"},
    "RS-QUANT-06": {"RS-EXP-04"},
}


def reporting_items(pre):
    designs = {row.get("design") for row in pre.get("designs", [])}
    if not designs:
        return []
    candidates = []
    for item in load_knowledge("reporting_standards"):
        family = item["id"].rsplit("-", 1)[0]
        if family == "RS-MED":
            applies = "mediation_moderation" in designs
        elif family == "RS-MEAS":
            applies = "cfa_measurement" in designs
        else:
            applies = bool(designs.intersection(item["applies_to"])) or "all" in item["applies_to"]
        if applies:
            candidates.append(item)
    verified = [item for item in candidates if item.get("verification") == "fetched"]
    verified_ids = {item["id"] for item in verified}
    fallback = [item for item in candidates if item not in verified
                and not VERIFIED_COVERAGE.get(item["id"], set()).intersection(verified_ids)]
    # Round robin preserves coverage when several designs/methods are detected.
    def interleave(items):
        groups = {}
        for item in items:
            groups.setdefault(item["id"].rsplit("-", 1)[0], []).append(item)
        return [item for row in zip_longest(*groups.values()) for item in row if item]
    return (interleave(verified) + interleave(fallback))[:MAX_REPORT_ITEMS]


def _append(lines, line, cap):
    if len("\n".join(lines + [line])) <= cap:
        lines.append(line)


def terminology_context(source_text):
    lines = ["<한국어 방법 용어>",
             "생성하는 설명은 아래 표기를 일관되게 쓰고 첫 등장에 원어를 병기한다. 원문 인용·evidence_quote·target.quote는 번역·수정하지 않는다."]
    for item in load_knowledge("terminology_ko_en"):
        # Method terms occupy TM-001..049; later entries concern substantive theories.
        if int(item["id"].split("-")[1]) > 49:
            continue
        if re.search(r"(?<!\w)" + re.escape(item["en"]) + r"(?!\w)", source_text, re.I) or item["ko"] in source_text:
            _append(lines, "- %s = %s" % (item["en"], item["ko"]), 400)
    return "\n".join(lines) if len(lines) > 2 else ""


def reviewer_context(pre, source_text, methods=False, role=None):
    terms = terminology_context(source_text)
    lines = []
    if methods:
        lines = ["<출처 기반 보고 점검 질문>",
                 "아래는 점검 지침이며 원고 근거가 아니다. 기존 [p.N]·S*·R* 규칙을 그대로 따른다. 미보고를 자동 확정하지 않는다."]
        cap = MAX_CONTEXT_CHARS - len(terms) - 2
        for item in reporting_items(pre):
            status = "확인" if item.get("verification") == "fetched" else "미검증 문헌 요약·보조"
            _append(lines, "- %s [%s] %s" % (item["id"], status, item["text"]), cap)
    base = "\n".join(lines + ([terms] if terms else []))
    extra = v2_context(pre, source_text, role) if role else ""
    return base + ("\n" + extra if extra else "")


def editorial_context(pre, source_text):
    terms = terminology_context(source_text)
    lines = []
    target = pre.get("target_journal")
    for journal in load_knowledge("journal_requirements") if target else []:
        if target not in (journal["journal_id"], journal["name"]):
            continue
        lines = ["<선택 투고지 규정: %s>" % journal["name"],
                 "출처 %s (확인일 %s). 원고 근거가 아니며, 원문에서 확인 가능한 사항만 기존 근거 규칙으로 검토한다." %
                 (journal["source_url"], journal["accessed"])]
        for item in journal["items"]:
            _append(lines, "- %s %s" % (item["id"], item["text"]), MAX_CONTEXT_CHARS - len(terms) - 2)
        break
    base = "\n".join(lines + ([terms] if terms else []))
    extra = v2_context(pre, source_text, "editorial")
    return base + ("\n" + extra if extra else "")


# ---------------------------------------------------------------------------
# knowledge_v2: pure-Python retrieval over the extra knowledge DBs. No model
# call, no embeddings. Everything is gated by pre["knowledge_v2"] so that the
# flag off reproduces the earlier prompts byte for byte.
# ---------------------------------------------------------------------------
import json
import math
import threading
from collections import Counter

from . import (KNOWLEDGE_DIR, load_article_type_checklists, load_method_pitfalls,
               load_review_criteria, load_scales)

V2_CAP = 2500           # added characters per prompt, all v2 blocks together
PITFALL_CAP, SCALE_CAP, EXEMPLAR_CAP, CRITERIA_CAP = 1000, 450, 800, 900
TYPE_CAP = 1200         # article-type checklist block; it comes first for non-empirical papers
TYPE_MIN_CONFIDENCE = 0.5
# detect_designs() names -> design names in each DB
_PITFALL_DESIGN = {"mediation_moderation": "mediation_moderation", "cfa_measurement": "sem_cfa",
                   "survey": "survey", "experiment": "experiment",
                   "content_analysis": "content_analysis", "qualitative": "qualitative",
                   "platform_data": "computational"}
_EXEMPLAR_DESIGN = {"survey": "survey", "mediation_moderation": "survey", "cfa_measurement": "survey",
                    "experiment": "experiment", "content_analysis": "content_analysis",
                    "qualitative": "qualitative", "platform_data": "computational"}
_A_CATEGORIES = {"theory", "writing", "reporting"}

_injected = {}
_lock = threading.Lock()


def reset_injected():
    with _lock:
        _injected.clear()


def injected_snapshot():
    with _lock:
        return {key: list(value) for key, value in _injected.items()}


def _note(role, ids):
    with _lock:
        bucket = _injected.setdefault(role, [])
        bucket.extend(i for i in ids if i not in bucket)


def tokens(text):
    """Lower-case words plus Hangul character bigrams (cheap Korean matching)."""
    text = str(text).casefold()
    out = re.findall(r"[a-z0-9]{2,}", text)
    for run in re.findall(r"[가-힣]+", text):
        out.extend(run[i:i + 2] for i in range(len(run) - 1))
    return out


def bm25_rank(query, docs, k1=1.5, b=0.75):
    """Indices of docs (token lists) ordered by BM25 against the query tokens."""
    if not docs:
        return []
    avg = sum(len(d) for d in docs) / len(docs) or 1.0
    df = Counter(t for d in docs for t in set(d))
    qtf = Counter(query)
    scores = []
    for index, doc in enumerate(docs):
        tf, score = Counter(doc), 0.0
        for term, weight in qtf.items():
            if term not in tf:
                continue
            idf = math.log(1 + (len(docs) - df[term] + 0.5) / (df[term] + 0.5))
            score += (idf * tf[term] * (k1 + 1)
                      / (tf[term] + k1 * (1 - b + b * len(doc) / avg)) * (1 + math.log(weight)))
        scores.append((-score, index))
    return [index for _, index in sorted(scores)]


def _load_items(name):
    data = json.loads((KNOWLEDGE_DIR / (name + ".json")).read_text(encoding="utf-8"))
    return data["items"]


def _query(text):
    return tokens(text[:20000])


def _designs(pre):
    return [row.get("design") for row in pre.get("designs", [])]


def _build(header, rows, cap):
    """Header plus whole lines while the block stays within cap characters."""
    lines, ids = [header], []
    for rid, line in rows:
        if len("\n".join(lines + [line])) > cap:
            break
        lines.append(line)
        ids.append(rid)
    return ("\n".join(lines), ids) if ids else ("", [])


def pitfall_block(pre, text, limit=8):
    wanted = [d for d in (_PITFALL_DESIGN.get(x) for x in _designs(pre)) if d]
    if not wanted:
        return "", []
    items = [i for i in load_method_pitfalls() if i["design"] in wanted]
    docs = [tokens(i["pitfall"] + " " + i["how_to_detect"]) for i in items]
    order = bm25_rank(_query(text), docs)
    # Detected-design order is the primary key, BM25 the tie-break (sort is stable).
    ranked = sorted(order, key=lambda idx: wanted.index(items[idx]["design"]))[:limit]
    rows = [(items[i]["id"], "- %s [%s] %s → 확인: %s" % (
        items[i]["id"], items[i]["severity_hint"], items[i]["pitfall"][:90],
        items[i]["how_to_detect"][:70])) for i in ranked]
    return _build("<방법 함정 후보 (지침, 원고 근거 아님)>", rows, PITFALL_CAP)


def scale_block(text):
    folded = text.casefold()
    rows = []
    for item in load_scales():
        hit = False
        for name in (item["name_en"], item["name_ko"], item["key"]):
            name = str(name).casefold().strip()
            if len(name) >= 3 and re.search(
                    r"(?<![a-z0-9가-힣])" + re.escape(name) + r"(?![a-z0-9])", folded):
                hit = True
                break
        if hit:
            rows.append((item["id"], "- %s: 원출처 %s, %s문항, 흔한 오용: %s" % (
                item["name_ko"], str(item["original_citation"])[:70], item.get("n_items") or "?",
                str(item["common_misuse"])[:70])))
    return _build("<원고에 나온 척도 (출처 확인용)>", rows[:4], SCALE_CAP)


def exemplar_block(pre, text, role, limit=4):
    wanted = {d for d in (_EXEMPLAR_DESIGN.get(x) for x in _designs(pre)) if d}
    items = _load_items("review_exemplars")
    if role == "B":
        items = [i for i in items if i["category"] not in _A_CATEGORIES] or items
    else:
        items = [i for i in items if i["category"] in _A_CATEGORIES] or items
    docs = [tokens(i["critique"] + " " + i["paper_topic"]) for i in items]
    order = bm25_rank(_query(text), docs)
    # Same design first, then BM25 relevance.
    ranked = sorted(order, key=lambda idx: 0 if items[idx]["design"] in wanted else 1)[:limit]
    rows = [(items[i]["id"], "- %s [%s/%s] %s" % (
        items[i]["id"], items[i]["category"], items[i]["severity"], items[i]["critique"][:140]))
        for i in ranked]
    return _build("<유사 논문에서 실제 심사자가 짚은 점 (예시일 뿐, 복사하지 말고 이 원고의 근거로만 판단)>",
                  rows, EXEMPLAR_CAP)


def criteria_block(pre):
    data = load_review_criteria()
    target = pre.get("target_journal")
    journals = {j["journal_id"]: j for j in data["journals"]}
    rows = []
    for item in data["items"]:
        journal = journals.get(item["journal_id"])
        if target and journal and target in (journal["journal_id"], journal["name"]):
            rows.append((item["id"], "- %s %s: %s" % (
                journal["name"], item["id"], (item.get("criterion") or item["text"])[:75])))
    rows += [(c["id"], "- 공통 %s: %s" % (c["id"], c["text"][:75])) for c in data["common_criteria"]]
    return _build("<국내 학술지 심사 관행 (우선순위 표현 보정용, 원고 근거 아님)>", rows, CRITERIA_CAP)


def article_type_block(pre, role):
    """Type-specific reporting items for A/B; '' for empirical, unknown or low confidence."""
    found = pre.get("article_type") or {}
    kind = found.get("type")
    if kind in (None, "", "empirical", "unknown") or role not in ("A", "B"):
        return "", []
    if float(found.get("confidence") or 0) < TYPE_MIN_CONFIDENCE:
        return "", []
    items = [i for i in load_article_type_checklists(kind, found.get("subtype"))
             if i["role"] == role]
    rows = [(i["id"], "- %s [%s] %s" % (i["id"], i["category"], i["text"])) for i in items]
    return _build("<논문 유형(%s%s) 보고 점검 (지침, 원고 근거 아님; 미보고를 자동 확정하지 않고 [p.N] 근거로만 판단)>" % (
        kind, "/" + found["subtype"] if found.get("subtype") else ""), rows, TYPE_CAP)


def v2_context(pre, text, role):
    """Added v2 text for reviewer A/B or the editor, within V2_CAP. '' when off."""
    if not pre.get("knowledge_v2"):
        return ""
    if role == "editorial":
        parts = [criteria_block(pre)]
    elif role == "B":
        parts = [pitfall_block(pre, text), scale_block(text), exemplar_block(pre, text, "B")]
    elif role == "A":
        parts = [exemplar_block(pre, text, "A", limit=3)]
    else:
        return ""
    if role in ("A", "B"):
        # Non-empirical papers: type items outrank design-derived blocks.
        parts.insert(0, article_type_block(pre, role))
    out, ids = [], []
    for block, block_ids in parts:
        if block and len("\n".join(out + [block])) <= V2_CAP:
            out.append(block)
            ids.extend(block_ids)
    _note(role, ids)
    return "\n".join(out)
