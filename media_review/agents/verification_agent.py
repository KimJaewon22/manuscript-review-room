import json
from typing import Dict, List, Sequence

from ..budget import CallBudgetExceeded
from ..dedup import CLAIM_SIMILARITY_THRESHOLD, claim_similarity, dedup_rows, similar
from ..llm import LocalOllama
from ..models import Chunk, ReviewArtifact
from ..observations import (
    classify_validation_error, has_chinese_language, render_observations,
    validate_observations,
)
from ..prompts import BASE_SYSTEM, VERIFICATION_PROMPT
from ..rules import render_verification_targets


def _same_verification_finding(left, right) -> bool:
    if similar(left, right):
        return True
    if ((left.severity == "strength") != (right.severity == "strength")
            or not set(left.pages).intersection(right.pages)):
        return False
    claim_score = claim_similarity(left.claim, right.claim)
    quote_score = claim_similarity(left.evidence_quote, right.evidence_quote)
    return (claim_score >= CLAIM_SIMILARITY_THRESHOLD or quote_score >= 0.65)


def _has_chinese_observation(row: dict) -> bool:
    return any(has_chinese_language(row.get(key, ""))
               for key in ("claim", "impact", "action"))


class VerificationAgent:
    """Resolves specialist observations left at '확인 필요' (verify).

    A specialist emits `verify` when the batch it was given did not contain
    enough text to decide. Those rows never reach deterministic_decision, so
    a genuinely serious finding could be dropped purely because the agent
    read the wrong chunk first. This agent re-reads the exact pages the
    verify rows cite and pushes each to a conclusion.

    Escalation is conditional in the same way DisagreementAgent is: the
    pipeline only invokes it when verify rows actually exist, and it sees
    only those rows plus their cited chunks - never the whole paper again.
    """

    agent_id = "verification_round"
    title = "확인 요청 해소 에이전트"

    def __init__(self, llm: LocalOllama):
        self.llm = llm
        self.validation_failures: List[dict] = []

    def resolve(
        self, dossier: str, targets: List[Dict[str, object]],
        chunks: Sequence[Chunk],
    ) -> ReviewArtifact:
        cited = {page for target in targets for page in target["pages"]}
        selected = [chunk for chunk in chunks if cited.intersection(chunk.pages)]
        source_chunks = "\n\n".join(
            "%s\n%s" % (chunk.citation, chunk.text) for chunk in selected
        )
        page_texts: Dict[int, str] = {}
        for chunk in selected:
            for page in chunk.pages:
                value = chunk.page_texts.get(page)
                if value is None and len(chunk.pages) == 1:
                    value = chunk.text
                if value:
                    page_texts[page] = value
        # Without the cited source text there is nothing new to check
        # against, and re-asking the model would only invite it to guess.
        valid_pages = cited & set(page_texts)
        if not source_chunks or not valid_pages:
            return ReviewArtifact(
                self.agent_id, self.title,
                "확인 요청에 해당하는 원문 청크를 찾지 못해 판정을 유보합니다.",
            )
        prompt = VERIFICATION_PROMPT.format(
            dossier=dossier,
            targets=render_verification_targets(targets),
            source_chunks=source_chunks,
        ) + ("\n\nLanguage requirement: Write claim, impact, and action in Korean. "
             "Do not write Chinese prose or use Han characters in these fields.")
        raw = self.llm.chat(BASE_SYSTEM, prompt, max_tokens=900, json_mode=True)
        first_raw = raw
        try:
            first_payload = json.loads(raw)
        except (ValueError, TypeError):
            first_payload = None
        first_rows = (first_payload.get("observations")
                      if isinstance(first_payload, dict) else None)
        language_bad = [row for row in first_rows if isinstance(row, dict)
                        and _has_chinese_observation(row)] if isinstance(first_rows, list) else []
        retried = False
        if language_bad:
            try:
                raw = self.llm.chat(
                    BASE_SYSTEM,
                    prompt + ("\n\nThe previous response contained Chinese text. "
                              "Retry once and write all claim, impact, and action fields in Korean."),
                    max_tokens=900, json_mode=True,
                )
                retried = True
            except CallBudgetExceeded:
                # A row that failed language validation is excluded below if
                # the call cap does not permit the single retry.
                raw = ""
            if raw:
                try:
                    retry_payload = json.loads(raw)
                except (ValueError, TypeError):
                    retry_payload = None
                if not (isinstance(retry_payload, dict)
                        and isinstance(retry_payload.get("observations"), list)):
                    raw = first_raw
                    retried = False
            else:
                raw = first_raw
        rows, errors = validate_observations(
            raw, valid_pages, source_chunks, page_texts
        )
        self.validation_failures.extend(
            {
                "agent_id": self.agent_id,
                "attempt": "first",
                "category": classify_validation_error(message),
                "message": message,
                "recovered": False,
            }
            for message in errors
        )
        try:
            selected_payload = json.loads(raw)
        except (ValueError, TypeError):
            selected_payload = None
        selected_rows = (selected_payload.get("observations")
                         if isinstance(selected_payload, dict) else None)
        bad_rows = [row for row in selected_rows if isinstance(row, dict)
                    and _has_chinese_observation(row)] if isinstance(selected_rows, list) else []
        if bad_rows:
            bad_keys = {(str(row.get("claim", "")).strip(),
                         str(row.get("evidence_quote", "")).strip()) for row in bad_rows}
            rows = [row for row in rows
                    if (row.claim, row.evidence_quote) not in bad_keys]
            errors.extend(["output_language_error"] * len(bad_rows))
        for _ in language_bad:
            self.validation_failures.append({
                "agent_id": self.agent_id, "attempt": "first",
                "category": "output_language_error",
                "message": "Han-heavy Chinese text in claim/impact/action",
                "recovered": retried and not bad_rows,
            })
        deduped, merges = dedup_rows(
            [(self.agent_id, row, []) for row in rows],
            similarity=_same_verification_finding,
        )
        rows = [row for _, row, _ in deduped]
        content = render_observations(rows)
        if errors:
            content += "\n\n검증 제외 항목: %d개" % len(errors)
        return ReviewArtifact(
            self.agent_id, self.title, content, observations=rows,
            metadata={
                "validation_failures": list(self.validation_failures),
                "target_count": len(targets),
                "dedup": merges,
            },
        )
