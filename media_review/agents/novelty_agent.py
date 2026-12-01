from typing import List

from ..literature import SearchHit
from ..llm import LocalOllama
from ..models import ReviewArtifact
from ..prompts import BASE_SYSTEM, NOVELTY_PROMPT
from ..rules import provenance_warnings


class NoveltyAgent:
    """Compares the submission only against retrieved local evidence."""

    agent_id = "novelty"
    title = "신규성·차별성 분석 에이전트"

    def __init__(self, llm: LocalOllama):
        self.llm = llm

    def review(
        self, dossier: str, literature_review: ReviewArtifact, hits: List[SearchHit]
    ) -> ReviewArtifact:
        if not hits:
            return ReviewArtifact(
                self.agent_id,
                self.title,
                "검색된 선행연구 근거가 없어 신규성을 판단할 수 없습니다.",
                literature_review.metadata,
            )
        content = self.llm.chat(
            BASE_SYSTEM,
            NOVELTY_PROMPT.format(
                dossier=dossier,
                literature_review=literature_review.content,
                results="\n\n".join(hit.as_context() for hit in hits),
            ),
        )
        warnings = provenance_warnings(
            content, (hit.document_id for hit in hits)
        )
        if warnings:
            content += "\n\n검증 제외: " + "; ".join(warnings)
        metadata = dict(literature_review.metadata)
        metadata["provenance_warnings"] = warnings
        return ReviewArtifact(
            self.agent_id, self.title, content, metadata
        )
