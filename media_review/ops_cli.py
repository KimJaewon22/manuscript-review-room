import argparse
import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .audit import AuditLog
from .config import ReviewConfig
from .security import validate_local_host, validate_model


def _doctor(config: ReviewConfig):
    warnings = []
    project = Path(__file__).resolve().parents[1]
    if any(name.lower() in str(project).lower() for name in ("onedrive", "dropbox")):
        warnings.append("프로젝트가 동기화 폴더에 있을 수 있습니다.")
    validate_local_host(config.ollama_host)
    validate_model(config.model)
    return {
        "project_root": str(project),
        "ollama_host": config.ollama_host,
        "model": config.model,
        "runs_inside_project": config.output_root.parent == project,
        "library_inside_project": config.library_root.parent == project,
        "warnings": warnings,
        "status": "warning" if warnings else "ok",
    }


def _cleanup(root: Path, days: int, execute: bool):
    root = root.resolve()
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    candidates = []
    if root.exists():
        for path in root.iterdir():
            if not path.is_dir() or path.parent != root:
                continue
            modified = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
            if modified < cutoff:
                candidates.append(path)
    if execute:
        for path in candidates:
            if path.resolve().parent != root:
                raise ValueError("Unsafe cleanup target.")
            shutil.rmtree(path)
    return [str(path) for path in candidates]


def _validation_report(root: Path):
    """Aggregate per-run validation_report.json files.

    One run losing a few observations is noise; the same category dominating
    every run means a prompt or the model itself needs changing, which is
    only visible once the runs are compared side by side.
    """
    root = root.resolve()
    totals, by_category, runs = 0, {}, []
    for path in sorted(root.glob("*/validation_report.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        totals += int(payload.get("total", 0))
        for category, count in (payload.get("by_category") or {}).items():
            by_category[category] = by_category.get(category, 0) + int(count)
        runs.append({
            "run": path.parent.name,
            "total": payload.get("total", 0),
            "unrecovered": payload.get("unrecovered", 0),
        })
    dominant = sorted(by_category.items(), key=lambda item: -item[1])[:3]
    return {
        "run_count": len(runs),
        "rejected_observations": totals,
        "by_category": by_category,
        "top_categories": [name for name, _ in dominant],
        "runs": runs,
    }


def _quality_report(root: Path):
    """List runs whose own self-assessment failed a threshold."""
    root = root.resolve()
    flagged = []
    for path in sorted(root.glob("*/evaluation.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        flags = payload.get("quality_flags") or []
        if flags:
            flagged.append({
                "run": path.parent.name,
                "flags": [flag.get("metric") for flag in flags],
            })
    return {"needs_human_review": flagged, "count": len(flagged)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Security and retention operations")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor")
    sub.add_parser("verify-audit")
    sub.add_parser(
        "validation-report",
        help="Aggregate observations rejected by evidence validation across runs",
    )
    sub.add_parser(
        "quality-report", help="List runs whose self-assessment failed a threshold"
    )
    cleanup = sub.add_parser("cleanup")
    cleanup.add_argument("--days", type=int, default=30)
    cleanup.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    config = ReviewConfig()
    audit = AuditLog(config.output_root / "audit.jsonl")
    if args.command == "doctor":
        print(json.dumps(_doctor(config), ensure_ascii=False, indent=2))
    elif args.command == "verify-audit":
        print("valid" if audit.verify() else "INVALID")
        return 0 if audit.verify() else 1
    elif args.command == "validation-report":
        print(json.dumps(
            _validation_report(config.output_root), ensure_ascii=False, indent=2
        ))
    elif args.command == "quality-report":
        report = _quality_report(config.output_root)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if report["count"] else 0
    else:
        candidates = _cleanup(config.output_root, max(args.days, 1), args.execute)
        print(json.dumps({
            "execute": args.execute, "count": len(candidates), "paths": candidates
        }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
