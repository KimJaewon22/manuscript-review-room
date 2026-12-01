"""Cross-model run plan (backend "cross"): which CLI serves which stage.

Call count equals the single high-performance run; only the model per stage
changes. Reader and reviewer A run on Claude, reviewers B and C on Codex. The
editorial auditor is the opposite of the model that produced more reviewer
observations (tie -> Codex), so a model never audits the side it dominates.

`full` (precise only) also runs reviewers A and B on the opposite model
(+2 calls). A failed CLI call never falls back to the other model: that stage
is recorded as '미수행'.
"""

from typing import Dict, List, Sequence, Tuple

from .rules import detect_cross_agreements

CLAUDE, CODEX = "claude", "codex"
OPPOSITE = {CLAUDE: CODEX, CODEX: CLAUDE}
BASE_REVIEWER_MODELS = {"A": CLAUDE, "B": CODEX, "C": CODEX}
READER_MODEL = CLAUDE
FULL_EXTRA = (("A", CODEX), ("B", CLAUDE))
# '총괄 편집장': the plan runs before the auditor is known, on Codex (the
# reader is Claude); the letter runs on the opposite of the auditor, so the
# chief never shares the editorial reviewer's model. A re-review keeps the
# re-asked reviewer's own model.
CHIEF_PLAN_MODEL = CODEX


def chief_model(auditor: str) -> str:
    return OPPOSITE[auditor]


def reviewer_plan(keys: Sequence[str], full: bool) -> List[Tuple[str, str, bool]]:
    """[(reviewer key, model, secondary)] in run order."""
    plan = [(key, BASE_REVIEWER_MODELS[key], False) for key in keys]
    if full:
        plan += [(key, model, True) for key, model in FULL_EXTRA if key in keys]
    return plan


def reviewer_stage(key: str, model: str, secondary: bool) -> str:
    return "reviewer_%s%s" % (key, "-" + model if secondary else "")


def stage_models(keys: Sequence[str], full: bool) -> Dict[str, str]:
    """Stage -> model for every stage known before the reviewers run; the
    editorial stages are added by `auditor_for` afterwards."""
    models = {"reader": READER_MODEL, "literature_search": READER_MODEL}
    for key, model, secondary in reviewer_plan(keys, full):
        models[reviewer_stage(key, model, secondary)] = model
    return models


def observation_counts(reviews) -> Dict[str, int]:
    counts = {CLAUDE: 0, CODEX: 0}
    for review in reviews:
        model = review.metadata.get("model")
        if model in counts:
            counts[model] += len(review.observations)
    return counts


def auditor_for(counts: Dict[str, int]) -> str:
    """Opposite of the model with more observations; a tie goes to Codex."""
    if counts.get(CLAUDE, 0) == counts.get(CODEX, 0):
        return CODEX
    return OPPOSITE[CLAUDE if counts[CLAUDE] > counts[CODEX] else CODEX]


def cross_summary(
    reviews, clusters, stages: Dict[str, str], counts: Dict[str, int],
    full: bool, not_run: Sequence[dict],
) -> dict:
    """Content of cross_models.json (a separate artifact; result.json is
    unchanged). `clusters` come from rules.detect_disagreements."""
    agreements = detect_cross_agreements(reviews)
    conflicts = [row for row in clusters if row.get("cross_model")]
    by_model: Dict[str, List[str]] = {CLAUDE: [], CODEX: []}
    for review in reviews:
        model = review.metadata.get("model")
        if model in by_model:
            by_model[model].extend(row.observation_id for row in review.observations)
    return {
        "backend": "cross",
        "full_cross": full,
        "stages": dict(stages),
        "observation_counts": dict(counts),
        "observation_ids": by_model,
        "editorial_rule": "관찰을 더 많이 낸 모델의 반대 모델이 감수(동률이면 Codex)",
        "agreement_count": len(agreements),
        "conflict_count": len(conflicts),
        "agreements": agreements,
        "conflicts": conflicts,
        "not_run": list(not_run),
    }
