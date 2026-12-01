"""Prepare hand-written search evaluation queries using local profile files."""

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from . import core


TITLE_COPY_THRESHOLD = 0.8
_WORD = re.compile(r"[0-9a-z가-힣]+", re.IGNORECASE)


@dataclass(frozen=True)
class Profile:
    key: str
    title: str
    reference: str
    title_tokens: frozenset


def _read_list(path):
    try:
        rows = json.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path} 파일을 UTF-8 JSON으로 읽을 수 없습니다.") from exc
    if not isinstance(rows, list):
        raise ValueError(f"{path}의 최상위 값은 JSON 배열이어야 합니다.")
    return rows


def _tokens(text):
    return frozenset(_WORD.findall(text.casefold()))


def _profiles(path):
    aliases = {}
    for number, row in enumerate(_read_list(path), 1):
        title = row.get("title") if isinstance(row, dict) else None
        if not isinstance(title, str) or not title.strip():
            raise ValueError(f"프로필 {number}행의 제목이 비어 있거나 문자열이 아닙니다.")
        title = title.strip()
        if title.casefold().startswith("example"):
            continue
        year, doi = row.get("year"), row.get("doi")
        if year is not None and (type(year) is not int or not 1800 <= year <= 2200):
            raise ValueError(f"프로필 {number}행의 연도가 올바르지 않습니다.")
        if doi is not None and not isinstance(doi, str):
            raise ValueError(f"프로필 {number}행의 DOI가 문자열이 아닙니다.")
        doi = (doi or "").strip()
        if doi and not core.normalize_doi(doi):
            raise ValueError(f"프로필 {number}행의 DOI 형식이 올바르지 않습니다.")
        # The evaluator accepts either the DOI or title/year for the same paper.
        keys = core.hit_keys(argparse.Namespace(title=title, year=year, doi=doi))
        reference = doi or f"{title}|{year or ''}"
        profile = Profile(keys[0], title, reference, _tokens(title))
        for key in keys:
            if key in aliases:
                raise ValueError(f"프로필 {number}행의 논문 식별자가 중복됩니다 ({key}).")
            aliases[key] = profile
    return aliases


def _skeleton(profiles, per_paper):
    return [
        {"id": f"q-{number:03d}", "query": "", "relevant": [profile.reference],
         "note": f"TODO: {profile.title} 에 대한 질의를 쓰세요"}
        for number, profile in enumerate(
            (profile for profile in profiles for _ in range(per_paper)), 1
        )
    ]


def _check(rows, aliases):
    errors, warnings, papers_by_row = [], [], []
    counts = dict.fromkeys(aliases.values(), 0)
    seen_ids, seen_queries = set(), {}
    if not rows:
        errors.append("질의 파일에 질의가 없습니다.")
    for number, row in enumerate(rows, 1):
        where = f"{number}행"
        papers = set()
        papers_by_row.append(papers)
        if not isinstance(row, dict):
            errors.append(f"{where}은 JSON 객체여야 합니다.")
            continue

        query_id = row.get("id")
        if not isinstance(query_id, str) or not query_id.strip():
            errors.append(f"{where}의 ID가 비어 있거나 문자열이 아닙니다.")
        elif query_id.strip() in seen_ids:
            errors.append(f"{where}의 ID가 중복됩니다 ({query_id}).")
        else:
            seen_ids.add(query_id.strip())
        note = row.get("note", "")
        if not isinstance(note, str):
            errors.append(f"{where}의 note는 문자열이어야 합니다.")
        elif "TODO" in note.upper():
            errors.append(f"{where}의 note에 TODO가 남아 있습니다.")

        references = row.get("relevant")
        if not isinstance(references, list) or not references:
            errors.append(f"{where}의 relevant에는 정답 논문이 한 편 이상 있어야 합니다.")
        else:
            for reference in references:
                if not isinstance(reference, str) or not reference.strip():
                    errors.append(f"{where}의 relevant에 비어 있거나 문자열이 아닌 항목이 있습니다.")
                    continue
                profile = aliases.get(core.normalize_relevant(reference))
                if profile is None:
                    errors.append(f"{where}의 정답 논문을 프로필에서 찾을 수 없습니다 ({reference}).")
                else:
                    papers.add(profile)
        for profile in papers:
            counts[profile] += 1

        query = row.get("query")
        if not isinstance(query, str) or not query.strip():
            errors.append(f"{where}의 질의가 비어 있거나 문자열이 아닙니다.")
            continue
        duplicate_key = " ".join(query.casefold().split())
        if duplicate_key in seen_queries:
            warnings.append(f"{where}의 질의 문자열이 {seen_queries[duplicate_key]}행과 중복됩니다.")
        else:
            seen_queries[duplicate_key] = number
        query_tokens = _tokens(query)
        for profile in sorted(papers, key=lambda item: item.key):
            title = profile.title_tokens
            if title and len(title & query_tokens) / len(title) >= TITLE_COPY_THRESHOLD:
                warnings.append(
                    f"{where}은 제목을 베낀 질의입니다 ({profile.title}). 검색이 쉬워져 과대평가됩니다."
                )
    if counts and min(counts.values()) != max(counts.values()):
        distribution = Counter(counts.values())
        summary = ", ".join(f"{count}개인 논문 {total}편" for count, total in sorted(distribution.items()))
        warnings.append(f"논문당 질의 수에 편차가 있습니다 ({summary}).")
    return errors, warnings, papers_by_row


def _holdout(key, seed, ratio):
    payload = json.dumps([seed, key], ensure_ascii=True, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("ascii")).digest()
    numerator, denominator = ratio.as_integer_ratio()
    return int.from_bytes(digest, "big") * denominator < numerator * (1 << (len(digest) * 8))


def _split(rows, papers_by_row, seed, ratio):
    dev, holdout, errors = [], [], []
    for row, papers in zip(rows, papers_by_row):
        sides = {_holdout(paper.key, seed, ratio) for paper in papers}
        if len(sides) != 1:
            errors.append(
                f"질의 {row['id']}의 정답 논문이 양쪽에 배정됩니다. "
                "같은 쪽에 속하는 정답만 포함하도록 질의를 나누거나 시드를 바꾸세요."
            )
            continue
        (holdout if True in sides else dev).append(row)
    return dev, holdout, errors


def _write_files(outputs, inputs):
    destinations = [path.resolve() for path, _ in outputs]
    sources = {path.resolve() for path in inputs}
    if len(set(destinations)) != len(destinations) or sources.intersection(destinations):
        raise ValueError("출력 경로는 서로 달라야 하며 입력 경로와 겹칠 수 없습니다.")
    if any(path.is_dir() for path in destinations):
        raise ValueError("출력 경로는 디렉터리가 아닌 파일이어야 합니다.")
    with ExitStack() as stack:
        staged = []
        for (path, rows), destination in zip(outputs, destinations):
            scratch = Path(stack.enter_context(TemporaryDirectory(dir=destination.parent)))
            temp_file = scratch / "queries.json"
            temp_file.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            staged.append((temp_file, path))
        for temp_file, path in staged:
            temp_file.replace(path)


def _report(label, messages):
    for message in messages:
        print(f"{label}: {message}", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m tools.retrieval_eval.queries_tool")
    commands = parser.add_subparsers(dest="command", required=True)
    skeleton = commands.add_parser("skeleton", help="프로필마다 빈 질의 틀 만들기")
    skeleton.add_argument("profiles", type=Path)
    skeleton.add_argument("--out", required=True, type=Path)
    skeleton.add_argument("--per-paper", type=int, default=2)
    check = commands.add_parser("check", help="작성한 질의 점검")
    split = commands.add_parser("split", help="논문 단위로 개발용과 홀드아웃 분리")
    for command in (check, split):
        command.add_argument("queries", type=Path)
        command.add_argument("--profiles", required=True, type=Path)
    split.add_argument("--dev", required=True, type=Path)
    split.add_argument("--holdout", required=True, type=Path)
    split.add_argument("--holdout-ratio", type=float, default=0.5)
    split.add_argument("--seed", default="0")

    args = parser.parse_args(argv)
    try:
        aliases = _profiles(args.profiles)
        if args.command == "skeleton":
            if args.per_paper < 1:
                raise ValueError("--per-paper는 1 이상이어야 합니다.")
            rows = _skeleton(dict.fromkeys(aliases.values()), args.per_paper)
            _write_files([(args.out, rows)], [args.profiles])
            print(f"빈 질의 {len(rows)}개를 만들었습니다.")
            return 0

        rows = _read_list(args.queries)
        errors, warnings, papers_by_row = _check(rows, aliases)
        _report("경고", warnings)
        if errors:
            _report("오류", errors)
            return 1
        if args.command == "check":
            print(f"질의 {len(rows)}개를 점검했습니다.")
            return 0
        if not 0 < args.holdout_ratio < 1:
            raise ValueError("--holdout-ratio는 0보다 크고 1보다 작아야 합니다.")

        dev, holdout, errors = _split(rows, papers_by_row, args.seed, args.holdout_ratio)
        if len(holdout) < core.SMALL_SAMPLE:
            _report("경고", [f"홀드아웃이 작아 효과를 주장할 수 없음 ({len(holdout)}개, 기준 {core.SMALL_SAMPLE}개)."])
        if not errors and (not dev or not holdout):
            errors.append("한쪽 질의 세트가 비어 있습니다. 시드나 홀드아웃 비율을 바꾸거나 논문을 추가하세요.")
        if errors:
            _report("오류", errors)
            return 1
        _write_files([(args.dev, dev), (args.holdout, holdout)], [args.queries, args.profiles])
        print(f"개발용 {len(dev)}개, 홀드아웃 {len(holdout)}개를 저장했습니다.")
        return 0
    except (OSError, ValueError) as exc:
        _report("오류", [str(exc)])
        return 1


if __name__ == "__main__":
    sys.exit(main())
