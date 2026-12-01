"""Author-revision tracking: did a resubmitted paper address prior issues?

Mirrors AgentReview's author-rebuttal round and the "academic-research-skills"
reference design's traceability matrix. Resolution is judged against the new
paper's global dossier (the same paper-wide context every specialist already
reasons over) rather than by matching page numbers between the two PDF
versions, since a revision commonly repaginates the manuscript.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Tuple


STATUSES = {"resolved", "partially_resolved", "unresolved", "cannot_determine"}

_SPECIALIST_TITLES = {
    "argument": "구조·논증 분석가", "theory": "미디어 이론 분석가",
    "methods": "방법·통계 분석가", "industry": "미디어 산업 분석가",
    "evidence": "근거·사실 검증가",
}


@dataclass
class OriginalIssue:
    issue_id: str
    source_agent: str
    severity: str
    claim: str
    evidence_quote: str


@dataclass
class RevisionResolution:
    issue_id: str
    source_agent: str
    severity: str
    original_claim: str
    status: str
    evidence_quote: str
    rationale: str

    def as_dict(self) -> Dict[str, object]:
        return {
            "issue_id": self.issue_id, "source_agent": self.source_agent,
            "severity": self.severity, "original_claim": self.original_claim,
            "status": self.status, "evidence_quote": self.evidence_quote,
            "rationale": self.rationale,
        }


def load_original_issues(run_dir: Path) -> List[OriginalIssue]:
    """Reconstruct actionable (major/minor) issues from a prior run's cached
    specialist observations, keyed by a stable per-run issue_id. Picks the
    most recently written cache per specialist if more than one exists."""
    cache_files = sorted(
        run_dir.glob("cache/*/*/specialists/*.json"),
        key=lambda path: path.stat().st_mtime,
    )
    latest_by_agent: Dict[str, Path] = {}
    for path in cache_files:
        latest_by_agent[path.stem] = path
    issues: List[OriginalIssue] = []
    for agent_id in sorted(latest_by_agent):
        payload = json.loads(latest_by_agent[agent_id].read_text(encoding="utf-8"))
        index = 0
        for row in payload.get("observations", []):
            if row.get("severity") not in {"major", "minor"}:
                continue
            index += 1
            issues.append(OriginalIssue(
                issue_id="%s-%02d" % (agent_id, index),
                source_agent=_SPECIALIST_TITLES.get(agent_id, agent_id),
                severity=row["severity"],
                claim=row["claim"],
                evidence_quote=row["evidence_quote"],
            ))
    return issues


def render_issues(issues: List[OriginalIssue]) -> str:
    lines = [
        "- id=%s [%s] (%s): %s — 원 근거: \"%s\""
        % (issue.issue_id, issue.severity, issue.source_agent,
           issue.claim, issue.evidence_quote)
        for issue in issues
    ]
    return "\n".join(lines) or "지적 사항 없음"


def _json_object(text: str) -> Dict[str, object]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    return json.loads(text)


def validate_resolutions(
    text: str, issues: List[OriginalIssue], new_dossier: str,
) -> Tuple[List[RevisionResolution], List[str]]:
    errors: List[str] = []
    try:
        payload = _json_object(text)
    except (ValueError, TypeError):
        return [], ["유효한 JSON 객체가 아님"]
    rows = payload.get("resolutions")
    if not isinstance(rows, list):
        return [], ["resolutions가 배열이 아님"]
    by_id = {issue.issue_id: issue for issue in issues}
    normalized_dossier = " ".join(new_dossier.split()).lower()
    valid: List[RevisionResolution] = []
    seen_ids = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            errors.append("%d번 항목이 객체가 아님" % (index + 1))
            continue
        issue_id = row.get("issue_id")
        status = row.get("status")
        quote = str(row.get("evidence_quote", "")).strip()
        rationale = str(row.get("rationale", "")).strip()
        normalized_quote = " ".join(quote.split()).lower()
        if issue_id in by_id:
            seen_ids.add(issue_id)
        if issue_id not in by_id:
            errors.append("%d번 issue_id 불일치" % (index + 1))
        elif status not in STATUSES:
            errors.append("%d번 status 오류" % (index + 1))
        elif quote and normalized_quote not in normalized_dossier:
            errors.append("%d번 근거 인용문이 새 지도에 없음" % (index + 1))
        elif not rationale:
            errors.append("%d번 rationale 누락" % (index + 1))
        else:
            issue = by_id[issue_id]
            valid.append(RevisionResolution(
                issue_id=issue_id, source_agent=issue.source_agent,
                severity=issue.severity, original_claim=issue.claim,
                status=str(status), evidence_quote=quote, rationale=rationale,
            ))
    # An issue the model's JSON never mentioned at all would otherwise just
    # vanish from revision_trace.md instead of showing up as unresolved -
    # report it as cannot_determine so the traceability matrix always covers
    # every prior issue, even across a partial/truncated batch response.
    for issue in issues:
        if issue.issue_id not in seen_ids:
            valid.append(RevisionResolution(
                issue_id=issue.issue_id, source_agent=issue.source_agent,
                severity=issue.severity, original_claim=issue.claim,
                status="cannot_determine", evidence_quote="",
                rationale="모델 응답에 해당 항목이 없어 자동으로 확인 불가 처리됨",
            ))
    return valid, errors


def render_traceability_matrix(rows: List[RevisionResolution]) -> str:
    header = (
        "| Issue ID | 에이전트 | 심각도 | 원래 지적 | 상태 | 새 근거 | 판정 이유 |\n"
        "|---|---|---|---|---|---|---|"
    )
    if not rows:
        return header + "\n| - | - | - | - | 추적된 항목 없음 | - | - |"
    labels = {
        "resolved": "해소됨", "partially_resolved": "부분 해소",
        "unresolved": "미해소", "cannot_determine": "확인 불가",
    }
    body = "\n".join(
        "| %s | %s | %s | %s | %s | %s | %s |"
        % (
            row.issue_id, row.source_agent, row.severity,
            row.original_claim.replace("|", "\\|"),
            labels.get(row.status, row.status),
            row.evidence_quote.replace("|", "\\|"),
            row.rationale.replace("|", "\\|"),
        )
        for row in rows
    )
    return header + "\n" + body


def rerevision_summary(rows: List[RevisionResolution]) -> str:
    if not rows:
        return "추적된 이전 지적 사항이 없습니다."
    counts = {"resolved": 0, "partially_resolved": 0, "unresolved": 0, "cannot_determine": 0}
    unresolved_majors = 0
    for row in rows:
        counts[row.status] = counts.get(row.status, 0) + 1
        if row.status in {"unresolved", "cannot_determine"} and row.severity == "major":
            unresolved_majors += 1
    lines = [
        "- 총 %d건 중 해소 %d / 부분 해소 %d / 미해소 %d / 확인 불가 %d"
        % (len(rows), counts["resolved"], counts["partially_resolved"],
           counts["unresolved"], counts["cannot_determine"]),
    ]
    if unresolved_majors:
        lines.append(
            "- 중대 지적 중 %d건이 아직 미해소/확인 불가 상태로 남아 있어 추가 수정이 필요합니다."
            % unresolved_majors
        )
    else:
        lines.append("- 중대 지적은 모두 해소되었거나 부분 해소된 상태입니다.")
    return "\n".join(lines)
