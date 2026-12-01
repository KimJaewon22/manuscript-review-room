"""One-shot rebuttal (v2 '반론'): the reviewer who raised an observation may
contest an editorial drop or downgrade once.

Selection, grouping and resolution are deterministic. The call only asks the
original reviewer to accept or contest; a contest restores the observation
only when its `new_quote` passes `validate_observations` on the cited pages,
is not the original quote, and the editor's reason was lack of evidence.
Anything else keeps the editor's decision and is recorded as '이견 있음'.
Mechanical ([자동]) drops are never sent. The result schema is unchanged:
outputs are rebuttal.json plus one report section.
"""

import json
import re
from typing import Dict, List, Optional, Sequence, Tuple

from .budget import CallBudgetExceeded
from .models import Observation, Paper
from .observations import _json_object, validate_observations
from .prompts import BASE_SYSTEM, REBUTTAL_PROMPT

MAX_GROUPS = 2  # the budget grants two extra calls
STANCES = {"accept", "contest"}
# The editor's reason says the cited text does not carry the claim.
_WEAK_EVIDENCE = re.compile(
    r"근거\s*(?:가\s*)?(?:부족|불충분|약|미흡|없)|증거\s*(?:가\s*)?(?:부족|불충분)|"
    r"인용(?:이|문이|구절이)?\s*(?:판단을\s*)?(?:받치지|뒷받침|지지|충분하지|부족|불충분|약)|"
    r"(?:받치지|뒷받침(?:하|되)지|지지하지|입증하지)\s*(?:못|않)|"
    r"직접(?:적으로)?\s*(?:지지|뒷받침|보여주)\S*\s*(?:않|못)|"
    r"insufficient|does not support|not supported", re.I)


def enabled(config, plan=None) -> bool:
    """config.rebuttal True/False decides. None leaves it to the chief's
    adopted plan (`plan["rebuttal"]`) and is off without the chief: the A/B
    on synthetic samples (eval/results/rebuttal_ab.json) showed no recall
    gain for +2 calls on average."""
    if config.rebuttal is not None:
        return bool(config.rebuttal)
    if getattr(config, "chief", False) and plan:
        return bool(plan.get("rebuttal"))
    return False


def is_weak_evidence_reason(reason: str) -> bool:
    return bool(_WEAK_EVIDENCE.search(reason or ""))


def _norm(text: str) -> str:
    return " ".join(str(text).split()).casefold()


def select(audit: Sequence[dict], numbered) -> List[dict]:
    """Editor drops and downgrades that a model (not a rule) decided, with
    the reviewer who raised each. `numbered` is EditorialAgent.number()."""
    by_id = {obs.observation_id: (oid, review, obs) for oid, review, obs in numbered}
    rows = []
    for decision in audit:
        if decision.get("action") not in {"drop", "downgrade"}:
            continue
        if "[자동]" in str(decision.get("reason", "")):
            continue
        found = by_id.get(decision.get("observation_id"))
        if found is None:
            continue
        oid, review, obs = found
        rows.append({
            "obs_id": oid, "observation_id": obs.observation_id,
            "action": decision["action"], "editor_reason": decision.get("reason", ""),
            "reviewer": review.metadata.get("reviewer") or review.agent_id,
            "reviewer_title": review.metadata.get("reviewer_title") or review.title,
            "model": review.metadata.get("model"), "obs": obs,
        })
    return rows


def group(rows: Sequence[dict]) -> Tuple[List[Tuple[str, List[dict]]], List[str]]:
    """Per reviewer, largest groups first, at most MAX_GROUPS; the reviewers
    left out are returned so the cap is visible in rebuttal.json."""
    groups: Dict[str, List[dict]] = {}
    for row in rows:
        groups.setdefault(row["reviewer"], []).append(row)
    ordered = sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))
    return ordered[:MAX_GROUPS], [name for name, _ in ordered[MAX_GROUPS:]]


def stage_name(reviewer: str) -> str:
    return "rebuttal_" + reviewer


def prompt(editorial, paper: Paper, title: str, rows: Sequence[dict]) -> str:
    windows: Dict[int, List[str]] = {}
    for row in rows:
        for page in row["obs"].pages:
            windows.setdefault(page, []).append(row["obs"].evidence_quote)
    _, page_text, _ = editorial.pages(paper, set(windows), windows)
    items = []
    for row in rows:
        obs = row["obs"]
        items.append("%s [%s] %s/%s: %s — “%s” [pp.%s]\n  감수자 %s: %s" % (
            row["obs_id"], row["reviewer_title"], obs.severity, obs.confidence, obs.claim,
            obs.evidence_quote, ",".join(str(p) for p in obs.pages),
            {"drop": "제외", "downgrade": "확신도 낮춤"}[row["action"]], row["editor_reason"]))
    return REBUTTAL_PROMPT.format(reviewer=title, items="\n".join(items),
                                  pages=page_text or "(없음)")


def parse(raw: str) -> Tuple[Optional[List[dict]], List[str]]:
    try:
        payload = _json_object(raw)
    except (ValueError, TypeError):
        return None, ["유효한 JSON이 아님"]
    items = payload.get("rebuttals") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return None, ["rebuttals가 배열이 아님"]
    return [item for item in items if isinstance(item, dict)], []


def resolve(row: dict, item: Optional[dict], paper: Paper) -> dict:
    """Deterministic outcome for one selected observation.

    upheld   no contest (accept, no answer, invalid answer)
    restored contest + valid new quote + editor reason was weak evidence
    disputed any other contest: the editor's decision stays, '이견 있음'
    """
    obs: Observation = row["obs"]
    record = {
        "obs_id": row["obs_id"], "observation_id": row["observation_id"],
        "reviewer": row["reviewer"], "model": row["model"], "action": row["action"],
        "editor_reason": row["editor_reason"], "stance": "none", "reason": "",
        "new_quote": "", "pages": [], "new_quote_valid": None, "outcome": "upheld",
    }
    if item is None:
        record["note"] = "소명 응답 없음"
        return record
    stance = item.get("stance")
    record["stance"] = stance if stance in STANCES else "invalid"
    record["reason"] = str(item.get("reason", "")).strip()
    if stance != "contest":
        return record
    quote = str(item.get("new_quote") or "").strip()
    pages = item.get("pages")
    pages = [p for p in pages if isinstance(p, int)] if isinstance(pages, list) else []
    record.update(new_quote=quote, pages=pages or list(obs.pages))
    old, new = _norm(obs.evidence_quote), _norm(quote)
    valid = False
    if quote and new not in old:
        allowed = [p for p in record["pages"] if p in paper.page_texts]
        if allowed:
            candidate = {
                "severity": obs.severity, "claim": obs.claim, "pages": allowed,
                "evidence_quote": quote, "impact": obs.impact, "action": obs.action,
                "confidence": obs.confidence,
            }
            rows, _ = validate_observations(
                json.dumps({"observations": [candidate]}, ensure_ascii=False), allowed,
                "\n".join(paper.page_texts[p] for p in allowed),
                {p: paper.page_texts[p] for p in allowed})
            valid = bool(rows)
    record["new_quote_valid"] = valid
    if valid and is_weak_evidence_reason(row["editor_reason"]):
        record["outcome"] = "restored"
    else:
        record["outcome"] = "disputed"
    return record


def run(llm, editorial, paper: Paper, audit: Sequence[dict], numbered,
        assign_stage=None) -> dict:
    """Up to one call per reviewer (<= MAX_GROUPS). Returns the rebuttal.json
    content; the caller applies `restore` and renders `render_section`."""
    rows = select(audit, numbered)
    result = {"status": "completed", "selected": len(rows), "llm_calls": 0,
              "groups": [], "skipped_reviewers": [], "records": [], "failures": []}
    if not rows:
        result["status"] = "no_targets"
        return result
    groups, left_out = group(rows)
    result["skipped_reviewers"] = left_out
    for name, members in groups:
        text = prompt(editorial, paper, members[0]["reviewer_title"], members)
        entry = {"reviewer": name, "model": members[0]["model"],
                 "obs_ids": [m["obs_id"] for m in members]}
        answers: Dict[str, dict] = {}
        if assign_stage:
            assign_stage(stage_name(name), members[0]["model"])
        try:
            with llm.stage(stage_name(name)):
                raw = llm.chat(BASE_SYSTEM, text, max_tokens=editorial.max_tokens,
                               json_mode=True)
            result["llm_calls"] += 1
            items, errors = parse(raw)
            if items is None:
                result["failures"].append({"reviewer": name, "message": "; ".join(errors)})
            else:
                answers = {str(i.get("obs_id", "")).strip(): i for i in items}
        except CallBudgetExceeded:
            result["status"] = "partial"
            entry["skipped"] = "call_limit"
        result["groups"].append(entry)
        result["records"].extend(resolve(m, answers.get(m["obs_id"]), paper) for m in members)
    return result


def restore(audit: Sequence[dict], rebuttal: dict) -> List[dict]:
    """Audit decisions after rebuttal: drop -> downgrade, downgrade -> keep
    (the decision row is removed; unlisted observations are kept)."""
    restored = {r["observation_id"] for r in rebuttal.get("records", [])
                if r["outcome"] == "restored"}
    out = []
    for decision in audit:
        if decision["observation_id"] in restored:
            if decision["action"] == "drop":
                out.append({**decision, "action": "downgrade",
                            "reason": "소명으로 복구(제외→확신도 낮춤): " + decision["reason"]})
            continue
        out.append(decision)
    return out


def counts(rebuttal: dict) -> Dict[str, int]:
    base = {"upheld": 0, "restored": 0, "disputed": 0}
    for record in rebuttal.get("records", []):
        base[record["outcome"]] += 1
    return base


def render_section(rebuttal: dict) -> str:
    """Report section: restored items and '이견 있음' (editor kept its call)."""
    records = rebuttal.get("records", [])
    if not records:
        return ""
    label = {"drop": "제외", "downgrade": "확신도 낮춤"}
    tally = counts(rebuttal)
    lines = ["# 반론(소명) 결과", "",
             "편집 감수자가 제외하거나 확신도를 낮춘 관찰 %d건을 원 심사위원에게 한 번 소명받았다 "
             "(복구 %d, 이견 있음 %d, 감수 유지 %d)." % (
                 len(records), tally["restored"], tally["disputed"], tally["upheld"]), ""]
    for record in records:
        if record["outcome"] == "upheld":
            continue
        head = "복구" if record["outcome"] == "restored" else "이견 있음"
        lines.append("- `%s` [%s] 감수자 %s(%s) → 심사위원 소명: %s" % (
            record["observation_id"], head, label[record["action"]],
            record["editor_reason"], record["reason"] or "(사유 없음)"))
        if record["outcome"] == "disputed":
            lines.append("  - 감수자 결정을 유지했다. 새 인용 검증: %s" % (
                "통과" if record["new_quote_valid"] else "미통과 또는 없음"))
    return "\n".join(lines)
