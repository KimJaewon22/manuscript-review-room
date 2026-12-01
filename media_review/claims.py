"""Evidence Card data model and deterministic validation.

Mirrors the hallucination guard in observations.py: an LLM-proposed claim
is only kept if its evidence_text literally appears in the chunk's own
source text on a page the chunk actually covers.
"""

import json
import re
from dataclasses import dataclass
from typing import Dict, List, Tuple

from .models import Chunk


EVIDENCE_TYPES = {"theory", "method", "result", "limitation", "implication"}
CONFIDENCES = {"high", "medium", "low"}


@dataclass
class EvidenceCard:
    claim_id: str
    claim_text: str
    evidence_text: str
    page: int
    section: str
    chunk_id: str
    confidence: str
    evidence_type: str

    def as_dict(self) -> Dict[str, object]:
        return {
            "claim_id": self.claim_id,
            "claim_text": self.claim_text,
            "evidence_text": self.evidence_text,
            "page": self.page,
            "section": self.section,
            "chunk_id": self.chunk_id,
            "confidence": self.confidence,
            "evidence_type": self.evidence_type,
        }


def _json_object(text: str) -> Dict[str, object]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    return json.loads(text)


def validate_claims(
    text: str, chunk: Chunk, id_prefix: str = "",
) -> Tuple[List[EvidenceCard], List[str]]:
    errors: List[str] = []
    try:
        payload = _json_object(text)
    except (ValueError, TypeError):
        return [], ["유효한 JSON 객체가 아님"]
    rows = payload.get("claims")
    if not isinstance(rows, list):
        return [], ["claims가 배열이 아님"]
    allowed_pages = set(chunk.pages)
    normalized_pages = {
        page: " ".join(value.split()).lower()
        for page, value in chunk.page_texts.items()
    }
    fallback_text = " ".join(chunk.text.split()).lower()
    valid: List[EvidenceCard] = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            errors.append("%d번 카드가 객체가 아님" % (index + 1))
            continue
        evidence_type = row.get("evidence_type")
        confidence = row.get("confidence")
        page = row.get("page")
        claim_text = str(row.get("claim_text", "")).strip()
        evidence_text = str(row.get("evidence_text", "")).strip()
        normalized_quote = " ".join(evidence_text.split()).lower()
        if evidence_type not in EVIDENCE_TYPES:
            errors.append("%d번 evidence_type 오류" % (index + 1))
        elif confidence not in CONFIDENCES:
            errors.append("%d번 confidence 오류" % (index + 1))
        elif not isinstance(page, int) or page not in allowed_pages:
            errors.append("%d번 page 오류" % (index + 1))
        elif not evidence_text or not (
            normalized_quote in normalized_pages[page] if page in normalized_pages
            else normalized_quote in fallback_text
        ):
            # When chunk.page_texts is available, the quote must be on the
            # claimed page specifically - matching it anywhere else in a
            # multi-page chunk would let a card carry a wrong page number.
            errors.append("%d번 근거 인용문이 해당 page 원문에 없음" % (index + 1))
        elif not claim_text:
            errors.append("%d번 claim_text 누락" % (index + 1))
        else:
            valid.append(EvidenceCard(
                claim_id="%s%02d" % (id_prefix, len(valid) + 1),
                claim_text=claim_text,
                evidence_text=evidence_text,
                page=page,
                section=chunk.section,
                chunk_id=chunk.chunk_id,
                confidence=str(confidence),
                evidence_type=str(evidence_type),
            ))
    return valid, errors


def render_evidence_cards(cards: List[EvidenceCard]) -> str:
    if not cards:
        return "추출된 근거 카드가 없습니다."
    labels = {
        "theory": "이론", "method": "방법", "result": "결과",
        "limitation": "한계", "implication": "함의",
    }
    blocks = []
    for card in cards:
        blocks.append(
            "### %s [%s] (%s, %s, p.%d)\n\n- 주장: %s\n- 근거: “%s”"
            % (
                card.claim_id, labels.get(card.evidence_type, card.evidence_type),
                card.section or "unknown", card.chunk_id, card.page,
                card.claim_text, card.evidence_text,
            )
        )
    return "\n\n".join(blocks)


def evidence_card_digest(cards: List[EvidenceCard], max_chars: int = 4000) -> str:
    """Compact one-line-per-card summary for LLM context, capped in length.

    Long papers can produce far more cards than fit a prompt budget; capping
    keeps this a navigation aid (the full set is in evidence_cards.json)
    rather than a second copy of every claim.
    """
    if not cards:
        return "추출된 근거 카드가 없습니다."
    lines = [
        "- %s [%s] p.%d: %s — “%s”"
        % (card.claim_id, card.evidence_type, card.page, card.claim_text, card.evidence_text)
        for card in cards
    ]
    used = 0
    capped: List[str] = []
    for line in lines:
        if used + len(line) + 1 > max_chars:
            capped.append("- …자세한 카드는 evidence_cards.json 참조")
            break
        capped.append(line)
        used += len(line) + 1
    return "\n".join(capped)
