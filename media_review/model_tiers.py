"""Model tier per stage (config.model_tier = 'tiered' | 'uniform').

'tiered' passes an explicit model per stage to the Claude Code / Codex CLI so
the core judgment stages get the strongest model and mechanical ones a cheap
one. 'uniform' passes no model argument (CLI default, the pre-tier behaviour).
Stage names are the `llm.stage(...)` names recorded in call_log.json.
"""
import contextvars
from typing import Dict, List, Optional, Tuple

TIERED, UNIFORM = "tiered", "uniform"
TIER_MODES = (TIERED, UNIFORM)
HIGH, MID, LOW = "high", "mid", "low"

# Stage of the call in flight; the pipeline sets it so the CLI backends can
# pick the model without a changed chat() signature.
current_stage = contextvars.ContextVar("model_tier_stage", default="")
current_reasoning_effort = contextvars.ContextVar("model_tier_reasoning_effort", default=None)

# tier -> (claude model id, codex model slug, codex reasoning effort)
TIER_MODELS: Dict[str, Tuple[str, str, str]] = {
    HIGH: ("claude-opus-5-5", "gpt-6.1-sol", "high"),
    MID: ("claude-sonnet-5-5", "gpt-6.1-terra", "low"),
    LOW: ("claude-haiku-5-5", "gpt-6-luna", "low"),
}

# High: core judgment (+ every reviewer_* stage). Mid: structuring / writing
# (+ every rebuttal_* stage). Low: mechanical.
HIGH_STAGES = ("editorial", "chief_rereview")
MID_STAGES = (
    "reader", "chief_plan", "chief_letter",
    # source_recheck rules major/minor/resolved against the source pages and
    # can drop or downgrade an observation: a judgment, so mid, not low.
    "source_recheck",
)
LOW_STAGES = ("literature_search", "minor_pass")
# A call outside any named stage is unknown, so it is not trusted to be low.
UNKNOWN_TIER = MID


def stage_tier(stage: Optional[str]) -> str:
    stage = stage or ""
    if stage in HIGH_STAGES or stage.startswith(("reviewer_", "graph_")):
        return HIGH
    if stage in MID_STAGES or stage.startswith("rebuttal_"):
        return MID
    if stage in LOW_STAGES:
        return LOW
    return UNKNOWN_TIER


def claude_model(stage: Optional[str]) -> str:
    return TIER_MODELS[stage_tier(stage)][0]


def codex_model(stage: Optional[str]) -> Tuple[str, str]:
    _, slug, effort = TIER_MODELS[stage_tier(stage)]
    return slug, effort


def claude_args(model_tier: str, stage: Optional[str]) -> List[str]:
    return ["--model", claude_model(stage)] if model_tier == TIERED else []


def codex_args(model_tier: str, stage: Optional[str]) -> List[str]:
    if model_tier != TIERED:
        return []
    slug, effort = codex_model(stage)
    override = current_reasoning_effort.get()
    if stage == "editorial" and override:
        effort = override
    return ["-m", slug, "-c", "model_reasoning_effort=%s" % effort]


def model_id(provider: str, model_tier: str, stage: Optional[str]) -> str:
    """Model id recorded in call_log.json; '' for uniform (CLI default)."""
    if model_tier != TIERED:
        return ""
    return claude_model(stage) if provider == "claude" else codex_model(stage)[0]
