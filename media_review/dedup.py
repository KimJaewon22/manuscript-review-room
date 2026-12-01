"""Deterministic within-reviewer duplicate merge (no LLM call).

One reviewer sometimes splits a single finding into several observations
(typically the theory and novelty lenses of reviewer A). Rows from the same
reviewer with compatible targets, causes and actions are merged. Page overlap
or a shared source quote anchors paraphrases. Rows from different reviewers are never compared, so
detect_disagreements and each reviewer's independence are unaffected.
"""
import re
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from .models import ABSENCE_KINDS, Observation

# Character-bigram Jaccard of the normalized claim. Bigrams, not words:
# Korean particles ("가설은"/"가설이") defeat whitespace tokens.
# 0.3 sits between the synthetic paraphrase pairs (0.35-0.81, the low end
# being a reordered rewording) and same-topic distinct pairs (<= 0.18),
# measured in tests/test_dedup.py. Pages must also overlap, which guards
# the low margin.
CLAIM_SIMILARITY_THRESHOLD = 0.3

_SEVERITY_RANK = {"major": 3, "minor": 2, "verify": 1, "strength": 0}
_CONFIDENCE_RANK = {"high": 2, "medium": 1, "low": 0}
_NON_WORD = re.compile(r"[\W_]+", re.UNICODE)

# Deliberately bounded aliases: matching a topic alone is not a cause.
_CAUSES = {
    "sample_scope": r"대학생|편의\s*표집|편의\s*표본|대표성|표본.*편중|일반화.*제한",
    "power": r"검정력|표본\s*(?:크기|크기가|수).*작|소표본",
    "reliability": r"신뢰도|cronbach|내적\s*일관|알파\s*계수",
    "validity": r"타당도|구성\s*타당|요인\s*구조",
    "definition": r"개념.*(?:정의|모호)|조작적\s*정의",
    "theory": r"이론.*(?:근거|연결|도출)|가설.*(?:근거|도출)|논리적\s*연결",
    "novelty": r"차별성|차별점|기존.*기여|기여.*기존",
    "causality": r"인과|횡단|단면\s*설문|역인과",
    "confounding": r"교란|통제\s*변수|누락\s*변수",
    "effect_size": r"효과\s*크기",
    "recent_literature": r"최신\s*(?:문헌|연구)|최근\s*(?:문헌|연구)",
}


def _causes(text):
    return {key for key, pattern in _CAUSES.items() if re.search(pattern, text.casefold())}


def _targets(text):
    # Explicit hypotheses and named variables must not be conflated.
    ids = set(re.findall(r"(?<![A-Za-z0-9])(?:H\d+[a-z]?|RQ\d+)(?![A-Za-z0-9])", text, re.I))
    variables = set(re.findall(r"([가-힣A-Za-z]+(?:\s+[가-힣A-Za-z]+)?)\s*(?:척도|변수)", text))
    variables = {re.sub(r"^(?:대한|해당|이|그|본|측정)\s+", "", x) for x in variables}
    return {x.casefold() for x in ids}, variables - {"통제", "누락", "교란", "측정"}


def merge_reason(first: Observation, second: Observation) -> str:
    """Conservative same issue/cause/action test; no semantic model calls."""
    if (first.severity == "strength") != (second.severity == "strength"):
        return ""
    if first.evidence_kind in ABSENCE_KINDS or second.evidence_kind in ABSENCE_KINDS:
        return ("same_absence_check" if first.evidence_kind == second.evidence_kind
                and first.check_id and first.check_id == second.check_id else "")
    if not first.pages or not second.pages:
        return ""
    left_targets, left_vars = _targets(first.claim)
    right_targets, right_vars = _targets(second.claim)
    if (left_targets and right_targets and left_targets != right_targets or
            left_vars and right_vars and left_vars != right_vars):
        return ""
    a, b = _causes(first.claim), _causes(second.claim)
    if a != b:
        return ""  # same variable, different explanation is a distinct finding
    defects = (r"낮|낮은|저조", r"역문항|역코딩|역채점", r"미보고|누락|없|보고되지|제시되지")
    defect_a = {i for i, pattern in enumerate(defects) if re.search(pattern, first.claim)}
    defect_b = {i for i, pattern in enumerate(defects) if re.search(pattern, second.claim)}
    if defect_a and defect_b and defect_a != defect_b:
        return ""
    action_a, action_b = _causes(first.action), _causes(second.action)
    if action_a and action_b and action_a != action_b:
        return ""
    # Opposite remedies cannot be represented by a single retained action.
    if ((bool(re.search(r"삭제|제거", first.action)) !=
         bool(re.search(r"삭제|제거", second.action))) and
            re.search(r"추가|보완|보고|유지", first.action + second.action)):
        return ""
    overlap = bool(set(first.pages) & set(second.pages))
    score = claim_similarity(first.claim, second.claim)
    if overlap and score >= CLAIM_SIMILARITY_THRESHOLD:
        return "overlapping_pages_same_cause_compatible_action"
    # Reworded Korean claims can share few character bigrams. Require an
    # identified cause, target/quote or partial claim overlap, and a remedy match.
    same_target = bool(left_targets & right_targets or left_vars & right_vars)
    same_quote = bool(len(_NON_WORD.sub("", first.evidence_quote)) >= 6 and
                      _NON_WORD.sub("", first.evidence_quote.casefold()) ==
                      _NON_WORD.sub("", second.evidence_quote.casefold()))
    compatible = (claim_similarity(first.action, second.action) >= .3 or
                  bool(action_a and action_a == action_b))
    if a and compatible and (same_target or same_quote or overlap and score >= .2) and (overlap or same_quote):
        return "same_target_cause_and_action"
    return ""


def _bigrams(text: str) -> set:
    flat = _NON_WORD.sub("", text.casefold())
    if len(flat) < 2:
        return {flat} if flat else set()
    return {flat[i:i + 2] for i in range(len(flat) - 1)}


def claim_similarity(left: str, right: str) -> float:
    a, b = _bigrams(left), _bigrams(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _similar(first: Observation, second: Observation) -> bool:
    return bool(merge_reason(first, second))


def similar(first: Observation, second: Observation) -> bool:
    """Same-finding test used by dedup_rows (chief re-review reuses it)."""
    return _similar(first, second)


def _rank(row: Observation) -> Tuple[int, int]:
    return _SEVERITY_RANK.get(row.severity, 0), _CONFIDENCE_RANK.get(row.confidence, 0)


def dedup_rows(
    rows: Sequence[Tuple[str, Observation, List[str]]],
    similarity: Optional[Callable[[Observation, Observation], bool]] = None,
) -> Tuple[List[Tuple[str, Observation, List[str]]], List[Dict[str, object]]]:
    """rows: [(lens, observation, refs)] of ONE reviewer, in output order.

    Returns (kept rows, merge records). The higher-severity row (earlier on
    ties) represents the group and keeps its own claim, quote, impact and
    action; pages and refs become the union. The quote stays the
    representative's own so it remains verifiable against its pages; the
    other quotes are kept in the merge record.
    """
    same_finding = similarity or _similar
    groups: List[List[int]] = []
    for index, (_, obs, _) in enumerate(rows):
        for group in groups:
            if all(same_finding(obs, rows[member][1]) for member in group):
                group.append(index)
                break
        else:
            groups.append([index])
    kept, records = [], []
    for group in groups:
        if len(group) == 1:
            kept.append(rows[group[0]])
            continue
        lead = max(group, key=lambda i: (_rank(rows[i][1]), -i))
        lens, obs, refs = rows[lead]
        before = {i: rows[i][1].observation_id for i in group}
        pages = sorted({p for i in group for p in rows[i][1].pages})
        merged_refs = list(dict.fromkeys(r for i in group for r in rows[i][2]))
        merged = Observation(
            severity=obs.severity, claim=obs.claim, pages=pages,
            evidence_quote=obs.evidence_quote, impact=obs.impact,
            action=obs.action, confidence=obs.confidence,
            evidence_kind=obs.evidence_kind, check_id=obs.check_id,
            needs_human_check=obs.needs_human_check,
            searched_sections=obs.searched_sections)
        kept.append((lens, merged, merged_refs))
        records.append({
            "representative_id": merged.observation_id,
            "lens": lens,
            "merged_ids": [before[i] for i in group if i != lead],
            "original_ids": [before[i] for i in group],
            "reason": ("custom_similarity" if similarity else
                       merge_reason(rows[group[0]][1], rows[group[1]][1])),
            "pages": pages,
            "evidence_quotes": list(dict.fromkeys(
                rows[i][1].evidence_quote for i in group)),
            "claims": [rows[i][1].claim for i in group],
            "lenses": [rows[i][0] for i in group],
        })
    return kept, records


def report_group_reason(left, right):
    """Narrow, presentation-only duplicate rules for verified report families."""
    if left[1].severity != right[1].severity or left[0].agent_id == right[0].agent_id:
        return ""
    a = (left[1].claim + " " + left[1].action).casefold()
    b = (right[1].claim + " " + right[1].action).casefold()
    positive_news = re.compile(r"positive.{0,20}news|\uAE0D\uC815.{0,12}\uB274\uC2A4", re.I)
    interaction = re.compile(r"interact|engag|\uC0C1\uD638\uC791\uC6A9|\uCC38\uC5EC", re.I)
    causal = re.compile(r"caus|caused|\uC778\uACFC|\uC720\uBC1C|\uC601\uD5A5", re.I)
    if all(pattern.search(text) for pattern in (positive_news, interaction, causal) for text in (a, b)):
        return "positive_news_interaction_causality"
    links = re.compile(r"links?|hyperlinks?|\uB9C1\uD06C", re.I)
    totals = re.compile(r"aggregate|total|overall|\uCD1D\uB7C9|\uC804\uCCB4|\uCD1D\uACC4", re.I)
    per_post = re.compile(r"per.?post|each.?post|\uAC8C\uC2DC\uBB3C\uBCC4|\uD3EC\uC2A4\uD2B8\uBCC4|\uAC8C\uC2DC\uBB3C\uB2F9", re.I)
    if links.search(a) and links.search(b) and (totals.search(a) and per_post.search(b) or totals.search(b) and per_post.search(a)):
        return "link_aggregate_vs_per_post"
    return ""


def group_report_rows(rows):
    """Group only the two known cross-lens paraphrase families in presentation."""
    kept = []
    merges = []
    consumed = set()
    for i, row in enumerate(rows):
        if i in consumed:
            continue
        partner = next((j for j in range(i + 1, len(rows))
                        if j not in consumed and report_group_reason(row, rows[j])), None)
        if partner is None:
            kept.append(row)
            continue
        other = rows[partner]
        consumed.add(partner)
        lead = row if row[1].confidence != "low" else other
        first, second = lead[1], other[1] if lead is row else row[1]
        merged = type(first)(severity=first.severity, claim=first.claim,
            pages=sorted(set(first.pages + second.pages)), evidence_quote=first.evidence_quote,
            impact=first.impact, action=first.action, confidence=first.confidence,
            evidence_kind=first.evidence_kind, check_id=first.check_id,
            needs_human_check=first.needs_human_check,
            searched_sections=first.searched_sections)
        kept.append((lead[0], merged))
        merges.append({"reason": report_group_reason(row, other),
                       "claims": [row[1].claim, other[1].claim],
                       "pages": sorted(set(row[1].pages + other[1].pages))})
    return kept, merges
