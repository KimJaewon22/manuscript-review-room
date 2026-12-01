"""사람이 확인한 저널 후보를 오프라인에서 검증하고 추가한다.

후보 JSON은 배열이다. 필수 필드는 journal_id(소문자 영문과 하이픈),
name, publisher, issn, kci_status, kci_page(KCI 상세 HTTPS 주소),
fields(분야 ID 배열), fields_basis(분야 배정 근거)다.
선택 필드는 kci_status_since, kci_recertification_year, homepage_url,
submission_url, rules_url, scope, scope_source_url, source_note다.
scope와 scope_source_url은 함께 입력한다. unverified는 자동 계산한다.
--checked-at의 기본값은 오늘이며 --write를 주면 검증 후 파일을 교체한다.
"""

import argparse
import json
import os
import sys
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

from .journal_catalog_check import ROOT, URL_FIELDS, validate


ERRORS = {
    "invalid journal_id": "journal_id 형식이 잘못됐습니다.",
    "invalid fields": "fields에 허용된 분야 ID를 입력해야 합니다.",
    "invalid ISSN": "ISSN 형식이 잘못됐습니다.",
    "invalid kci_status": "kci_status 값이 잘못됐습니다.",
    "checked_at is expired or future-dated": "checked_at이 만료됐거나 미래입니다.",
    "invalid checked_at": "checked_at은 YYYY-MM-DD 형식이어야 합니다.",
    "scope must be a string": "scope는 문자열이어야 합니다.",
    "scope and scope_source_url must be supplied together": "scope와 scope_source_url을 함께 입력해야 합니다.",
    "source_url must be HTTPS": "kci_page에는 HTTPS 주소를 입력해야 합니다.",
}


def _reason(error):
    detail = error.split(": ", 1)[-1]
    if detail.startswith("missing "):
        return detail[8:] + " 필드가 필요합니다."
    if detail.endswith(" must be null or an HTTPS URL"):
        return detail.split()[0] + "에는 HTTPS 주소 또는 null을 입력해야 합니다."
    return ERRORS.get(detail, "카탈로그 규칙에 맞지 않습니다 (" + detail + ").")


def _convert(candidate, checked):
    scope = candidate.get("scope", "")
    constraints = {key: candidate.get(key) for key in (
        "issn", "fields", "fields_basis", "kci_status", *URL_FIELDS,
    )}
    for key in ("kci_status_since", "kci_recertification_year"):
        if key in candidate:
            constraints[key] = candidate[key]
    constraints["source_note"] = candidate.get(
        "source_note", "등재 이력·ISSN·발행기관은 KCI 상세 페이지에서 확인."
    )
    constraints["unverified"] = [
        key for key in URL_FIELDS if key != "scope_source_url" and not constraints[key]
    ]
    if not isinstance(scope, str) or not scope.strip():
        constraints["unverified"].append("scope")
    return {
        "journal_id": candidate.get("journal_id"), "name": candidate.get("name"),
        "publisher": candidate.get("publisher"), "scope": scope,
        "indexing": ["KCI"], "metrics": {}, "constraints": constraints,
        "recent_articles": [], "source_url": candidate.get("kci_page"), "checked_at": checked,
    }


def _identity(row):
    return (("journal_id", row.get("journal_id")),
            ("ISSN", row["constraints"].get("issn")),
            ("kci_page", row.get("source_url")))


def _prepare(candidates, existing, checked, today):
    seen = {pair: f"기존 저널 {row['journal_id']}"
            for row in existing for pair in _identity(row) if pair[1]}
    rows, errors = [], []
    for number, candidate in enumerate(candidates, 1):
        label = f"후보 {number}행"
        if not isinstance(candidate, dict):
            errors.append(f"{label}: JSON 객체여야 합니다.")
            continue
        row = _convert(candidate, checked)
        jid, name = row["journal_id"], row["name"]
        if (isinstance(jid, str) and jid.startswith("example-")
                or isinstance(name, str) and name.startswith("EXAMPLE - DELETE")):
            errors.append(f"{label}: EXAMPLE 예시 행은 추가할 수 없습니다.")
            continue
        issues, _ = validate({"journals": [row]}, today)
        errors.extend(f"{label}: {_reason(issue)}" for issue in issues)
        for field, value in _identity(row):
            if isinstance(value, str) and value:
                previous = seen.setdefault((field, value), label)
                if previous != label:
                    errors.append(f"{label}: {field} 중복 ({previous})")
        rows.append(row)
    return rows, errors


def _append(source, rows):
    # Scan top-level keys using JSON's own decoder, preserving all original text.
    decoder = json.JSONDecoder()
    cursor = len(source) - len(source.lstrip()) + 1
    while True:
        cursor += len(source[cursor:]) - len(source[cursor:].lstrip())
        key, cursor = decoder.raw_decode(source, cursor)
        cursor = source.index(":", cursor) + 1
        cursor += len(source[cursor:]) - len(source[cursor:].lstrip())
        value, end = decoder.raw_decode(source, cursor)
        if key == "journals":
            break
        cursor = source.index(",", end) + 1
    insert = len(source[:end - 1].rstrip())
    newline = "\r\n" if "\r\n" in source else "\n"
    payload = ("," + newline).join(
        newline.join("    " + line for line in json.dumps(row, ensure_ascii=False, indent=2).split("\n"))
        for row in rows
    )
    separator = "," if value else ""
    closing = newline if not value and insert == end - 1 else ""
    return source[:insert] + separator + newline + payload + closing + source[insert:]


def _write(catalog, original, updated, expected, today):
    temporary = None
    try:
        with NamedTemporaryFile(dir=catalog.parent, prefix=".catalog-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(updated)
            handle.flush()
            os.fsync(handle.fileno())
        saved = json.loads(temporary.read_bytes())
        if saved != expected or validate(saved, today)[0]:
            raise ValueError("임시 카탈로그 검증에 실패했습니다.")
        if catalog.read_bytes() != original:
            raise ValueError("검증 중 카탈로그가 변경됐습니다.")
        os.replace(temporary, catalog)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv=None):
    today = date.today()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidates", type=Path)
    parser.add_argument("--catalog", type=Path, default=ROOT / "journal_catalog.json")
    parser.add_argument("--checked-at", default=today.isoformat())
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    try:
        original = args.catalog.read_bytes()
        source = original.decode("utf-8-sig")
        data = json.loads(source)
        candidates = json.loads(args.candidates.read_bytes())
        if not isinstance(candidates, list):
            raise ValueError("후보 JSON은 배열이어야 합니다.")
        errors, _ = validate(data, today)
        if errors and not (isinstance(data, dict) and data.get("journals") == []):
            for error in errors:
                print("기존 카탈로그 오류", error.split(": ", 1)[0], _reason(error), file=sys.stderr)
            return 1
        rows, errors = _prepare(candidates, data["journals"], args.checked_at, today)
        if errors:
            for error in errors:
                print(error, file=sys.stderr)
            return 1
        combined = {**data, "journals": data["journals"] + rows}
        errors, _ = validate(combined, today)
        if errors:
            for error in errors:
                print(_reason(error), file=sys.stderr)
            return 1
        if args.write and rows:
            encoding = "utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
            _write(args.catalog, original, _append(source, rows).encode(encoding), combined, today)
        print(f"{'추가 완료' if args.write else '추가될'} {len(rows)}건")
        for row in rows:
            missing = ", ".join(row["constraints"]["unverified"]) or "없음"
            print(f"{row['journal_id']} unverified: {missing}")
    except (OSError, ValueError) as exc:
        print(f"카탈로그 처리 실패: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
