from typing import List, Optional, Sequence, Tuple

from ..literature import LiteratureStore, SearchHit
from ..llm import LocalOllama
from ..models import ReviewArtifact
from ..preprocess import extract_lit_queries
from ..prompts import BASE_SYSTEM, LITERATURE_REVIEW_PROMPT
from ..rules import diversify_hits, normalize_queries, provenance_warnings


class LiteratureSearchAgent:
    """Searches only the curated local library."""

    agent_id = "literature_search"
    title = "선행연구 검색 에이전트"

    def __init__(self, llm: LocalOllama, store: LiteratureStore, embedder=None):
        self.llm = llm
        self.store = store
        self.embedder = embedder

    def search(self, queries: Sequence[str]) -> List[SearchHit]:
        """Deterministic local retrieval (FTS5, plus embeddings when indexed)."""
        queries = list(queries)
        hits: List[SearchHit] = []
        if self.store.count() == 0 or not queries:
            return hits
        seen = set()
        use_hybrid = (
            self.embedder is not None
            and self.store.embedding_count(self.embedder.model) > 0
        )
        query_vectors: List[List[float]] = []
        corpus_rows = None
        if use_hybrid:
            # One batched embedding call and one corpus fetch serve every
            # query instead of repeating both per query - each was a full
            # network round trip to the local embedding model.
            query_vectors = self.embedder.embed(queries)
            corpus_rows = self.store.embedding_rows(self.embedder.model)
        for index, query in enumerate(queries):
            if use_hybrid:
                query_hits = self.store.hybrid_search(
                    query, self.embedder, limit=4,
                    query_vector=query_vectors[index], rows=corpus_rows,
                )
            else:
                query_hits = self.store.search(query, limit=4)
            for hit in query_hits:
                key = (hit.document_id, hit.chunk_id)
                if key not in seen:
                    seen.add(key)
                    hits.append(hit)
        return diversify_hits(hits, limit=20, per_document=3)

    def review(
        self, dossier: str, queries: Optional[Sequence[str]] = None,
        hits: Optional[List[SearchHit]] = None,
    ) -> Tuple[ReviewArtifact, List[SearchHit]]:
        if self.store.count() == 0:
            content = "로컬 선행연구 DB가 비어 있어 비교를 수행하지 못했습니다."
            return ReviewArtifact(
                self.agent_id, self.title, content,
                {"library_version": self.store.version(), "queries": []},
            ), []
        # v2: queries come from rules (keywords line, title, hypothesis
        # phrases; see preprocess.extract_lit_queries), not an LLM call.
        if queries is None:
            queries = extract_lit_queries(dossier)
        queries = normalize_queries("\n".join(queries))
        if hits is None:
            hits = self.search(queries)
        context = "\n\n".join(hit.as_context() for hit in hits) or "검색 결과 없음"
        content = self.llm.chat(
            BASE_SYSTEM,
            LITERATURE_REVIEW_PROMPT.format(
                version=self.store.version(),
                queries="; ".join(queries),
                results=context,
            ),
        )
        warnings = provenance_warnings(
            content, (hit.document_id for hit in hits)
        )
        if warnings:
            content += "\n\n검증 제외: " + "; ".join(warnings)
        return ReviewArtifact(
            self.agent_id, self.title, content,
            {
                "library_version": self.store.version(),
                "queries": queries,
                "provenance_warnings": warnings,
            },
        ), hits
