"""Reviewer-concern checklist: question-only prompt block built from knowledge/concern_checklist.json."""

import json
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .prompts import REFEREE_CONCERN_INTRO

CHECKLIST_PATH = Path(__file__).resolve().parent / "knowledge" / "concern_checklist.json"
DEFAULT_MAX_ITEMS = 12
DESIGNS = {"survey", "qualitative", "content_analysis", "experiment", "mixed"}
_DESIGN_ALIASES = {"experiment": {"experiment", "intervention"}}
_REQUIRED = ("type", "definition", "check_questions", "text_checkable")


def _check(item, where: str) -> None:
    if not isinstance(item, dict):
        raise ValueError("%s: item must be an object" % where)
    missing = [key for key in _REQUIRED if key not in item]
    if missing:
        raise ValueError("%s: missing %s" % (where, ", ".join(missing)))
    if not isinstance(item["type"], str) or not item["type"].strip():
        raise ValueError("%s: type must be a non-empty string" % where)
    if not isinstance(item["definition"], str):
        raise ValueError("%s: definition must be a string" % where)
    if not isinstance(item["text_checkable"], bool):
        raise ValueError("%s: text_checkable must be a boolean" % where)
    questions = item["check_questions"]
    # Items that are not text-checkable are dropped later and may have no questions.
    if (not isinstance(questions, list) or not all(isinstance(q, str) and q.strip() for q in questions)
            or (item["text_checkable"] and not questions)):
        raise ValueError("%s: check_questions must be a non-empty list of strings" % where)
    for key in ("freq_papers", "freq_items", "major_ratio"):
        value = item.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("%s: %s must be a number" % (where, key))


def load_concerns(path: Optional[Path] = None) -> List[Dict[str, object]]:
    """Read and validate every entry; raises ValueError on a malformed file."""
    data = json.loads(Path(path or CHECKLIST_PATH).read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("types"), list):
        data = data["types"]  # {"meta": ..., "types": [...]} as built from public reviews
    if not isinstance(data, list):
        raise ValueError("concern checklist must be a JSON list")
    seen = set()
    for index, item in enumerate(data):
        where = "concern[%d]" % index
        _check(item, where)
        if item["type"] in seen:
            raise ValueError("%s: duplicate type %s" % (where, item["type"]))
        seen.add(item["type"])
    return data


def _fits(item, designs: set) -> bool:
    by_design = item.get("by_design")
    if isinstance(by_design, dict):
        def present(value):
            if isinstance(value, dict):
                return bool(value.get("papers") or value.get("items"))
            return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0
        listed = {key for key, value in by_design.items() if present(value)}
    elif isinstance(by_design, list):
        listed = {key for key in by_design if isinstance(key, str)}
    else:
        return True
    wanted = set(designs)
    for design in designs:
        wanted |= _DESIGN_ALIASES.get(design, set())
    return not listed or "all" in listed or bool(listed & wanted)


def detect_designs(pre: Dict[str, object]) -> set:
    return {row.get("design") for row in (pre.get("designs") or []) if isinstance(row, dict)} & DESIGNS


def select_concerns(designs: Sequence[str] = (), limit: int = DEFAULT_MAX_ITEMS,
                    path: Optional[Path] = None) -> List[Dict[str, object]]:
    """text_checkable items by frequency; items fitting the design(s) come first. Missing file -> []."""
    target = Path(path or CHECKLIST_PATH)
    if not target.exists():
        return []
    wanted = set(designs)
    rows = [item for item in load_concerns(target) if item["text_checkable"]]
    rows.sort(key=lambda item: (not _fits(item, wanted), -item.get("freq_papers", 0),
                                -item.get("freq_items", 0), item["type"]))
    return rows[:max(0, int(limit))]


def concern_block(items: Sequence[Dict[str, object]], referee: bool = False) -> str:
    """Questions only (no example quotes, to save tokens); empty string for no items."""
    if not items:
        return ""
    intro = ("아래 확인 질문을 원고에서 하나씩 확인한다. 문제가 실제로 확인될 때만 [p.N] 근거 인용과 함께 지적하고, "
             "원고에서 근거를 찾지 못하면 쓰지 않는다. 질문 자체를 지적으로 옮기지 않는다.")
    if referee:  # an answer of "none" becomes an omission finding instead of being dropped
        intro = REFEREE_CONCERN_INTRO
    lines = ["<심사자 지적 점검표>", intro]
    for number, item in enumerate(items, 1):
        lines.append("%d. %s" % (number, item["type"]))
        lines.extend("   - %s" % question.strip() for question in item["check_questions"])
    lines.append("</심사자 지적 점검표>")
    return "\n".join(lines)
