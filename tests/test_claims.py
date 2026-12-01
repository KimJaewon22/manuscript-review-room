import json

from media_review.agents.claim_agent import ClaimAgent
from media_review.claims import (
    EvidenceCard, evidence_card_digest, render_evidence_cards, validate_claims,
)
from media_review.models import Chunk


def _chunk():
    return Chunk(
        "C001", [3], "이용과 만족 이론을 적용해 표본 300명을 분석했다.",
        {3: "이용과 만족 이론을 적용해 표본 300명을 분석했다."},
        section="theory",
    )


def test_validate_claims_accepts_quote_that_exists_in_source():
    chunk = _chunk()
    raw = json.dumps({
        "claims": [{
            "claim_text": "이용과 만족 이론을 사용함",
            "evidence_text": "이용과 만족 이론을 적용해",
            "page": 3, "confidence": "high", "evidence_type": "theory",
        }]
    }, ensure_ascii=False)

    cards, errors = validate_claims(raw, chunk, id_prefix="C001-")

    assert not errors
    assert len(cards) == 1
    card = cards[0]
    assert card.claim_id == "C001-01"
    assert card.section == "theory"
    assert card.chunk_id == "C001"
    assert card.page == 3


def test_validate_claims_rejects_quote_not_in_source():
    chunk = _chunk()
    raw = json.dumps({
        "claims": [{
            "claim_text": "존재하지 않는 주장",
            "evidence_text": "원문에 없는 문장입니다",
            "page": 3, "confidence": "high", "evidence_type": "result",
        }]
    }, ensure_ascii=False)

    cards, errors = validate_claims(raw, chunk)

    assert not cards
    assert "근거 인용문이 해당 page 원문에 없음" in errors[0]


def test_validate_claims_rejects_quote_from_a_different_page_in_same_chunk():
    # A multi-page chunk where the quote is real but only appears on page 4,
    # while the model claims page 3 - must be rejected, not accepted via the
    # whole-chunk fallback, or the card would carry a wrong page number.
    chunk = Chunk(
        "C001", [3, 4], "이용과 만족 이론을 적용해 표본 300명을 분석했다.",
        {3: "이용과 만족 이론을 적용했다.", 4: "표본 300명을 분석했다."},
        section="theory",
    )
    raw = json.dumps({
        "claims": [{
            "claim_text": "표본 규모",
            "evidence_text": "표본 300명을 분석했다",
            "page": 3, "confidence": "high", "evidence_type": "method",
        }]
    }, ensure_ascii=False)

    cards, errors = validate_claims(raw, chunk)

    assert not cards
    assert "해당 page 원문에 없음" in errors[0]


def test_validate_claims_rejects_bad_page_and_type():
    chunk = _chunk()
    raw = json.dumps({
        "claims": [{
            "claim_text": "주장",
            "evidence_text": "표본 300명을 분석했다",
            "page": 99, "confidence": "high", "evidence_type": "theory",
        }]
    }, ensure_ascii=False)
    cards, errors = validate_claims(raw, chunk)
    assert not cards and "page 오류" in errors[0]

    raw_bad_type = json.dumps({
        "claims": [{
            "claim_text": "주장",
            "evidence_text": "표본 300명을 분석했다",
            "page": 3, "confidence": "high", "evidence_type": "unknown",
        }]
    }, ensure_ascii=False)
    cards, errors = validate_claims(raw_bad_type, chunk)
    assert not cards and "evidence_type 오류" in errors[0]


def test_validate_claims_rejects_non_json():
    chunk = _chunk()
    cards, errors = validate_claims("이것은 JSON이 아닙니다", chunk)
    assert not cards
    assert errors == ["유효한 JSON 객체가 아님"]


def test_render_and_digest_helpers():
    card = EvidenceCard(
        "C001-01", "핵심 주장", "근거 문장", 3, "theory", "C001", "high", "theory",
    )
    assert "C001-01" in render_evidence_cards([card])
    assert render_evidence_cards([]) == "추출된 근거 카드가 없습니다."
    digest = evidence_card_digest([card])
    assert "C001-01" in digest and "근거 문장" in digest
    assert evidence_card_digest([]) == "추출된 근거 카드가 없습니다."
    # A tiny max_chars forces truncation to the "more cards elsewhere" note.
    truncated = evidence_card_digest([card, card], max_chars=10)
    assert truncated.endswith("evidence_cards.json 참조")


def test_claim_agent_repairs_invalid_output_then_extracts_and_caches(tmp_path):
    chunk = _chunk()
    invalid = "이것은 JSON이 아닙니다 {broken"
    valid = json.dumps({
        "claims": [{
            "claim_text": "이용과 만족 이론을 사용함",
            "evidence_text": "이용과 만족 이론을 적용해",
            "page": 3, "confidence": "high", "evidence_type": "theory",
        }]
    }, ensure_ascii=False)

    class RepairingLlm:
        def __init__(self):
            self.calls = 0

        def chat(self, *_args, **_kwargs):
            self.calls += 1
            return invalid if self.calls == 1 else valid

    llm = RepairingLlm()
    cache_path = tmp_path / "evidence_cards.json"
    cards = ClaimAgent(llm).extract([chunk], cache_path)

    assert llm.calls == 2
    assert len(cards) == 1 and cards[0].evidence_type == "theory"
    assert cache_path.exists()

    class NeverCalledLlm:
        def chat(self, *_args, **_kwargs):
            raise AssertionError("cached extraction must not call the LLM again")

    cached_cards = ClaimAgent(NeverCalledLlm()).extract([chunk], cache_path)
    assert len(cached_cards) == 1
    assert cached_cards[0].claim_id == cards[0].claim_id
