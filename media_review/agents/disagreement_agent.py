from typing import Dict, List, Sequence

from ..llm import LocalOllama
from ..models import Chunk, ReviewArtifact
from ..prompts import BASE_SYSTEM, DISAGREEMENT_PROMPT
from ..rules import render_disagreements


class DisagreementAgent:
    """Runs a targeted second-round LLM call only over reviewer disagreements.

    Mirrors LatteReview's conditional escalation: the pipeline invokes this
    only when rules.detect_disagreements() actually finds a page-overlapping
    conflict between two agents, and it only sees the disputed clusters plus
    their cited pages - never a full re-review of the whole paper.
    """

    agent_id = "disagreement_resolution"
    title = "불일치 조정자"

    def __init__(self, llm: LocalOllama):
        self.llm = llm

    def resolve(
        self, dossier: str, clusters: List[Dict[str, object]],
        chunks: Sequence[Chunk],
    ) -> ReviewArtifact:
        cited = {page for cluster in clusters for page in cluster["pages"]}
        selected = [chunk for chunk in chunks if cited.intersection(chunk.pages)]
        source_chunks = "\n\n".join(
            "%s\n%s" % (chunk.citation, chunk.text) for chunk in selected
        ) or "원문 청크가 제공되지 않음"
        content = self.llm.chat(
            BASE_SYSTEM,
            DISAGREEMENT_PROMPT.format(
                dossier=dossier,
                disagreements=render_disagreements(clusters),
                source_chunks=source_chunks,
            ),
            max_tokens=600,
        )
        return ReviewArtifact(self.agent_id, self.title, content)
