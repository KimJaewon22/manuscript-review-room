"""One-call revision suggestions grounded in validated observations."""

import json
from typing import Iterable, Mapping

from ..models import Observation
from ..observations import validate_revisions
from ..prompts import BASE_SYSTEM, REVISION_PROMPT


class RevisionSuggestionAgent:
    agent_id = "revision_suggestion"

    def __init__(self, llm):
        self.llm = llm

    def suggest(self, observations: Iterable[Observation],
                page_texts: Mapping[int, str], report_checks=None):
        observations = list(observations)
        if not observations:
            return [], {}
        pages = sorted({page for item in observations for page in item.pages
                        if page in page_texts})
        prompt = REVISION_PROMPT.format(
            observations=json.dumps([
                {**item.as_dict(), "id": item.observation_id}
                for item in observations], ensure_ascii=False),
            pages="\n\n".join("[p.%d]\n%s" % (page, page_texts[page])
                              for page in pages),
        )
        raw = self.llm.chat(BASE_SYSTEM, prompt, max_tokens=900, json_mode=True)
        return validate_revisions(raw, page_texts, observations,
                                  report_checks=report_checks)
