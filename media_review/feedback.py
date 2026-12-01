"""Human verdicts recorded against individual agent observations.

The pipeline is otherwise fully automatic: whatever the specialists validate
becomes the verdict, and a reviewer who disagrees has no way to say so other
than ignoring the report. This stores per-observation human decisions next
to the run so `deterministic_decision` can drop findings a person rejected,
while the original observation stays in the evidence trace - the record of
what the agents actually claimed is never rewritten.

Feedback is keyed by Observation.observation_id, which is derived from the
finding's own content, so a verdict still matches after a rerun.
"""

import hashlib
import json
from pathlib import Path
from typing import Dict, List, Set

FEEDBACK_FILENAME = "human_feedback.json"
STATUSES = ("accepted", "disputed")


def feedback_path(run_dir: Path) -> Path:
    return Path(run_dir) / FEEDBACK_FILENAME


def load_feedback(run_dir: Path) -> Dict[str, Dict[str, str]]:
    path = feedback_path(run_dir)
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    entries = payload.get("entries")
    if not isinstance(entries, dict):
        return {}
    return {
        str(key): value for key, value in entries.items()
        if isinstance(value, dict) and (value.get("status") in STATUSES or (value.get("status") is None and isinstance(value.get("note"), str) and bool(value["note"].strip())))
    }


def save_feedback(run_dir: Path, entries: Dict[str, Dict[str, str]]) -> Path:
    path = feedback_path(run_dir)
    path.write_text(
        json.dumps(
            {"version": 2, "entries": entries}, ensure_ascii=False, indent=2
        ),
        encoding="utf-8",
    )
    return path


def record(
    run_dir: Path, observation_id: str, status: str, note: str = "",
    item_type: str = "observation",
) -> Dict[str, Dict[str, str]]:
    if status not in STATUSES and not (status is None and note.strip()):
        raise ValueError("status must be one of %s" % (STATUSES,))
    if item_type not in {"observation", "revision"}:
        raise ValueError("item_type must be observation or revision")
    entries = load_feedback(run_dir)
    entries[observation_id] = {"status": status, "note": note, "item_type": item_type}
    save_feedback(run_dir, entries)
    return entries


def clear(run_dir: Path, observation_id: str) -> Dict[str, Dict[str, str]]:
    entries = load_feedback(run_dir)
    entries.pop(observation_id, None)
    save_feedback(run_dir, entries)
    return entries


def dismissed_ids(run_dir: Path) -> Set[str]:
    return {
        key for key, value in load_feedback(run_dir).items()
        if value["status"] == "disputed" and value.get("item_type", "observation") == "observation"
    }


def feedback_digest(run_dir: Path) -> str:
    """Stable digest of the recorded verdicts.

    The pipeline stores this in run_state.json and compares it before
    reusing a completed run, so editing feedback re-runs the (cached, hence
    cheap) synthesis step instead of silently returning the stale verdict.
    """
    entries = {key: value for key, value in load_feedback(run_dir).items() if value["status"] in STATUSES}
    if not entries:
        return "none"
    canonical = json.dumps(
        {key: entries[key]["status"] for key in sorted(entries)},
        sort_keys=True, separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def render_feedback_section(
    run_dir: Path, observations: List[Dict[str, object]], revisions=None,
) -> str:
    """Markdown summary of human verdicts for the final report."""
    entries = load_feedback(run_dir)
    if not entries:
        return "기록된 사람 검토 의견이 없습니다."
    claims = {
        str(row.get("observation_id")): str(row.get("claim", ""))
        for row in observations
    }
    claims.update({row["id"]: row["proposed_text"] for row in (revisions or [])})
    labels = {"accepted": "동의", "disputed": "이의 제기(판정에서 제외)"}
    lines = [
        "| ID | 사람 판단 | 대상 관찰 | 메모 |",
        "|---|---|---|---|",
    ]
    for key in sorted(entries):
        value = entries[key]
        note = str(value.get("note", "")).replace("|", "\\|").replace("\n", " ")
        claim = claims.get(key, "(이번 실행의 항목에서 찾지 못함)")
        claim = claim.replace("|", "\\|").replace("\n", " ")
        lines.append(
            "| `%s` | %s | %s | %s |"
            % (key, labels.get(value["status"], "\uBBF8\uD310\uB2E8"), claim, note or "-")
        )
    return "\n".join(lines)
