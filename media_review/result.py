"""Schema 0.1 result assembly from validated, persisted review artifacts."""

import json
from datetime import datetime, timezone
from pathlib import Path

from .feedback import load_feedback
from .literature import LiteratureStore
from .models import ABSENCE_KINDS
from .submission_checklist import build_submission_checklist, render_submission_checklist


def effective_model(config):
    if config.backend == "claude":
        return "claude-cli"
    if config.backend == "codex":
        return "codex-cli"
    if config.backend == "cross":
        return "cross-cli"
    return config.model


def _read_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _reaction(entries, item_id):
    value = entries.get(item_id, {})
    return {"status": value.get("status"), "note": value.get("note", "")}


def refresh_reactions(run_dir: Path) -> dict:
    """Rebuild reaction views without rerunning any model stage."""
    path = run_dir / "result.json"
    result = json.loads(path.read_text(encoding="utf-8"))
    entries = load_feedback(run_dir)
    for item in result["observations"]:
        item["user_reaction"] = _reaction(entries, item["id"])
    for item in result["revisions"]:
        item["user_reaction"] = _reaction(entries, item["id"])
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def write_result(run_dir, paper, config, started_at, finished_at, llm_calls):
    observations = _read_json(run_dir / "observations.json", [])
    revisions = _read_json(run_dir / "revisions.json", [])
    validation = _read_json(run_dir / "validation_report.json", {})
    revision_quality = _read_json(run_dir / "revision_quality.json", {})
    fields = _read_json(run_dir / "field_selection.json", {})
    entries = load_feedback(run_dir)
    observation_rows = []
    cited_pages = set()
    for row in observations:
        cited_pages.update(page for page in row.get("pages", []) if isinstance(page, int))
        observation_rows.append({
            "id": row["observation_id"], "agent_id": row["agent_id"],
            **{key: row[key] for key in (
                "severity", "claim", "pages", "evidence_quote", "impact",
                "action", "confidence")},
            **({key: row[key] for key in ("evidence_kind", "check_id", "needs_human_check", "searched_sections")
                if key in row}
               if row.get("evidence_kind") in ABSENCE_KINDS else {}),
            "user_reaction": _reaction(entries, row["observation_id"]),
        })
    for row in revisions:
        row["user_reaction"] = _reaction(entries, row["id"])
        cited_pages.update(item["page"] for item in row["evidence"] if "page" in item)
    categories = dict(validation.get("by_category", {}))
    for category, count in revision_quality.get("rejection_categories", {}).items():
        categories[category] = categories.get(category, 0) + count
    duration = max(0, finished_at - started_at)
    timed_out = duration > 600
    result = {
        "schema_version": "0.1",
        "meta": {
            "document_id": paper.source_sha256 or paper.document_id,
            "page_count": paper.page_count,
            "model": effective_model(config), "backend": config.backend,
            "external_transmission": config.backend in {"codex", "claude", "cross"},
            "mode": config.review_mode,
            "started_at": datetime.fromtimestamp(started_at, timezone.utc).isoformat(),
            "finished_at": datetime.fromtimestamp(finished_at, timezone.utc).isoformat(),
            "duration_s": round(duration, 3),
            "llm_calls": llm_calls, "timed_out": timed_out,
            "library_version": LiteratureStore(config.library_root).version(),
            "domains": {
                "auto": fields.get("auto", fields.get("fields", [])
                                   if fields.get("source") == "dossier" else []),
                "user": fields.get("user", fields.get("fields", [])
                                   if fields.get("source") == "cli" else None),
            },
        },
        "observations": observation_rows,
        "revisions": revisions,
        "quality": {
            "observations_valid": len(observation_rows),
            "observations_rejected": validation.get("total", 0),
            "revisions_valid": len(revisions),
            "revisions_rejected": revision_quality.get("revisions_rejected", 0),
            "rejection_categories": categories,
            "cited_page_ratio": round(len(cited_pages) / paper.page_count, 4)
                                if paper.page_count else 0,
            "timeouts": int(timed_out),
        },
    }
    checklist = build_submission_checklist(paper, config.target_journal)
    if checklist is not None:
        result["submission_checklist"] = checklist
        (run_dir / "submission_checklist.json").write_text(
            json.dumps(checklist, ensure_ascii=False, indent=2), encoding="utf-8")
        rendered = render_submission_checklist(checklist)
        (run_dir / "submission_checklist.md").write_text(rendered, encoding="utf-8")
        final = run_dir / "final_review.md"
        if final.exists():
            # Result assembly may be retried; never duplicate the appendix.
            markdown = final.read_text(encoding="utf-8").split("\n\n# 투고 전 체크리스트\n", 1)[0]
            final.write_text(markdown.rstrip() + "\n\n" + rendered, encoding="utf-8")
    (run_dir / "result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
