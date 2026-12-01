import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional

from ..claims import EvidenceCard, validate_claims
from ..llm import LocalOllama
from ..models import Chunk
from ..prompts import BASE_SYSTEM, CLAIM_EXTRACT_PROMPT


class ClaimAgent:
    """Extracts Evidence Cards: claims tied to a literal source quote."""

    agent_id = "claim"
    title = "주장·근거 추출 에이전트"

    def __init__(self, llm: LocalOllama, chunk_workers: int = 1):
        self.llm = llm
        self.chunk_workers = max(1, chunk_workers)

    def _prompt(self, chunk: Chunk) -> str:
        return CLAIM_EXTRACT_PROMPT.format(
            citation=chunk.citation, chunk_id=chunk.chunk_id,
            section=chunk.section or "unknown", text=chunk.text,
        )

    def _cards_for_chunk(self, chunk: Chunk) -> List[EvidenceCard]:
        raw = self.llm.chat(
            BASE_SYSTEM, self._prompt(chunk), max_tokens=700, json_mode=True,
        )
        cards, errors = validate_claims(raw, chunk, id_prefix=chunk.chunk_id + "-")
        if errors and "{" in raw:
            repair = (
                self._prompt(chunk)
                + "\n\n이전 출력은 다음 검증에 실패했다: " + "; ".join(errors)
                + "\n입력에 실제 존재하는 인용문과 유효한 page 정수로 JSON 전체를 다시 출력하라."
            )
            raw = self.llm.chat(BASE_SYSTEM, repair, max_tokens=700, json_mode=True)
            cards, _ = validate_claims(raw, chunk, id_prefix=chunk.chunk_id + "-")
        return cards

    def extract(
        self, chunks: List[Chunk], cache_path: Optional[Path] = None
    ) -> List[EvidenceCard]:
        if cache_path and cache_path.exists():
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
            return [EvidenceCard(**row) for row in payload]
        worker_count = max(1, min(self.chunk_workers, len(chunks) or 1))
        if worker_count == 1:
            results = [self._cards_for_chunk(chunk) for chunk in chunks]
        else:
            # Each chunk's card extraction is independent; executor.map
            # preserves input order regardless of completion order, so this
            # cannot reorder or duplicate cards across chunks.
            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                results = list(executor.map(self._cards_for_chunk, chunks))
        cards = [card for rows in results for card in rows]
        if cache_path:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps(
                    [card.as_dict() for card in cards], ensure_ascii=False, indent=2
                ),
                encoding="utf-8",
            )
        return cards
