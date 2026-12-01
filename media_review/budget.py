"""LLM call caps (architecture_v2 sections 2 and 4), enforced by
ReviewPipeline._counted_backend.

A call past the cap raises CallBudgetExceeded instead of reaching the
backend. Each stage catches it and records itself as '미수행' (not run), so
the run still ends with a report built from the deterministic stages and
whatever LLM stages finished (partial result). It never fails the run.
"""

from typing import Optional

# Section 4 targets plus repair slack. CLI ('full') profile: fast 4 /
# balanced 5 / precise 6 calls without repairs, +2 repairs each. Local
# Ollama: the table's own caps already include repair slack for balanced
# (<=9) and precise (<=14); fast 4 +2 repairs stays near the 10-minute
# limit at the measured ~96 s per call.
CALL_LIMITS = {
    "full": {"fast": 6, "balanced": 7, "precise": 8},
    "local": {"fast": 6, "balanced": 9, "precise": 14},
    # Full cross (precise only) adds reviewers A and B on the other model:
    # 8 nominal calls (reader, A, B, C, A', B', editorial, source recheck)
    # + 2 repairs.
    "cross_full": {"precise": 10},
}
SKIPPED = "미수행"
# '총괄 편집장' (agents/chief_agent.py, off by default, --chief): review plan 1,
# targeted re-review 0~1 and the chief letter 0~1 (no letter without
# observations). Added on top of the mode cap so the chief never takes a
# reviewer's or the auditor's calls.
CHIEF_CALLS = {"chief_plan": 1, "chief_rereview": 1, "chief_letter": 1}
GRAPH_CALLS = {"challenge": 3, "response": 3, "chief_gate": 1, "followup": 3, "arbiter": 1}


class CallBudgetExceeded(RuntimeError):
    """Raised by the counted backend instead of making a call past the cap."""


class ModelCallFailed(CallBudgetExceeded):
    """A cross-model CLI failure; never substitute the other assigned model."""

    def __init__(self, model: str, detail: str = "", reason: str = "model_failure",
                 exit_code=None, stderr: str = "", attempts: int = 1,
                 stdout_summary: str = ""):
        super().__init__("%s CLI call failed: %s" % (model, detail))
        self.model = model
        self.detail = detail
        self.reason = reason
        self.exit_code = exit_code
        self.stderr = stderr
        self.attempts = attempts
        self.stdout_summary = stdout_summary


MINOR_CALLS = 1  # optional minor-point model call (agents/minor_agent.py)
REBUTTAL_CALLS = 2  # at most one call per reviewer, two reviewers


def call_limit(mode: str, profile: str, override: Optional[int] = None,
               rebuttal: bool = False, chief: bool = False,
               minor: bool = False, graph: bool = False,
               graph_max_loops: int = 1, graph_rounds: int = 2) -> int:
    if override:
        return int(override)
    limits = CALL_LIMITS[profile]
    base = limits.get(mode) or limits.get("fast") or max(limits.values())
    graph_calls = 0
    if graph:
        responses = GRAPH_CALLS["response"] + (2 if profile == "cross_full" else 0)
        per_pass = GRAPH_CALLS["challenge"]
        if graph_rounds == 2:
            per_pass += responses
        # The chief's gap check runs after every pass but only matters when a follow-up can
        # follow it; the arbiter runs once at the end.
        gate = GRAPH_CALLS["chief_gate"] * (1 + graph_max_loops) if graph_max_loops else 0
        graph_calls = (per_pass * (1 + graph_max_loops) + gate
                       + GRAPH_CALLS["followup"] * graph_max_loops + GRAPH_CALLS["arbiter"])
    return (base + (REBUTTAL_CALLS if rebuttal else 0)
            + (sum(CHIEF_CALLS.values()) if chief else 0)
            + (MINOR_CALLS if minor else 0) + graph_calls)


def skipped_stage(stage: str, detail: str = "", reason: str = "call_limit") -> dict:
    return {"stage": stage, "status": SKIPPED, "reason": reason,
            "detail": detail}
