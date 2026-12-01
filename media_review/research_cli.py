"""Preview and, with explicit confirmation, perform a bibliography search."""
import argparse
import json
import sys
from pathlib import Path

from . import research_search as search
from .config import ReviewConfig


def _cell(value):
    return str(value if value is not None else "").replace("\\", "\\\\").replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query")
    parser.add_argument("--backend", choices=("ollama", "claude", "codex", "cross"), default="ollama")
    parser.add_argument("--allow-external", action="store_true")
    parser.add_argument("--confirm-send", action="store_true", help="미리보기 후 전송 확인을 입력합니다.")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    config = ReviewConfig(backend=args.backend, allow_external=args.allow_external)
    try:
        query = search.validate_search(config, args.query)
        backend = search.llm.create_backend(config)
        queries = search.expand_queries(config, backend, query)
        print("목적지 " + ", ".join(search.HOSTS))
        print("검색어 " + json.dumps(queries, ensure_ascii=False))
        if not args.confirm_send:
            return 0
        try:
            confirmed = input("이 검색어를 전송하려면 yes를 입력하세요. ").strip().lower() == "yes"
        except EOFError:
            confirmed = False
        if not confirmed:
            return 0
        papers, warnings = search.fetch_papers(config, queries, confirmed=True)
        for warning in warnings:
            print(warning, file=sys.stderr)
        ranked = search.rank_papers(config, backend, query, papers)
        print("외부 자료(미검증)")
        print("| 번호 | 제목 | 연도 | 학술지 | DOI | 요약(미검증) |")
        print("| --- | --- | --- | --- | --- | --- |")
        for index, (paper, summary) in enumerate(ranked, 1):
            cells = (index, paper["title"], paper["year"], paper["journal"], paper["doi"], summary)
            print("| " + " | ".join(_cell(value) for value in cells) + " |")
        if args.out:
            args.out.write_text(json.dumps(search.export_profiles(ranked), ensure_ascii=False,
                                           indent=2) + "\n", encoding="utf-8")
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"자료 찾기 실패: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
