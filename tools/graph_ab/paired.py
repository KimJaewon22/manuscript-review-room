"""Paired before/after scoring of graph runs on fault-injected papers.

A graph run keeps the reviewers' first findings in its cache, so the same run
gives both sides of the comparison: what the reviewers found before the graph
touched anything, and what the report contains after cross-examination and the
chief's follow-up. Both are scored with faultbench's own matcher against the
same answer key, so run-to-run randomness cannot explain a difference.

    python -m tools.graph_ab.paired runs/graph_ab_faults/summary.json
"""

import argparse
import glob
import json
import sys
from pathlib import Path

from tools.faultbench.score import score


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def initial_observations(run_dir):
    """Reviewer findings as cached before the graph ran (all lenses, all reviewers)."""
    rows = []
    for path in sorted(glob.glob(str(Path(run_dir) / "cache" / "*" / "*" / "reviewers" / "*.json"))):
        for artifact in read_json(path).get("artifacts", []):
            rows.extend(artifact.get("observations", []))
    return rows


def final_observations(run_dir):
    return read_json(Path(run_dir) / "result.json")["observations"]


def paired(summary):
    papers = {paper["id"]: paper for paper in summary["papers"]}
    out = []
    for run in summary["runs"]:
        paper = papers[run["id"]]
        if "answer_key" not in paper or not run.get("result"):
            continue
        run_dir = Path(run["result"]).parent
        key = read_json(paper["answer_key"])
        before = score(initial_observations(run_dir), key)
        after = score(final_observations(run_dir), key)
        trace = read_json(run_dir / "graph_trace.json") if (run_dir / "graph_trace.json").is_file() else {}
        dialogue = run.get("dialogue") or {}
        rows = []
        for old, new in zip(before["per_injection"], after["per_injection"]):
            rows.append({"type": old["type"], "page": old["page"],
                         "before": old["detected"], "after": new["detected"],
                         "type_only_before": old["type_only"], "type_only_after": new["type_only"]})
        out.append({
            "id": run["id"], "injections": before["overall"]["injected"],
            "detected_before": before["overall"]["detected"],
            "detected_after": after["overall"]["detected"],
            "unmatched_before": before["unmatched_observation_count"],
            "unmatched_after": after["unmatched_observation_count"],
            "observations_before": len(initial_observations(run_dir)),
            "observations_after": len(final_observations(run_dir)),
            "llm_calls": run.get("llm_calls"), "seconds": run.get("seconds"),
            "graph_calls": trace.get("calls_used"), "loops": trace.get("loops"),
            "skipped": [row.get("stage") for row in run.get("skipped", [])],
            "dialogue": dialogue, "injection_rows": rows,
        })
    return out


def render(rows):
    lines = ["| 논문 | 주입 | 그래프 전 | 그래프 후 | 지적 수 전→후 | 유형 불일치 전→후 | 호출 | 시간(s) |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for row in rows:
        lines.append("| %s | %d | %d | %d | %d→%d | %d→%d | %s | %s |" % (
            row["id"], row["injections"], row["detected_before"], row["detected_after"],
            row["observations_before"], row["observations_after"],
            row["unmatched_before"], row["unmatched_after"],
            row["llm_calls"], round(row["seconds"]) if row["seconds"] else "-"))
    total = sum(row["injections"] for row in rows)
    before = sum(row["detected_before"] for row in rows)
    after = sum(row["detected_after"] for row in rows)
    lines.append("")
    lines.append("합계: 주입 %d개 중 그래프 전 %d개, 그래프 후 %d개 적중 (%+d)" % (total, before, after, after - before))
    gained = [(row["id"], item["type"], item["page"]) for row in rows
              for item in row["injection_rows"] if item["after"] and not item["before"]]
    lost = [(row["id"], item["type"], item["page"]) for row in rows
            for item in row["injection_rows"] if item["before"] and not item["after"]]
    lines.append("그래프가 새로 잡은 주입: %s" % (gained or "없음"))
    lines.append("그래프 때문에 잃은 주입: %s" % (lost or "없음"))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    rows = paired(read_json(args.summary))
    if args.json:
        args.json.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sys.stdout.write(render(rows) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
