"""Deterministic validation and rendering for specialist observations."""

import json
import hashlib
import re
from difflib import SequenceMatcher
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

from .models import ABSENCE_KINDS, Observation, ReviewArtifact
from .omission_check import (
    OMISSION_INVALID, OMISSION_PRESENT, OMISSION_TRUNCATED, check_omission, screen_unverifiable,
)
from .display_names import display_name


SEVERITIES = {"strength", "major", "minor", "verify"}
CONFIDENCES = {"high", "medium", "low"}
REVISION_PROBLEMS = {"overclaim", "scope_mismatch", "missing_report",
                     "design_issue", "terminology", "other"}
REVISION_DOMAINS = {"effects_journalism", "communication_theory",
                    "advertising_marketing", "platform_algorithm"}
REVISION_TYPES = {"rewrite", "supplementary_analysis"}
REVISION_PRIORITIES = {"critical", "important", "optional"}

_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_HANGUL = re.compile(r"[\uac00-\ud7af]")
_EVIDENCE_TOKEN = re.compile(r"[0-9a-z가-힣]+", re.I)


def rematch_evidence_quote(quote: str, page_texts: Mapping[int, str],
                           threshold: float = 0.88):
    """Find a quote on the closest source page; return original text and score.

    Exact normalized matches are accepted at any length. Fuzzy rematching is
    deliberately stricter: at least five words and a high token-sequence
    similarity are required, so a paraphrase cannot be promoted to evidence.
    """
    wanted = str(quote or "").strip()
    if not wanted:
        return None
    flat_wanted = " ".join(wanted.split()).casefold()
    wanted_tokens = [m.group(0).casefold() for m in _EVIDENCE_TOKEN.finditer(wanted)]
    best = None
    for page, text in sorted(page_texts.items()):
        flat = " ".join(str(text).split())
        flat_folded = flat.casefold()
        exact_at = flat_folded.find(flat_wanted)
        if exact_at >= 0:
            candidate = (1.0, page, flat[exact_at:exact_at + len(flat_wanted)])
            if best is None or candidate[0] > best[0]:
                best = candidate
            continue
        if len(wanted_tokens) < 5:
            continue
        tokens = list(_EVIDENCE_TOKEN.finditer(str(text)))
        page_words = [m.group(0).casefold() for m in tokens]
        n = len(wanted_tokens)
        for size in range(max(1, n - 2), n + 3):
            for start in range(0, len(tokens) - size + 1):
                end = start + size - 1
                candidate_tokens = page_words[start:end + 1]
                score = SequenceMatcher(None, wanted_tokens, candidate_tokens,
                                        autojunk=False).ratio()
                # Token-level matching misses minor OCR/typing errors inside a word.
                # Keep this conservative and require the overall sequence score too.
                if len(candidate_tokens) == len(wanted_tokens):
                    char_score = SequenceMatcher(
                        None, " ".join(wanted_tokens), " ".join(candidate_tokens),
                        autojunk=False).ratio()
                    score = max(score, char_score)
                if best is not None and score <= best[0]:
                    continue
                excerpt = str(text)[tokens[start].start():tokens[end].end()]
                best = (score, page, excerpt)
    if best is None or best[0] < threshold:
        return None
    return {"page": best[1], "quote": best[2], "similarity": round(best[0], 3)}


def has_chinese_language(text: str) -> bool:
    """Flag substantial Han-only output while allowing occasional Korean Hanja."""
    value = str(text or "")
    han = len(_HAN.findall(value))
    if han < 3:
        return False
    hangul = len(_HANGUL.findall(value))
    return hangul == 0 or han / float(han + hangul) >= 0.20


# Model-written observation fields only; evidence_quote may legitimately
# carry Hanja from the manuscript and is never checked.
OBSERVATION_LANGUAGE_FIELDS = ("claim", "impact", "action")


def observation_has_chinese(obs) -> bool:
    return any(has_chinese_language(getattr(obs, key, ""))
               for key in OBSERVATION_LANGUAGE_FIELDS)

# Specificity gate (structure_review_media 4.4). A `rewrite` must carry an
# actual replacement sentence; a bare directive to the author ("…를 완화하라")
# is generic. Endings below address the author, not the manuscript's reader.
_DIRECTIVE_END = re.compile(
    r"(?:하라|해라|할\s*것|하십시오|하세요|주십시오|주세요|바란다|바람|"
    r"권장한다|권고한다|제안한다|(?:수정|보완|명시|추가|삭제|완화|제시|기술|서술|"
    r"보고|설명|변경|교체|재작성)해야\s*한다)\s*[.!。]*$")
_DIRECTIVE_START = re.compile(
    r"^(?:please\s+)?(?:revise|rephrase|rewrite|add|clarify|remove|state|"
    r"report|replace|soften|tone\s+down|consider)\b", re.I)
_QUOTED = re.compile(r"[“\"'‘「『]([^”\"'’」』]{8,})[”\"'’」』]")
_OBJECT_ID = r"(?P<object_id>[A-Z]?\d{1,3}(?:[-–][A-Z]?\d{1,3})?[A-Za-z]?)"
_OBJECT_REF = re.compile(
    r"(?<![가-힣A-Za-z])(?P<label>표|그림|Table|Figure|Fig\.?)\s*" + _OBJECT_ID,
    re.I)
_OBJECT_CAPTION = re.compile(
    r"^[\s<\[(＜]*(?P<label>표|그림|Table|Figure|Fig\.?)\s*" + _OBJECT_ID
    + r"(?=\s|[:.)\]>]|$)", re.I | re.M)
_ABSENCE_CUE = re.compile(
    r"\b(?:missing|absent|not\s+(?:present|included|reported|referenced|cited)|no)\b|"
    r"없(?:음|다|는|습니다)|누락|미포함|미제공|미보고|찾을\s*수\s*없", re.I)
_REFERENCE_CUE = re.compile(r"참고\s*문헌|\breferences?\b|bibliograph|works\s+cited", re.I)
_REFERENCE_HEADING = re.compile(
    r"(?im)^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(?:references?|bibliography|works\s+cited|"
    r"참고\s*문헌)(?:\s+[A-Z](?:\s*[-–]\s*[A-Z])?)?\s*$")
_STAT_REF = re.compile(r"(?<![A-Za-z0-9])S\d+(?!\d)")  # Korean particles follow ids


EVIDENCE_KINDS = {"quote", "absence", "omission"}
ABSENCE_CONTRADICTED = "absence_contradicted"
ABSENCE_UNKNOWN_CHECK = "absence_unknown_check"
ABSENCE_SOURCE_CONFLICT = "absence_source_conflict"
SECTION_PRESENCE_CONFLICT = "section_presence_conflict"


def _object_key(value: str) -> str:
    value = value.replace("–", "-").casefold()
    return re.sub(r"(?<=\d)[a-z]$", "", value)


def _reference_material_present(text: str) -> bool:
    if _REFERENCE_HEADING.search(text):
        return True
    # Some appendices use alphabetic reference labels instead of a heading.
    labels = set(re.findall(
        r"(?im)^\s*([A-Z])\s*[.)]\s+[^\n]{12,}(?:\b(?:19|20)\d{2}\b|doi\s*:?)", text))
    return len(labels) >= 2


def absence_claim_conflicts(claim: object,
                            page_texts: Optional[Mapping[int, str]]) -> bool:
    """Check explicit absence claims against all extracted manuscript pages.

    This is independent of optional source-recheck LLM calls. Captions prove
    a figure/table exists; body mentions prove a claim of non-mention false;
    reference headings and alphabetic lists prove reference material exists.
    """
    claim = str(claim or "")
    if not _ABSENCE_CUE.search(claim):
        return False
    full_text = "\n".join(str(value) for value in (page_texts or {}).values())
    refs_claimed = bool(_REFERENCE_CUE.search(claim))
    if refs_claimed:
        # If the claim alleges a particular cited source is absent, check the
        # full manuscript for author/year or an in-text numeric citation.
        author_year = re.search(r"([A-Z][A-Za-z'’.-]{1,40})\s*[,()]?\s*((?:19|20)\d{2}[a-z]?)", claim)
        if author_year:
            normalized_text = " ".join(full_text.split()).casefold()
            cited_form = (re.escape(author_year.group(1))
                          + r"[^.]{0,24}" + re.escape(author_year.group(2)))
            if re.search(cited_form, normalized_text, re.I):
                return True
        numeric_cites = re.findall(r"\[(\d{1,4}(?:\s*[-–]\s*\d{1,4})?)\]", claim)
        source_cites = set(re.findall(r"\[(\d{1,4}(?:\s*[-–]\s*\d{1,4})?)\]", full_text))
        if any(cite in source_cites for cite in numeric_cites):
            return True
        if not author_year and re.search(
                r"no\s+references?|references?.{0,16}(?:missing|absent|not\s+present)|"
                r"참고\s*문헌.{0,16}(?:없|누락)|(?:없|누락).{0,16}참고\s*문헌", claim, re.I):
            return _reference_material_present(full_text)

    refs = list(_OBJECT_REF.finditer(claim))
    if not refs:
        # Generic claim that no figures/tables exist.
        kind = "table" if re.search(r"표|\btable\b", claim, re.I) else (
            "figure" if re.search(r"그림|\bfigure\b|\bfig\.?\b", claim, re.I) else "")
        if not kind:
            return False
        labels = list(_OBJECT_CAPTION.finditer(full_text))
        return any(("표" in m.group("label") or "table" in m.group("label").casefold())
                   == (kind == "table") for m in labels)

    # Distinguish a missing caption/object from a claim that an item is not
    # cited in prose: the latter is contradicted by any full-text mention.
    mention_claim = bool(re.search(r"언급|참조|인용|referenc|mention|cite", claim, re.I))
    source_pattern = _OBJECT_REF if mention_claim else _OBJECT_CAPTION
    available = [(m.group("label"), _object_key(m.group("object_id")))
                 for m in source_pattern.finditer(full_text)]
    for ref in refs:
        target_label = ref.group("label")
        target_kind = "table" if target_label.casefold() in {"표", "table"} else "figure"
        target = _object_key(ref.group("object_id"))
        for label, found in available:
            found_kind = "table" if label.casefold() in {"표", "table"} else "figure"
            if found_kind != target_kind:
                continue
            if found == target or (target.isdigit() and found.startswith(target) and
                                   found[len(target):].isalpha()):
                return True
    return False


_SECTION_ABSENCE_CUE = re.compile(
    r"\b(?:missing|absent|not\s+(?:present|included|provided|reported|shown|available)|"
    r"no|lacks?|omitted|truncated|cut\s+off)\b|"
    r"\uc5c6(?:\uc74c|\ub2e4|\ub294|\uc2b5\ub2c8\ub2e4)|\ub204\ub77d|"
    r"\ubbf8\uc81c\uacf5|\ubbf8\ubcf4\uace0|\uc798\ub9ac|\ubc1c\ucde8.{0,24}"
    r"(?:\uc5c6|\ub204\ub77d|\uc798\ub9ac|\uc81c\uacf5\ub418\uc9c0)", re.I)

_SECTION_CLAIM_TARGETS = (
    ("methods", re.compile(
        r"\b(?:methods?|methodology|research\s+design|procedure|data\s+collection|"
        r"coding|analysis)\b|\uc5f0\uad6c\s*\ubc29\ubc95|\ubc29\ubc95\ub860|"
        r"\uc5f0\uad6c\s*\uc124\uacc4|\uc808\ucc28|\uc790\ub8cc\s*\uc218\uc9d1|"
        r"\ucf54\ub529|\ubd84\uc11d", re.I),
     re.compile(
        r"(?im)^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(?:materials\s+and\s+methods?|"
        r"methods?|methodology|research\s+design|study\s+design|procedures?|"
        r"data\s+collection|coding\s+(?:procedure|scheme)|analysis\s+strategy|"
        r"\uc5f0\uad6c\s*\ubc29\ubc95(?:\ub860)?|\uc5f0\uad6c\s*\uc124\uacc4|"
        r"\uc5f0\uad6c\s*\uc808\ucc28|\ubd84\uc11d\s*\uc808\ucc28|"
        r"\ucf54\ub529\s*\uc808\ucc28|\uc790\ub8cc\s*\uc218\uc9d1)\b[^.!?\n]{0,100}$")),
    ("results", re.compile(
        r"\b(?:results?|findings?)\b|\uacb0\uacfc|\ubd84\uc11d\s*\uacb0\uacfc", re.I),
     re.compile(
        r"(?im)^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(?:results?|findings?|"
        r"\uacb0\uacfc|\ubd84\uc11d\s*\uacb0\uacfc)\b[^.!?\n]{0,100}$")),
    ("sample", re.compile(
        r"\b(?:sample|participants?|respondents?|sampling|recruitment)\b|"
        r"\ud45c\ubcf8|\ucc38\uc5ec\uc790|\uc751\ub2f5\uc790|\uc870\uc0ac\ub300\uc0c1|\ud45c\uc9d1", re.I),
     re.compile(
        r"(?im)^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(?:sample|participants?|"
        r"respondents?|sampling|recruitment|\ud45c\ubcf8|\ucc38\uc5ec\uc790|"
        r"\uc751\ub2f5\uc790|\uc870\uc0ac\ub300\uc0c1)\b[^.!?\n]{0,100}$")),
    ("limitations", re.compile(
        r"\b(?:limitations?|future\s+(?:research|work|studies))\b|"
        r"\ud55c\uacc4|\ud6c4\uc18d\s*\uc5f0\uad6c|\uc81c\uc5b8", re.I),
     re.compile(
        r"(?im)^\s*(?:\d+(?:\.\d+)*[.)]?\s*)?(?:limitations?|"
        r"study\s+limitations?|future\s+(?:research|work|studies)|"
        r"\uc5f0\uad6c\uc758\s*\ud55c\uacc4|\ud55c\uacc4(?:\s*\ubc0f\s*\uc81c\uc5b8)?|"
        r"\ud6c4\uc18d\s*\uc5f0\uad6c|\uc81c\uc5b8)\b[^.!?\n]{0,100}$")),
)


# A claim that the title/abstract itself was not provided (the reviewer's input
# lacked it); distinct from "the abstract does not report X".
_ABSTRACT_NOT_PROVIDED = re.compile(
    r"(?:제목|초록|abstract)[^.\n]{0,14}?(?:원문|자체|전문|텍스트|본문)?[^.\n]{0,6}?"
    r"(?:제공되지|제공되어\s*있지|제공된\s*(?:발췌|입력|원고)에서\s*확인|"
    r"입력에\s*(?:없|포함되지)|발췌에서\s*확인)|"
    r"(?:no|without|missing)\s+(?:title\s+(?:or|and)\s+)?abstract\s+(?:was\s+)?(?:provided|supplied|included)|"
    r"abstract\s+(?:is|was)\s+not\s+(?:provided|supplied|included)", re.I)
_ABSTRACT_HEADING = re.compile(
    r"(?im)^\s*(?:abstract|summary|초\s*록|국문\s*초록)\s*[:.]?\s*(?:$|\S)")


def abstract_absence_conflicts(
    claim: object, page_texts: Optional[Mapping[int, str]],
) -> bool:
    """True when the claim says the abstract was not provided but a heading
    for it opens a line on one of the first three manuscript pages."""
    if not page_texts or not _ABSTRACT_NOT_PROVIDED.search(str(claim or "")):
        return False
    return any(_ABSTRACT_HEADING.search(str(page_texts[page]))
               for page in sorted(page_texts)[:3])


def section_absence_conflicts(
    claim: object, page_texts: Optional[Mapping[int, str]],
) -> List[str]:
    """Return section labels contradicted by headings in the full manuscript."""
    claim = str(claim or "")
    if page_texts and abstract_absence_conflicts(claim, page_texts):
        return ["abstract"]
    if not _SECTION_ABSENCE_CUE.search(claim) or not page_texts:
        return []
    full_text = "\n".join(str(value) for value in page_texts.values())
    return [label for label, claim_pattern, source_pattern in _SECTION_CLAIM_TARGETS
            if claim_pattern.search(claim) and source_pattern.search(full_text)]


def check_absence(check_id: object,
                  report_checks: Optional[Iterable[Mapping[str, object]]],
                  ) -> Tuple[Optional[Mapping[str, object]], Optional[str]]:
    """Deterministic gate for an absence claim: the pre.json R* row must
    exist and say `absent`. Returns (row, None) or (None, rejection category).
    The model can never assert an absence outside this list."""
    row = next((item for item in report_checks or ()
                if isinstance(check_id, str) and item.get("id") == check_id), None)
    if row is None:
        return None, ABSENCE_UNKNOWN_CHECK
    if row.get("status") != "absent":
        return None, ABSENCE_CONTRADICTED
    return row, None


def absence_text(row: Mapping[str, object]) -> str:
    """Report wording, built from the check row and never from model output."""
    return "원고 전체에서 %s 보고 없음(자동 점검 %s)" % (row.get("label", ""), row["id"])


def _norm(text: str) -> str:
    return re.sub(r"[\s\"'“”‘’「」『』.,·]", "", text).casefold()


def _instruction_only(text: str) -> bool:
    sentences = [part.strip() for part in re.split(r"(?<=[.!?。])\s+|\n+", text)
                 if part.strip()]
    return bool(sentences) and all(
        _DIRECTIVE_END.search(part) or _DIRECTIVE_START.search(part)
        for part in sentences)


def revision_is_specific(row: Mapping[str, object], page_texts: Mapping[int, str],
                         stat_ids: Optional[Iterable[str]] = None) -> bool:
    """True when a revision says exactly what to change.

    rewrite: the proposal differs from target.quote and is not only a
    directive (a quoted replacement inside a directive counts).
    supplementary_analysis: names an S* stat id, a table/figure number the
    manuscript has, or a quoted variable term found in the manuscript.
    """
    proposal = str(row.get("proposed_text", "")).strip()
    target = _norm(str((row.get("target") or {}).get("quote", "")))
    if row.get("revision_type") == "rewrite":
        quoted = [_norm(part) for part in _QUOTED.findall(proposal)]
        if any(part and part != target for part in quoted):
            return True
        return _norm(proposal) != target and not _instruction_only(proposal)
    text = "%s %s" % (proposal, row.get("reason", ""))
    manuscript = " ".join(" ".join(value.split()) for value in page_texts.values())
    known = set(stat_ids) if stat_ids is not None else None
    if any(known is None or ref in known for ref in _STAT_REF.findall(text)):
        return True
    for match in _OBJECT_REF.finditer(text):
        label = match.group("label")
        kind = "table" if label.casefold() in {"표", "table"} else "figure"
        target_id = _object_key(match.group("object_id"))
        for source in _OBJECT_REF.finditer(manuscript):
            source_label = source.group("label")
            source_kind = "table" if source_label.casefold() in {"표", "table"} else "figure"
            source_id = _object_key(source.group("object_id"))
            if source_kind == kind and (
                    source_id == target_id or
                    (target_id.isdigit() and source_id.startswith(target_id)
                     and source_id[len(target_id):].isalpha())):
                return True
    terms = re.findall(r"[“\"'‘「『]([^”\"'’」』]{2,40})[”\"'’」』]", text)
    folded = manuscript.casefold()
    return any(" ".join(term.split()).casefold() in folded for term in terms)


def validate_revisions(text: str, page_texts: Mapping[int, str],
                       observations: Iterable[Observation],
                       stat_ids: Optional[Iterable[str]] = None,
                       report_checks: Optional[Iterable[Mapping[str, object]]] = None,
                       ) -> Tuple[List[dict], Dict[str, int]]:
    """Apply the seven schema rules and the specificity gate; return only
    source-grounded revisions. `stat_ids` (pre.json S*) narrows which S*
    references count; None accepts any S* id. `report_checks` (pre.json R*)
    is the only source of absence evidence: `{"kind":"absence","check_id":"R3"}`
    passes when that row is `absent`; without the list every absence fails."""
    report_checks = list(report_checks) if report_checks is not None else None
    stat_ids = list(stat_ids) if stat_ids is not None else None
    counts: Dict[str, int] = {}
    def reject(category: str) -> None:
        counts[category] = counts.get(category, 0) + 1

    try:
        payload = _json_object(text)
    except (ValueError, TypeError):
        reject("revision_schema_invalid")
        return [], counts
    rows = payload.get("revisions") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        reject("revision_schema_invalid")
        return [], counts
    observed = {item.observation_id: item for item in observations}
    normalized = {page: " ".join(value.split()).casefold()
                  for page, value in page_texts.items()}
    valid = []
    for row in rows:
        if not isinstance(row, dict):
            reject("revision_schema_invalid")
            continue
        evidence = row.get("evidence")
        if not isinstance(evidence, list) or not evidence:
            reject("revision_no_evidence")
            continue
        absence_items = [item for item in evidence
                         if isinstance(item, dict) and item.get("kind") == "absence"]
        if absence_items:
            # Absence is a fact about the whole text a person must confirm:
            # always flagged, and capped at 'important' (never 'critical').
            row = {**row, "needs_human_judgment": True, "needs_verification": True,
                   "priority": "important" if row.get("priority") == "critical"
                   else row.get("priority")}
            if not str(row.get("request", "")).strip():
                row["request"] = "저자에게 %s 보고 여부 확인 요청" % ", ".join(
                    str(item.get("check_id")) for item in absence_items)
        target = row.get("target")
        links = row.get("linked_observation_ids")
        if (not isinstance(target, dict) or not isinstance(links, list)
                or row.get("problem_type") not in REVISION_PROBLEMS
                or row.get("domain") not in REVISION_DOMAINS
                or row.get("revision_type") not in REVISION_TYPES
                or row.get("priority") not in REVISION_PRIORITIES
                or not isinstance(row.get("needs_human_judgment"), bool)
                or not isinstance(row.get("needs_verification"), bool)
                or any(not str(row.get(key, "")).strip()
                       for key in ("reason", "proposed_text"))
                or (row.get("needs_verification") and not str(row.get("request", "")).strip())):
            reject("revision_schema_invalid")
            continue
        if any(has_chinese_language(row.get(key, ""))
               for key in ("reason", "proposed_text", "request")):
            reject("revision_language_error")
            continue
        def quote_on_page(item: dict) -> bool:
            page, quote = item.get("page"), item.get("quote")
            return (type(page) is int and page in normalized
                    and isinstance(quote, str) and bool(quote.strip())
                    and " ".join(quote.split()).casefold() in normalized[page])

        clean_evidence, failure = [], None
        for item in evidence:
            if isinstance(item, dict) and item.get("kind") == "absence":
                check, failure = check_absence(item.get("check_id"), report_checks)
                if failure:
                    break
                clean_evidence.append({
                    "kind": "absence", "check_id": check["id"],
                    "quote": absence_text(check),
                    "citation": "자동 점검 %s" % check["id"]})
            elif (isinstance(item, dict) and item.get("kind", "quote") == "quote"
                  and quote_on_page(item)):
                clean_evidence.append({
                    "page": item["page"], "quote": item["quote"].strip(),
                    "citation": "[p.%d]" % item["page"]})
            else:
                failure = "revision_quote_mismatch"
                break
        if failure:
            reject(failure)
            continue
        if not quote_on_page(target):
            reject("revision_target_mismatch")
            continue
        if not revision_is_specific(row, page_texts, stat_ids):
            reject("revision_generic")
            continue
        known_links = list(dict.fromkeys(
            link for link in links if isinstance(link, str) and link in observed))
        if (row["priority"] == "critical" and not any(
                observed[link].severity == "major" for link in known_links)):
            reject("revision_priority_invalid")
            continue
        clean = {key: row[key] for key in (
            "problem_type", "domain", "reason", "revision_type",
            "proposed_text", "priority", "needs_human_judgment",
            "needs_verification")}
        clean["target"] = {"page": target["page"], "quote": target["quote"].strip()}
        clean["evidence"] = clean_evidence
        clean["linked_observation_ids"] = known_links
        if clean["needs_verification"]:
            clean["request"] = str(row["request"]).strip()
        canonical = "%s|%s|%s" % (clean["target"]["quote"],
                                   clean["proposed_text"], clean["target"]["page"])
        clean["id"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]
        clean["user_reaction"] = {"status": None, "note": ""}
        valid.append(clean)
    return valid, counts


def render_revisions(rows: Iterable[dict], reactions: Optional[Mapping[str, dict]] = None) -> str:
    rows = list(rows)
    if not rows:
        return "검증을 통과한 수정안이 없습니다."
    reactions = reactions or {}
    blocks = []
    for row in rows:
        reaction = reactions.get(row["id"], {})
        label = " (이의)" if reaction.get("status") == "disputed" else ""
        evidence = "; ".join(
            "%s" % item["quote"] if item.get("kind") == "absence"
            else "“%s” %s" % (item["quote"], item["citation"])
            for item in row["evidence"])
        blocks.append("### 수정안 %s%s\n\n- 대상: “%s” [p.%d]\n- 근거: %s\n"
                      "- 유형: %s / 우선순위: %s\n- 이유: %s\n- 제안: %s%s" % (
                          row["id"], label, row["target"]["quote"],
                          row["target"]["page"], evidence, row["revision_type"],
                          row["priority"], row["reason"], row["proposed_text"],
                          "\n- 확인 필요: %s" % row.get("request", "")
                          if row["needs_verification"] else "")
                      + ("\n- 사람 확인 필요: 자동 점검 기반 부재 근거" if any(
                          item.get("kind") == "absence" for item in row["evidence"])
                         else ""))
    return "\n\n".join(blocks)

# Maps the Korean rejection messages produced below onto stable categories.
# Kept as a separate lookup rather than changing validate_observations'
# return shape, so a run can be diagnosed ("the model keeps inventing
# quotes" vs. "the model keeps emitting bad JSON") without every caller
# having to handle a new tuple element.
_ERROR_CATEGORIES = (
    (ABSENCE_SOURCE_CONFLICT, ABSENCE_SOURCE_CONFLICT),
    (SECTION_PRESENCE_CONFLICT, SECTION_PRESENCE_CONFLICT),
    ("output_language_error", "output_language_error"),
    ("유효한 JSON 객체가 아님", "json_invalid"),
    ("observations가 배열이 아님", "schema_invalid"),
    ("관찰이 객체가 아님", "schema_invalid"),
    ("severity 오류", "severity_invalid"),
    ("confidence 오류", "confidence_invalid"),
    ("페이지 오류", "page_invalid"),
    ("근거 인용문이 지정 페이지에 없음", "quote_page_mismatch"),
    ("근거 인용문이 입력에 없음", "quote_not_found"),
    ("필수 필드 누락", "missing_field"),
    ("부재 근거가 점검표와 모순", ABSENCE_CONTRADICTED),
    ("점검표에 없는 부재 근거", ABSENCE_UNKNOWN_CHECK),
    ("근거 종류 오류", "evidence_kind_invalid"),
    (OMISSION_PRESENT, OMISSION_PRESENT),
    (OMISSION_TRUNCATED, OMISSION_TRUNCATED),
    ("누락 근거 오류", OMISSION_INVALID),
    ("강점에는 부재 근거를 쓸 수 없음", "absence_invalid"),
)


def classify_validation_error(message: str) -> str:
    for marker, category in _ERROR_CATEGORIES:
        if marker in message:
            return category
    return "other"


def _json_object(text: str) -> Dict[str, object]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    return json.loads(text)


def validate_observations(
    text: str, valid_pages: Iterable[int], source_text: str,
    page_texts: Optional[Mapping[int, str]] = None,
    report_checks: Optional[Iterable[Mapping[str, object]]] = None,
    full_page_texts: Optional[Mapping[int, str]] = None,
) -> Tuple[List[Observation], List[str]]:
    """Quote observations must quote their pages. An observation with
    `evidence_kind: "absence"` instead names a pre.json R* row (`check_id`)
    that must exist in `report_checks` with status `absent`; it needs no
    quote or page, is flagged `needs_human_check`, and 'major' is lowered
    to 'minor'. `evidence_kind: "omission"` (--referee-mode; `full_page_texts` given) names the
    sections and pages searched; it is dropped when its search terms occur anywhere in the
    manuscript, and is otherwise flagged `needs_human_check` with 'major' lowered to 'minor'."""
    report_checks = list(report_checks) if report_checks is not None else None
    errors: List[str] = []
    try:
        payload = _json_object(text)
    except (ValueError, TypeError):
        return [], ["유효한 JSON 객체가 아님"]
    rows = payload.get("observations")
    if not isinstance(rows, list):
        return [], ["observations가 배열이 아님"]
    allowed = set(valid_pages)
    normalized_source = " ".join(source_text.split()).lower()
    normalized_pages = {
        page: " ".join(value.split()).lower()
        for page, value in (page_texts or {}).items()
    }
    valid: List[Observation] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            errors.append("%d번 관찰이 객체가 아님" % (index + 1))
            continue
        severity = row.get("severity")
        confidence = row.get("confidence")
        pages = row.get("pages")
        quote = str(row.get("evidence_quote", "")).strip()
        required = ("claim", "impact", "action")
        kind = row.get("evidence_kind", "quote")
        omission = None
        if full_page_texts is not None:
            screened = screen_unverifiable(row, full_page_texts)
            if screened:
                errors.append("%d번 %s" % (index + 1, screened))
                continue
        if kind == "omission":
            if full_page_texts is None:
                errors.append("%d번 근거 종류 오류" % (index + 1))
                continue
            if severity == "strength":
                errors.append("%d번 강점에는 부재 근거를 쓸 수 없음" % (index + 1))
                continue
            omission, failure = check_omission(row, allowed, full_page_texts)
            if failure:
                errors.append("%d번 %s" % (index + 1, failure))
                continue
        if absence_claim_conflicts(row.get("claim"), full_page_texts or page_texts):
            errors.append("%d번 %s" % (index + 1, ABSENCE_SOURCE_CONFLICT))
            continue
        section_conflicts = section_absence_conflicts(row.get("claim"), full_page_texts or page_texts)
        if section_conflicts:
            errors.append("%d번 %s: %s" % (
                index + 1, SECTION_PRESENCE_CONFLICT, ", ".join(section_conflicts)))
            continue
        absence_row = None
        if kind == "absence" and severity in SEVERITIES:
            absence_row, failure = check_absence(row.get("check_id"), report_checks)
            if failure == ABSENCE_UNKNOWN_CHECK:
                errors.append("%d번 점검표에 없는 부재 근거" % (index + 1))
                continue
            if failure:
                errors.append("%d번 부재 근거가 점검표와 모순" % (index + 1))
                continue
            if severity == "strength":
                errors.append("%d번 강점에는 부재 근거를 쓸 수 없음" % (index + 1))
                continue
        if kind not in EVIDENCE_KINDS:
            errors.append("%d번 근거 종류 오류" % (index + 1))
        elif severity not in SEVERITIES:
            errors.append("%d번 severity 오류" % (index + 1))
        elif confidence not in CONFIDENCES:
            errors.append("%d번 confidence 오류" % (index + 1))
        elif omission is not None:
            if any(not str(row.get(key, "")).strip() for key in required):
                errors.append("%d번 필수 필드 누락" % (index + 1))
            else:
                valid.append(Observation(
                    severity="minor" if severity == "major" else str(severity),
                    claim=str(row["claim"]).strip(), pages=omission["pages"],
                    evidence_quote=omission["evidence_quote"],
                    impact=str(row["impact"]).strip(),
                    action=str(row["action"]).strip(),
                    confidence=str(confidence), evidence_kind="omission",
                    check_id=omission["check_id"], needs_human_check=True,
                    searched_sections=omission["sections"]))
        elif absence_row is not None:
            if any(not str(row.get(key, "")).strip() for key in required):
                errors.append("%d번 필수 필드 누락" % (index + 1))
            else:
                valid.append(Observation(
                    severity="minor" if severity == "major" else str(severity),
                    claim=str(row["claim"]).strip(), pages=[],
                    evidence_quote=absence_text(absence_row),
                    impact=str(row["impact"]).strip(),
                    action=str(row["action"]).strip(),
                    confidence=str(confidence), evidence_kind="absence",
                    check_id=absence_row["id"], needs_human_check=True))
        elif not isinstance(pages, list) or not pages or not all(
            isinstance(page, int) and page in allowed for page in pages
        ):
            errors.append("%d번 페이지 오류" % (index + 1))
        elif not quote or " ".join(quote.split()).lower() not in normalized_source:
            errors.append("%d번 근거 인용문이 입력에 없음" % (index + 1))
        elif normalized_pages and not any(
            " ".join(quote.split()).lower() in normalized_pages.get(page, "")
            for page in pages
        ):
            errors.append("%d번 근거 인용문이 지정 페이지에 없음" % (index + 1))
        elif any(not str(row.get(key, "")).strip() for key in required):
            errors.append("%d번 필수 필드 누락" % (index + 1))
        else:
            valid.append(Observation(
                severity=str(severity),
                claim=str(row["claim"]).strip(),
                pages=list(pages),
                evidence_quote=quote,
                impact=str(row["impact"]).strip(),
                action=str(row["action"]).strip(),
                confidence=str(confidence),
            ))
    return valid, errors


def render_observations(rows: List[Observation]) -> str:
    if not rows:
        return "검증을 통과한 관찰이 없습니다."
    labels = {
        "strength": "강점", "major": "중대 문제",
        "minor": "경미한 문제", "verify": "확인 필요",
    }
    blocks = []
    for row in rows:
        pages = row.pages
        if row.evidence_kind in ABSENCE_KINDS:
            blocks.append(
                "### %s: %s\n\n- 근거: %s\n- 사람 확인 필요: 자동 점검 결과이며 "
                "저자 확인이 필요하다\n- 영향: %s\n- 조치: %s\n- 확신도: %s"
                % (labels[row.severity], row.claim, row.evidence_quote,
                   row.impact, row.action, row.confidence))
            continue
        citation = (
            "[p.%d]" % pages[0] if len(pages) == 1
            else "[pp.%d-%d]" % (min(pages), max(pages))
        )
        blocks.append(
            "### %s: %s\n\n- 근거: “%s” %s\n"
            "- 영향: %s\n- 조치: %s\n- 확신도: %s"
            % (
                labels[row.severity], row.claim, row.evidence_quote,
                citation, row.impact, row.action, row.confidence,
            )
        )
    return "\n\n".join(blocks)


def render_evidence_trace(reviews: Iterable[ReviewArtifact]) -> str:
    """Assemble a Markdown evidence-trace table straight from validated
    Observations - no LLM call, so it cannot invent an agent/page/quote
    that isn't already in a review's own validated observations."""
    labels = {
        "strength": "강점", "major": "중대 문제",
        "minor": "경미한 문제", "verify": "확인 필요",
    }
    rows = []
    for review in reviews:
        for row in review.observations:
            citation = (
                "원고 전체" if not row.pages
                else "p.%d" % row.pages[0] if len(row.pages) == 1
                else "pp.%d-%d" % (min(row.pages), max(row.pages))
            )
            quote = row.evidence_quote.replace("|", "\\|").replace("\n", " ")
            rows.append((
                row.observation_id, display_name(review.agent_id, review.title),
                labels.get(row.severity, row.severity),
                citation, quote, row.confidence,
            ))
    header = (
        "| ID | 에이전트 | 심각도 | 근거 위치 | 근거 인용 | 확신도 |\n"
        "|---|---|---|---|---|---|"
    )
    if not rows:
        return header + "\n| - | - | - | - | 검증된 관찰 없음 | - |"
    body = "\n".join(
        "| `%s` | %s | %s | %s | %s | %s |" % row for row in rows
    )
    return header + "\n" + body


def merge_observations(rows: Iterable[Observation]) -> List[Observation]:
    """Deterministically remove duplicate findings without rewriting evidence."""
    merged: List[Observation] = []
    seen = set()
    for row in rows:
        key = (
            row.severity,
            " ".join(row.claim.lower().split()),
            " ".join(row.evidence_quote.lower().split()),
            tuple(sorted(set(row.pages))),
        )
        if key not in seen:
            seen.add(key)
            row.pages = sorted(set(row.pages))
            merged.append(row)
    return merged
