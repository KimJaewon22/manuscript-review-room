"""Record human verdicts on individual findings of a finished review.

Disputed findings stop driving the verdict on the next run while staying
visible in the evidence trace. Re-run the same PDF in the same mode
afterwards: every upstream stage is cached, so only the final synthesis is
recomputed.

    python -m media_review.feedback_cli list "runs\\<문서ID>"
    python -m media_review.feedback_cli dispute "runs\\<문서ID>" <ID> --note "..."
    python -m media_review.feedback_cli accept  "runs\\<문서ID>" <ID>
    python -m media_review.feedback_cli clear   "runs\\<문서ID>" <ID>
"""

import argparse
import json
from pathlib import Path
from typing import Dict, List

from .feedback import clear, load_feedback, record

SEVERITY_LABELS = {
    "strength": "강점", "major": "중대", "minor": "경미", "verify": "확인필요",
}


def _load_observations(run_dir: Path) -> List[Dict[str, object]]:
    path = run_dir / "observations.json"
    if not path.exists():
        raise SystemExit(
            "observations.json이 없습니다. 먼저 이 원고의 검토를 완료하십시오: %s" % run_dir
        )
    return json.loads(path.read_text(encoding="utf-8"))


def _resolve_id(observations: List[Dict[str, object]], value: str) -> str:
    """Accept a unique id prefix so ids do not have to be typed in full."""
    ids = [str(row["observation_id"]) for row in observations]
    if value in ids:
        return value
    matches = sorted({item for item in ids if item.startswith(value)})
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise SystemExit("해당 ID의 관찰을 찾지 못했습니다: %s" % value)
    raise SystemExit(
        "ID 접두사가 모호합니다(%s). 더 길게 입력하십시오: %s"
        % (value, ", ".join(matches))
    )


def _list(run_dir: Path) -> None:
    observations = _load_observations(run_dir)
    entries = load_feedback(run_dir)
    labels = {"accepted": "동의", "disputed": "이의"}
    print("%-14s %-8s %-22s %-6s %s" % ("ID", "심각도", "에이전트", "사람", "판단"))
    for row in observations:
        key = str(row["observation_id"])
        status = entries.get(key, {}).get("status", "")
        claim = " ".join(str(row.get("claim", "")).split())
        print("%-14s %-8s %-22s %-6s %s" % (
            key,
            SEVERITY_LABELS.get(str(row.get("severity")), str(row.get("severity"))),
            str(row.get("agent", ""))[:22],
            labels.get(status, "-"),
            claim[:70],
        ))
    counted = sum(
        1 for row in observations
        if row.get("severity") == "major"
        and row.get("confidence") in ("high", "medium")
        and entries.get(str(row["observation_id"]), {}).get("status") != "disputed"
    )
    print("\n총 %d건 / 기록된 사람 의견 %d건 / 판정에 반영되는 중대 문제 %d건"
          % (len(observations), len(entries), counted))


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Record human verdicts on review findings"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list", help="Show findings and recorded verdicts")
    listing.add_argument("run_dir")
    for name, help_text in (
        ("dispute", "Reject a finding so it stops driving the verdict"),
        ("accept", "Mark a finding as confirmed by a human"),
        ("clear", "Remove a previously recorded verdict"),
    ):
        command = sub.add_parser(name, help=help_text)
        command.add_argument("run_dir")
        command.add_argument("observation_id")
        if name != "clear":
            command.add_argument("--note", default="")
    args = parser.parse_args()

    run_dir = Path(args.run_dir).resolve()
    if not run_dir.is_dir():
        raise SystemExit("검토 디렉터리를 찾을 수 없습니다: %s" % run_dir)
    if args.command == "list":
        _list(run_dir)
        return 0

    observation_id = _resolve_id(_load_observations(run_dir), args.observation_id)
    if args.command == "clear":
        clear(run_dir, observation_id)
        print("의견 삭제: %s" % observation_id)
    else:
        status = "disputed" if args.command == "dispute" else "accepted"
        record(run_dir, observation_id, status, args.note)
        print("기록됨: %s -> %s" % (observation_id, status))
    print("반영하려면 같은 모드로 검토를 다시 실행하십시오(종합 단계만 재계산됩니다).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
