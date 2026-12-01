"""Deterministic signals used before and after LLM judgement."""

import re
from collections import defaultdict
from typing import Dict, Iterable, List, Sequence, Tuple

from .models import ABSENCE_KINDS, Chunk, Observation, ReviewArtifact


NUMBER_PATTERN = re.compile(
    r"(?P<label>[A-Za-z가-힣][A-Za-z가-힣0-9 _-]{0,30}?)\s*"
    r"(?P<op>[=:<>≤≥]|\b(?:은|는|이|가)\b)?\s*"
    r"(?P<value>-?(?:\d+\.\d+|\d+)(?:%|명)?)"
)
SCOPE_PATTERNS = {
    "period": re.compile(r"\b(?:19|20)\d{2}(?:\s*[-–~]\s*(?:19|20)?\d{2})?\b"),
    "sample": re.compile(r"(?:N|n)\s*=\s*\d+|표본\s*\d+\s*명", re.I),
    "platform": re.compile(r"(유튜브|YouTube|인스타그램|Instagram|페이스북|Facebook|"
                           r"트위터|Twitter|X\b|틱톡|TikTok|네이버|카카오)", re.I),
    "region": re.compile(r"(한국|대한민국|미국|중국|일본|유럽|서울|전국|지역)"),
}
CAUSAL_WORDS = re.compile(r"(영향을\s*미쳤|효과가\s*있|야기|초래|인과|cause|effect)", re.I)
OBSERVATIONAL_WORDS = re.compile(r"(설문|횡단|관찰|상관|회귀분석|패널)", re.I)


def paper_text(chunks: Sequence[Chunk]) -> str:
    return "\n".join(chunk.text for chunk in chunks)


EVIDENCE_INDEX_HEADING = "## 결정론적 페이지 근거 색인"


def page_evidence_index(
    chunks: Sequence[Chunk], snippet_chars: int = 140, max_total_chars: int = 4000
) -> str:
    pages: Dict[int, str] = {}
    for chunk in chunks:
        for page in chunk.pages:
            value = chunk.page_texts.get(page)
            if value is None and len(chunk.pages) == 1:
                value = chunk.text
            if value and page not in pages:
                pages[page] = " ".join(value.split())[:snippet_chars]
    lines = ["- [p.%d] %s" % (page, pages[page]) for page in sorted(pages)]
    # Long papers would otherwise resend one snippet per page on every LLM
    # call that receives the dossier; cap the total so it stays a compact
    # navigation aid rather than a second copy of the manuscript.
    used = 0
    capped: List[str] = []
    for line in lines:
        if used + len(line) + 1 > max_total_chars:
            capped.append("- …나머지 페이지는 분량 제한으로 생략됨(전문 리뷰의 원문 배치 참조)")
            break
        capped.append(line)
        used += len(line) + 1
    return "\n".join(capped)


def strip_evidence_index(dossier: str) -> str:
    """Drop the appended per-page evidence index from a dossier.

    Full-chunk specialist calls already receive the exact page text of the
    chunk under review, so resending every page's snippet from the index in
    the same prompt is pure duplication - it was the single largest source
    of repeated prompt tokens across a run (resent on every chunk call).
    Dossier-only calls (fast mode, or agents without direct chunk access)
    still get the untouched dossier since the index is their only page
    evidence.
    """
    marker = "\n\n" + EVIDENCE_INDEX_HEADING
    index = dossier.find(marker)
    return dossier if index == -1 else dossier[:index]


def provenance_ids(text: str) -> List[str]:
    patterns = (
        r"문헌ID\s*[:=]\s*([A-Za-z0-9_.:-]+)",
        r"\[([A-Za-z0-9_.:-]+)\s*,\s*p{1,2}\.",
    )
    found = []
    for pattern in patterns:
        found.extend(re.findall(pattern, text, re.I))
    return list(dict.fromkeys(found))


def provenance_warnings(text: str, allowed_ids: Iterable[str]) -> List[str]:
    allowed = set(allowed_ids)
    return [
        "검색 결과에 없는 문헌ID: %s" % value
        for value in provenance_ids(text)
        if value not in allowed
    ]


def deterministic_signals(chunks: Sequence[Chunk]) -> str:
    """Return compact, auditable hints. They are candidates, not conclusions."""
    text = paper_text(chunks)
    rows: List[str] = []
    for name, pattern in SCOPE_PATTERNS.items():
        values = list(dict.fromkeys(match.group(0) for match in pattern.finditer(text)))
        if values:
            rows.append("- %s: %s" % (name, ", ".join(values[:12])))
    if OBSERVATIONAL_WORDS.search(text) and CAUSAL_WORDS.search(text):
        rows.append("- verify: 관찰/설문 설계 표현과 인과 표현이 함께 발견됨")
    numeric = numeric_conflict_candidates(chunks)
    rows.extend("- numeric-verify: %s" % item for item in numeric[:12])
    return "\n".join(rows) or "- 결정론적으로 추출된 추가 신호 없음"


def numeric_conflict_candidates(chunks: Sequence[Chunk]) -> List[str]:
    """Find repeated nearby labels carrying different values; never call them errors."""
    values: Dict[str, List[Tuple[str, int]]] = defaultdict(list)
    for chunk in chunks:
        page = chunk.pages[0] if chunk.pages else 0
        for match in NUMBER_PATTERN.finditer(chunk.text):
            label = " ".join(match.group("label").lower().split())
            if len(label) < 2:
                continue
            values[label].append((match.group("value"), page))
    candidates = []
    for label, occurrences in values.items():
        distinct = list(dict.fromkeys(value for value, _ in occurrences))
        if 1 < len(distinct) <= 5 and len(occurrences) <= 12:
            pages = sorted(set(page for _, page in occurrences if page))
            candidates.append(
                "%s 값 %s (pages=%s)"
                % (label, ", ".join(distinct), ",".join(map(str, pages)))
            )
    return candidates


def normalize_queries(text: str, limit: int = 8) -> List[str]:
    queries: List[str] = []
    seen = set()
    for line in text.splitlines():
        value = re.sub(r"^\s*(?:[-•*]|\d+[.)])\s*", "", line).strip()
        value = value.strip("'\"` ")
        value = re.sub(r"\s+", " ", value)
        key = value.casefold()
        if len(value) >= 2 and key not in seen:
            seen.add(key)
            queries.append(value)
    return queries[:limit]


def diversify_hits(hits: Iterable[object], limit: int = 20, per_document: int = 3):
    selected, counts, seen = [], defaultdict(int), set()
    for hit in hits:
        key = (hit.document_id, hit.chunk_id)
        if key in seen or counts[hit.document_id] >= per_document:
            continue
        seen.add(key)
        counts[hit.document_id] += 1
        selected.append(hit)
        if len(selected) >= limit:
            break
    return selected


DECISION_RANK = ["소폭 수정", "대폭 수정", "재검토 권고"]


def deterministic_decision(
    reviews: Sequence[ReviewArtifact], unresolved_disagreements: int = 0,
    dismissed_ids: Iterable[str] = (),
) -> Tuple[List[str], str]:
    """Derive the verdict from validated observations alone.

    `dismissed_ids` holds observation ids a human explicitly rejected (see
    feedback.py). Those findings still appear in the evidence trace - the
    record of what the agents claimed is never rewritten - but they stop
    driving the verdict, so a reviewer's correction actually changes the
    next run's outcome instead of being re-argued every time.
    """
    dismissed = set(dismissed_ids)
    majors = []
    for review in reviews:
        for row in review.observations:
            if row.observation_id in dismissed:
                continue
            if row.severity == "major" and row.confidence in {"high", "medium"}:
                majors.append("%s: %s" % (review.title, row.claim))
    if not majors:
        decision = "소폭 수정"
    elif len(majors) <= 2:
        decision = "대폭 수정"
    else:
        decision = "재검토 권고"
    if (
        unresolved_disagreements > 0
        and DECISION_RANK.index(decision) < DECISION_RANK.index("대폭 수정")
    ):
        # Iron Rule (Devil's Advocate veto, from the "academic-research-skills"
        # reference design): a reviewer contradiction the DisagreementAgent
        # still couldn't adjudicate can never be silently smoothed over into
        # "minor revision only" just because raw major-count is low.
        decision = "대폭 수정"
        majors.append(
            "불일치 조정 미해결(%d건): 최소 대폭 수정으로 판정 강제 고정"
            % unresolved_disagreements
        )
    return majors, decision


def collect_verification_targets(
    reviews: Sequence[ReviewArtifact],
) -> List[Dict[str, object]]:
    """Gather observations a specialist could only mark '확인 필요'.

    A `verify` row is a specialist saying it lacked the text to decide - it
    never reaches deterministic_decision, so without a follow-up pass these
    findings are silently dropped no matter how serious they were. The same
    conditional-escalation shape as detect_disagreements: the pipeline pays
    for one extra targeted call only when such rows exist.
    """
    targets: List[Dict[str, object]] = []
    seen = set()
    for review in reviews:
        for row in review.observations:
            if row.severity != "verify" or row.evidence_kind in ABSENCE_KINDS:
                continue  # an absence is settled by the R* check, not a page
            if row.observation_id in seen:
                continue
            seen.add(row.observation_id)
            targets.append({
                "observation_id": row.observation_id,
                "agent": review.title,
                "claim": row.claim,
                "pages": sorted(set(row.pages)),
                "evidence_quote": row.evidence_quote,
                "action": row.action,
            })
    return targets


def render_verification_targets(targets: Sequence[Dict[str, object]]) -> str:
    if not targets:
        return "확인이 필요한 항목 없음"
    blocks = []
    for index, target in enumerate(targets, start=1):
        pages = target["pages"]
        citation = (
            "p.%d" % pages[0] if len(pages) == 1
            else "pp.%d-%d" % (min(pages), max(pages))
        )
        blocks.append(
            "### 확인 요청 #%d %s\n- 제기자: %s\n- 내용: %s\n- 인용: \"%s\"\n- 요청된 확인: %s"
            % (
                index, citation, target["agent"], target["claim"],
                target["evidence_quote"], target["action"],
            )
        )
    return "\n\n".join(blocks)


def detect_disagreements(
    reviews: Sequence[ReviewArtifact],
) -> List[Dict[str, object]]:
    """Flag page-overlapping observations from different agents that
    disagree in valence (one calls it a strength, another a problem).

    Mirrors LatteReview's conditional second round: escalate to an extra,
    targeted LLM call only where independent reviewers actually conflict,
    instead of always re-checking the whole paper again.
    """
    positive = {"strength"}
    negative = {"major", "minor"}
    # Lens artifacts of one v2 reviewer call share `metadata["reviewer"]`:
    # they are one reviewer's view, so only different calls can disagree.
    entries = [
        (review.metadata.get("reviewer") or review.agent_id, review.title, row,
         review.metadata.get("model"))
        for review in reviews
        for row in review.observations
    ]
    clusters: List[Dict[str, object]] = []
    seen_pairs = set()
    for index, (agent_a, title_a, row_a, model_a) in enumerate(entries):
        pages_a = set(row_a.pages)
        for agent_b, title_b, row_b, model_b in entries[index + 1:]:
            if agent_a == agent_b:
                continue
            overlap = pages_a & set(row_b.pages)
            if not overlap:
                continue
            valence_a = (
                "positive" if row_a.severity in positive
                else "negative" if row_a.severity in negative else None
            )
            valence_b = (
                "positive" if row_b.severity in positive
                else "negative" if row_b.severity in negative else None
            )
            if not valence_a or not valence_b or valence_a == valence_b:
                continue
            pair_key = (id(row_a), id(row_b))
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            cluster = {
                "pages": sorted(overlap),
                "agents": [title_a, title_b],
                "items": [
                    {
                        "agent": title_a, "severity": row_a.severity,
                        "claim": row_a.claim, "evidence_quote": row_a.evidence_quote,
                    },
                    {
                        "agent": title_b, "severity": row_b.severity,
                        "claim": row_b.claim, "evidence_quote": row_b.evidence_quote,
                    },
                ],
            }
            if model_a and model_b and model_a != model_b:
                # Cross-model run: opposite verdicts from different models.
                cluster["cross_model"] = CROSS_CONFLICT
                cluster["models"] = [model_a, model_b]
            clusters.append(cluster)
    return clusters


CROSS_AGREE = "모델 간 합의"
CROSS_CONFLICT = "모델 간 불일치"
_AGREE_SIMILARITY = 0.3


def _bigrams(text: str) -> set:
    compact = "".join(text.casefold().split())
    return {compact[i:i + 2] for i in range(len(compact) - 1)}


def _similar(a: str, b: str) -> bool:
    left, right = _bigrams(a), _bigrams(b)
    union = left | right
    return bool(union) and len(left & right) / len(union) >= _AGREE_SIMILARITY


def detect_cross_agreements(
    reviews: Sequence[ReviewArtifact],
) -> List[Dict[str, object]]:
    """Same-valence findings from two different models on overlapping pages
    that address the same point (same lens or similar claim text). The
    counterpart of `detect_disagreements`' '모델 간 불일치' tag; empty when no
    review carries a model (non-cross runs)."""
    valence = {"strength": "positive", "major": "negative", "minor": "negative"}
    entries = [
        (review.metadata.get("reviewer") or review.agent_id, review.title,
         review.metadata.get("model"), review.metadata.get("lens"), row)
        for review in reviews if review.metadata.get("model")
        for row in review.observations
    ]
    agreements: List[Dict[str, object]] = []
    for index, (agent_a, title_a, model_a, lens_a, row_a) in enumerate(entries):
        for agent_b, title_b, model_b, lens_b, row_b in entries[index + 1:]:
            if model_a == model_b or agent_a == agent_b:
                continue
            overlap = set(row_a.pages) & set(row_b.pages)
            tone = valence.get(row_a.severity)
            if not overlap or not tone or tone != valence.get(row_b.severity):
                continue
            if not (lens_a == lens_b or _similar(row_a.claim, row_b.claim)):
                continue
            agreements.append({
                "label": CROSS_AGREE, "pages": sorted(overlap),
                "models": [model_a, model_b], "agents": [title_a, title_b],
                "items": [
                    {"agent": title_a, "model": model_a, "severity": row_a.severity,
                     "claim": row_a.claim, "evidence_quote": row_a.evidence_quote},
                    {"agent": title_b, "model": model_b, "severity": row_b.severity,
                     "claim": row_b.claim, "evidence_quote": row_b.evidence_quote},
                ],
            })
    return agreements


def render_disagreements(clusters: Sequence[Dict[str, object]]) -> str:
    if not clusters:
        return "발견된 리뷰어 불일치 없음"
    blocks = []
    for index, cluster in enumerate(clusters, start=1):
        pages = cluster["pages"]
        citation = (
            "p.%d" % pages[0] if len(pages) == 1
            else "pp.%d-%d" % (min(pages), max(pages))
        )
        lines = ["### 불일치 #%d %s" % (index, citation)]
        for item in cluster["items"]:
            lines.append(
                "- %s (%s): %s — \"%s\""
                % (item["agent"], item["severity"], item["claim"], item["evidence_quote"])
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def unresolved_disagreement_count(resolution_content: str) -> int:
    """Count adjudications the DisagreementAgent left as '판단 보류'.

    The exact phrase is fixed by DISAGREEMENT_PROMPT's controlled output
    format, so counting its occurrences stays a deterministic signal rather
    than free-text guessing.
    """
    return len(re.findall(r"판단\s*보류", resolution_content))


def enforce_decision_section(content: str, decision: str) -> str:
    """Ensure prose generation cannot override the evidence-derived decision."""
    pattern = re.compile(
        r"(^#\s*판정[^\n]*\n)(.*?)(?=^#\s|\Z)", re.M | re.S
    )
    replacement = r"\1%s\n\n" % decision
    if pattern.search(content):
        return pattern.sub(replacement, content, count=1)
    return content.rstrip() + "\n\n# 판정\n" + decision + "\n"


def observation_support_status(row: Observation, page_texts: Dict[int, str]) -> str:
    if row.evidence_kind in ABSENCE_KINDS:
        return "supported"  # checked against pre.json when it was validated
    quote = " ".join(row.evidence_quote.casefold().split())
    if not row.pages or any(page not in page_texts for page in row.pages):
        return "page_mismatch"
    if not any(
        quote in " ".join(page_texts[page].casefold().split())
        for page in row.pages
    ):
        return "quote_missing"
    return "supported"
