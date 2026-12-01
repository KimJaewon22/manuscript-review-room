from typing import List

from ..llm import LocalOllama
from ..models import Chunk, ReviewArtifact
from ..prompts import AUDIT_PROMPT, BASE_SYSTEM
from ..rules import observation_support_status


class AuditAgent:
    """Challenges specialist reviews before they reach the editor."""

    agent_id = "adversarial_audit"
    title = "반대심문 감사자"

    def __init__(self, llm: LocalOllama):
        self.llm = llm

    @staticmethod
    def join_reviews(reviews: List[ReviewArtifact]) -> str:
        return "\n\n".join(
            "## %s\n%s" % (review.title, review.content) for review in reviews
        )

    def review(
        self, dossier: str, reviews: List[ReviewArtifact],
        chunks: List[Chunk] = None,
    ) -> ReviewArtifact:
        review_text = self.join_reviews(reviews)
        cited = self._cited_pages(review_text)
        selected = [
            chunk for chunk in (chunks or [])
            if cited.intersection(chunk.pages)
        ]
        source_chunks = "\n\n".join(
            "%s\n%s" % (chunk.citation, chunk.text) for chunk in selected
        ) or "원문 청크가 제공되지 않음"
        page_texts = {}
        for chunk in chunks or []:
            for page in chunk.pages:
                value = chunk.page_texts.get(page)
                if value is None and len(chunk.pages) == 1:
                    value = chunk.text
                if value:
                    page_texts[page] = value
        ledger = []
        for review in reviews:
            for index, row in enumerate(review.observations, start=1):
                ledger.append(
                    "%s #%d: %s"
                    % (
                        review.agent_id,
                        index,
                        observation_support_status(row, page_texts),
                    )
                )
        content = self.llm.chat(
            BASE_SYSTEM,
            AUDIT_PROMPT.format(
                dossier=dossier, reviews=review_text,
                source_chunks=source_chunks,
                support_ledger="\n".join(ledger) or "구조화 관찰 없음",
            ),
            max_tokens=700,
        )
        return ReviewArtifact(self.agent_id, self.title, content)

    @staticmethod
    def _cited_pages(text: str):
        import re
        pages = set()
        for match in re.finditer(r"\[(?:pp?|쪽)\.?\s*(\d+)(?:\s*[-–]\s*(\d+))?\]", text):
            start, end = int(match.group(1)), int(match.group(2) or match.group(1))
            if start <= end and end - start <= 500:
                pages.update(range(start, end + 1))
        return pages
