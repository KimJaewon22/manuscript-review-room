"""Plan or run a sequential pipeline/graph comparison on local PDFs."""

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from time import monotonic

REPO = Path(__file__).resolve().parents[2]
MODES = ("pipeline", "graph")


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def load_papers(manifest):
    papers = read_json(manifest)["papers"]
    seen = set()
    for paper in papers:
        name = paper["id"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name) or name.casefold() in seen:
            raise ValueError("논문 id는 고유한 영문·숫자·밑줄·하이픈 조합이어야 합니다.")
        seen.add(name.casefold())
        if ("expected_issues" in paper) == ("answer_key" in paper):
            raise ValueError("%s: expected_issues 또는 answer_key 중 하나를 지정하세요." % name)
        for field in ("pdf", "answer_key"):
            if field in paper:
                paper[field] = str((manifest.parent / paper[field]).resolve())
        if Path(paper["pdf"]).suffix.lower() != ".pdf":
            raise ValueError("%s: 로컬 PDF 경로가 필요합니다." % name)
    if not papers:
        raise ValueError("평가할 논문을 하나 이상 지정하세요.")
    return papers


def plan(papers, args):
    commands = []
    for paper in papers:
        for orchestrator in ((args.only,) if getattr(args, "only", None) else MODES):
            root = args.output / paper["id"] / orchestrator
            command = [sys.executable, "-m", "media_review.cli", paper["pdf"],
                       "--orchestrator", orchestrator, "--output-root", str(root),
                       "--backend", args.backend, "--mode", args.mode]
            if orchestrator == "graph" and getattr(args, "no_arbiter", False):
                command.append("--no-arbiter")
            if args.allow_external:
                command.append("--allow-external")
            if getattr(args, "model_tier", None):
                command.extend(["--model-tier", args.model_tier])
            if args.cross_full:
                command.append("--cross-full")
            if args.max_llm_calls:
                command.extend(["--max-llm-calls", str(args.max_llm_calls)])
            commands.append({"id": paper["id"], "orchestrator": orchestrator,
                             "root": str(root), "pdf": paper["pdf"], "command": command})
    return commands


def dialogue_stats(path):
    if not path.is_file():
        return None
    data = read_json(path)
    return {
        "challenges": len(data["challenges"]), "responses": len(data["responses"]),
        "stance": dict(Counter(row["stance"] for row in data["challenges"])),
        "actions": dict(Counter(row["action"] for row in data["responses"] if row["action"])),
        "rejections": dict(Counter(row["rejected"] for field in ("challenges", "responses")
                                  for row in data[field] if row["rejected"])),
        "final": dict(Counter(row["status"] for row in data["final"].values())),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--backend", choices=("ollama", "claude", "codex", "cross"), default="ollama")
    parser.add_argument("--mode", choices=("fast", "balanced", "precise"), default="balanced")
    parser.add_argument("--allow-external", action="store_true")
    parser.add_argument("--cross-full", action="store_true")
    parser.add_argument("--max-llm-calls", type=int, default=0)
    parser.add_argument("--only", choices=MODES, help="Run just one orchestrator (the graph run already "
                        "contains the pre-graph reviewer findings in its cache, so a paired "
                        "before/after comparison needs no separate pipeline run).")
    parser.add_argument("--no-arbiter", action="store_true", help="그래프의 총괄 중재를 끕니다.")
    parser.add_argument("--model-tier", choices=("tiered", "uniform"), default=None,
                        help="CLI의 --model-tier를 그대로 전달합니다. 생략하면 CLI 기본(tiered). "
                             "재생(arbiter_replay)과 같은 값을 써야 같은 등급끼리 비교됩니다.")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--dry-run", action="store_true", help="Print commands without running models (default).")
    action.add_argument("--run", action="store_true", help="Run the planned model calls.")
    args = parser.parse_args()
    args.output = args.output.resolve()
    if args.max_llm_calls < 0 or (args.cross_full and (args.backend, args.mode) != ("cross", "precise")):
        parser.error("호출 상한과 cross_full 옵션을 확인하세요.")
    try:
        papers = load_papers(args.manifest.resolve())
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    commands = plan(papers, args)
    if not args.run:
        print(json.dumps(commands, ensure_ascii=False, indent=2))
        return 0
    if args.backend != "ollama" and not args.allow_external:
        parser.error("외부 모델을 실행하려면 --allow-external 동의가 필요합니다.")

    from media_review.graph.runtime import available

    if not available():
        parser.error("LangGraph를 사용할 수 없습니다. Python 환경을 확인하세요.")
    hashes = {}
    for paper in papers:
        pdf = Path(paper["pdf"])
        hashes[paper["id"]] = hashlib.sha256(pdf.read_bytes()).hexdigest()[:16]
        if "answer_key" in paper:
            key = read_json(paper["answer_key"])
            if not key["injections"]:
                parser.error("%s: 주입된 오류가 없습니다." % paper["id"])
    args.output.mkdir(parents=True, exist_ok=False)
    summary = {"papers": papers, "runs": []}
    for entry in commands:
        started = monotonic()
        status = subprocess.run(entry["command"], cwd=REPO, check=False).returncode
        directory = Path(entry["root"]) / hashes[entry["id"]] / (args.mode + "-" + args.backend)
        result = directory / "result.json"
        meta = read_json(result)["meta"] if result.is_file() else {}
        summary["runs"].append({
            **entry, "exit_code": status, "wall_seconds": round(monotonic() - started, 3),
            "result": str(result) if result.is_file() else None,
            "seconds": meta.get("duration_s"), "llm_calls": meta.get("llm_calls"),
            "dialogue": dialogue_stats(directory / "dialogue.json"),
            "skipped": (read_json(directory / "run_state.json").get("skipped_stages", [])
                        if (directory / "run_state.json").exists() else []),
        })
        (args.output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return int(any(row["exit_code"] or not row["result"] for row in summary["runs"]))


if __name__ == "__main__":
    raise SystemExit(main())
