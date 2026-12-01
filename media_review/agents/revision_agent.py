from typing import List

from ..llm import LocalOllama
from ..prompts import BASE_SYSTEM, REVISION_CHECK_PROMPT
from ..rerevision import (
    OriginalIssue, RevisionResolution, render_issues, validate_resolutions,
)


class RevisionAgent:
    """Checks, per prior-review issue, whether a resubmitted paper's new
    dossier resolves it - a lightweight stand-in for AgentReview's author
    rebuttal / re-review round, without needing page alignment between the
    original and revised PDF."""

    agent_id = "revision_check"
    title = "재검토 추적 에이전트"
    BATCH_SIZE = 8

    def __init__(self, llm: LocalOllama):
        self.llm = llm

    def _prompt(self, batch: List[OriginalIssue], new_dossier: str) -> str:
        return REVISION_CHECK_PROMPT.format(
            issues=render_issues(batch), new_dossier=new_dossier,
        )

    def review(
        self, new_dossier: str, issues: List[OriginalIssue]
    ) -> List[RevisionResolution]:
        resolutions: List[RevisionResolution] = []
        for start in range(0, len(issues), self.BATCH_SIZE):
            batch = issues[start:start + self.BATCH_SIZE]
            raw = self.llm.chat(
                BASE_SYSTEM, self._prompt(batch, new_dossier),
                max_tokens=900, json_mode=True,
            )
            rows, errors = validate_resolutions(raw, batch, new_dossier)
            if errors and "{" in raw:
                repair = (
                    self._prompt(batch, new_dossier)
                    + "\n\n이전 출력은 다음 검증에 실패했다: " + "; ".join(errors)
                    + "\nissue_id를 정확히 그대로 사용하고 status는 지정된 값 중"
                    " 하나로 다시 출력하라."
                )
                raw = self.llm.chat(BASE_SYSTEM, repair, max_tokens=900, json_mode=True)
                rows, _ = validate_resolutions(raw, batch, new_dossier)
            resolutions.extend(rows)
        return resolutions
