"""In-memory graph state. Prompts and page excerpts remain node-local."""

from typing import Dict, List, TypedDict

from ..models import ReviewArtifact


class State(TypedDict):
    reviews: List[ReviewArtifact]
    dialogue: Dict[str, object]
    trace: List[dict]
    round: int
    loop: int
    calls_used: int
    skipped: List[dict]
    done: bool
    followups: List[dict]
    previous: List[dict]
    new_ids: List[str]
