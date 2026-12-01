import argparse
import json
from pathlib import Path

from .evaluation import evaluate_review


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate a generated review")
    parser.add_argument("run_dir")
    parser.add_argument("--expert-reference")
    parser.add_argument("--output")
    args = parser.parse_args()
    run_dir = Path(args.run_dir).resolve()
    result = evaluate_review(
        run_dir / "final_review.md",
        run_dir / "manifest.json",
        Path(args.expert_reference).resolve() if args.expert_reference else None,
    )
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        Path(args.output).resolve().write_text(rendered, encoding="utf-8")
    print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
