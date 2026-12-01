import argparse
import json
import sys
from pathlib import Path

from media_review.literature import LiteratureStore

from . import core


def _ks(text: str):
    return [int(part) for part in text.split(",") if part.strip()]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.retrieval_eval")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="질의 세트로 검색 지표 측정")
    run.add_argument("--library", required=True)
    run.add_argument("--queries", required=True)
    run.add_argument("--mode", choices=["keyword", "hybrid"], default="keyword")
    run.add_argument("--k", default=",".join(map(str, core.DEFAULT_K)))
    run.add_argument("--embedder", default="", help="hybrid용 ollama[:모델명] 또는 module:factory")
    run.add_argument("--out", default="")
    cmp_ = sub.add_parser("compare", help="두 실행 결과 비교")
    cmp_.add_argument("a")
    cmp_.add_argument("b")
    args = parser.parse_args(argv)

    if args.command == "run":
        queries = core.load_queries(Path(args.queries))
        embedder = core.load_embedder(args.embedder) if args.embedder else None
        embedder_info = args.embedder or None
        if args.embedder.partition(":")[0] == "ollama":
            embedder_info = {"kind": "ollama", "model": embedder.model, "host": embedder.host}
        result = core.run_evaluation(
            LiteratureStore(Path(args.library)), queries, args.mode, _ks(args.k),
            embedder, library=str(args.library), embedder_info=embedder_info,
        )
        for warning in result["warnings"]:
            print("경고:", warning, file=sys.stderr)
        if result["fallback_reason"]:
            print("알림:", result["fallback_reason"], file=sys.stderr)
        if args.out:
            Path(args.out).write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        for name, value in result["summary"].items():
            print("%-12s %.3f" % (name, value))
        return 0
    a = json.loads(Path(args.a).read_text(encoding="utf-8"))
    b = json.loads(Path(args.b).read_text(encoding="utf-8"))
    print(core.format_comparison(core.compare_runs(a, b)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
