from abc import ABC
from concurrent.futures import ThreadPoolExecutor
from typing import List

from ..llm import LocalOllama
from ..models import Chunk, ReviewArtifact
from ..prompts import (
    CONSOLIDATE_PROMPT,
    BASE_SYSTEM, SPECIALIST_BATCH_PROMPT, SPECIALIST_DOSSIER_PROMPT,
    SPECIALIST_PROMPT,
)
from ..observations import (
    classify_validation_error, merge_observations, render_observations,
    validate_observations,
)
from ..rules import deterministic_signals, strip_evidence_index


class SpecialistAgent(ABC):
    """Common workflow for an expert that checks every source chunk."""

    agent_id = ""
    title = ""
    focus = ""

    def __init__(
        self, llm: LocalOllama,
        chunk_workers: int = 1, chunk_batch_size: int = 1,
    ):
        self.llm = llm
        # Both default to the original fully-sequential, one-chunk-per-call
        # behavior; a caller (ReviewPipeline) opts into concurrency/batching
        # via ReviewConfig once the local Ollama server can handle it.
        self.chunk_workers = max(1, chunk_workers)
        self.chunk_batch_size = max(1, chunk_batch_size)
        # Appended to from worker threads in the batched path; list.append is
        # atomic under the GIL, and nothing reads this until every batch has
        # been joined, so no extra locking is needed.
        self.validation_failures: List[dict] = []

    def review(
        self, dossier: str, chunks: List[Chunk], mode: str = "fast"
    ) -> ReviewArtifact:
        use_full_chunks = (
            mode == "precise"
            or (
                mode == "balanced"
                and self.agent_id in {"argument", "methods", "evidence"}
            )
        )
        if not use_full_chunks:
            page_texts = self._page_texts(chunks)
            valid_pages = self._pages_from_text(dossier) or set(page_texts)
            source_text = dossier
            rows, content = self._structured_call(
                BASE_SYSTEM,
                SPECIALIST_DOSSIER_PROMPT.format(
                    title=self.title, focus=self.focus,
                    dossier=dossier,
                    rule_signals=deterministic_signals(chunks),
                ),
                source_text,
                valid_pages,
                None,
            )
            return ReviewArtifact(
                self.agent_id, self.title, content, observations=rows,
                metadata={"validation_failures": list(self.validation_failures)},
            )
        # Full-chunk calls already receive the exact page text of every
        # chunk under review, so the dossier's appended per-page evidence
        # index would be pure duplication resent on every single call - it
        # was the largest source of repeated prompt tokens across a run.
        stripped_dossier = strip_evidence_index(dossier)
        batches = [
            chunks[start:start + self.chunk_batch_size]
            for start in range(0, len(chunks), self.chunk_batch_size)
        ]
        worker_count = max(1, min(self.chunk_workers, len(batches) or 1))
        if worker_count == 1:
            batch_results = [
                self._review_batch(stripped_dossier, batch) for batch in batches
            ]
        else:
            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                # executor.map preserves input order regardless of which
                # batch finishes first, so output ordering is unaffected by
                # concurrency.
                batch_results = list(
                    executor.map(
                        lambda batch: self._review_batch(stripped_dossier, batch),
                        batches,
                    )
                )
        observations = []
        for rows in batch_results:
            observations.extend(rows)
        observations = merge_observations(observations)
        content = render_observations(observations)
        if mode == "precise":
            content = self.llm.chat(
                BASE_SYSTEM,
                CONSOLIDATE_PROMPT.format(
                    title=self.title,
                    dossier=stripped_dossier,
                    notes=content,
                ),
                max_tokens=900,
            )
        return ReviewArtifact(
            self.agent_id, self.title, content, observations=observations,
            metadata={"validation_failures": list(self.validation_failures)},
        )

    def _review_batch(self, dossier: str, batch: List[Chunk]):
        if len(batch) == 1:
            chunk = batch[0]
            rows, _ = self._structured_call(
                BASE_SYSTEM,
                SPECIALIST_PROMPT.format(
                    title=self.title, focus=self.focus, dossier=dossier,
                    citation=chunk.citation, text=chunk.text,
                    rule_signals=deterministic_signals([chunk]),
                ),
                chunk.text, chunk.pages, chunk.page_texts,
            )
            return rows
        pages = sorted({page for chunk in batch for page in chunk.pages})
        page_texts = {}
        for chunk in batch:
            page_texts.update(chunk.page_texts)
        blocks = "\n\n".join(
            "<원문 배치 %s>\n%s\n</원문 배치 %s>"
            % (chunk.citation, chunk.text, chunk.citation)
            for chunk in batch
        )
        source_text = "\n\n".join(chunk.text for chunk in batch)
        rows, _ = self._structured_call(
            BASE_SYSTEM,
            SPECIALIST_BATCH_PROMPT.format(
                title=self.title, focus=self.focus, dossier=dossier,
                blocks=blocks, chunk_count=len(batch),
                rule_signals=deterministic_signals(batch),
            ),
            source_text, pages, page_texts,
        )
        return rows

    @staticmethod
    def _pages_from_text(text: str):
        import re
        pages = set()
        for match in re.finditer(r"\[(?:pp?|쪽)\.?\s*(\d+)(?:\s*[-–]\s*(\d+))?\]", text):
            start, end = int(match.group(1)), int(match.group(2) or match.group(1))
            pages.update(range(start, end + 1))
        return pages

    @staticmethod
    def _page_texts(chunks: List[Chunk]):
        pages = {}
        for chunk in chunks:
            for page in chunk.pages:
                value = chunk.page_texts.get(page)
                if value is None and len(chunk.pages) == 1:
                    value = chunk.text
                if value:
                    pages[page] = value
        return pages

    def _record_failures(self, errors, attempt: str, recovered: bool) -> None:
        """Keep a categorised record of every rejected observation.

        Previously a rejection only ever surfaced as a '검증 제외 항목: N개'
        line in the rendered markdown, so a small model silently losing
        findings to the same fault on every chunk was invisible after the
        run. The pipeline persists these to validation_report.json.
        """
        self.validation_failures.extend(
            {
                "agent_id": self.agent_id,
                "attempt": attempt,
                "category": classify_validation_error(message),
                "message": message,
                "recovered": recovered,
            }
            for message in errors
        )

    def _structured_call(
        self, system, prompt, source_text, valid_pages, page_texts=None
    ):
        if not valid_pages:
            self._record_failures(
                ["검증 가능한 페이지 근거 없음"], "precheck", False
            )
            return [], "검증 가능한 페이지 근거가 없어 전문 판단을 유보합니다."
        raw = self.llm.chat(system, prompt, max_tokens=900, json_mode=True)
        rows, errors = validate_observations(
            raw, valid_pages, source_text, page_texts
        )
        if errors and "{" in raw:
            repair = (
                prompt + "\n\n이전 출력은 다음 검증에 실패했다: "
                + "; ".join(errors)
                + "\n입력에 실제 존재하는 인용문과 유효한 페이지로 JSON 전체를 다시 출력하라."
            )
            raw = self.llm.chat(system, repair, max_tokens=900, json_mode=True)
            repaired_rows, repaired_errors = validate_observations(
                raw, valid_pages, source_text, page_texts
            )
            # A repair attempt "recovered" only if it actually cleared every
            # complaint; a retry that still fails is the interesting signal.
            self._record_failures(errors, "first", not repaired_errors)
            rows, errors = repaired_rows, repaired_errors
            self._record_failures(errors, "repair", False)
        else:
            self._record_failures(errors, "first", False)
        content = render_observations(rows)
        if errors:
            content += "\n\n검증 제외 항목: %d개" % len(errors)
        return rows, content
