"""Read-only check of media_review/knowledge/*.json: ids, empty fields, https sources, enums.

    python tools/knowledge_check.py [--only <file.json>] [--json]

Reports only; never edits a file and never opens a URL. Exit 1 when any error is found.
"""
import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
KNOWLEDGE = ROOT / "media_review" / "knowledge"
LONG_FIELD = 2000
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
SEVERITY_KO = {"중요", "치명적", "선택"}   # 중요, 치명적, 선택

# file -> sections; section = (key, id_field, required text fields, url fields, enum fields)
SCHEMAS = {
    "article_type_checklists.json": [("items", "id", ("text", "article_type"), ("source_url",),
                                      {"verification": {"paraphrase-of-literature"}})],
    "concern_checklist.json": [("types", "type", ("label_ko", "definition"), (), {})],
    "journal_profiles.json": [("items", "id", ("name", "text", "journal_id"), ("source_url",),
                               {"status": {"ok", "titles_only", "unavailable"}})],
    "journal_requirements.json": [("items", "id", ("name", "text", "journal_id"), ("source_url",),
                                   {"verification": {"fetched"}})],
    "measurement_scales.json": [("items", "id", ("name_en", "name_ko", "text"), (), {})],
    "method_pitfalls.json": [("items", "id", ("design", "pitfall", "how_to_detect", "fix"), ("source_url",),
                              {"severity_hint": SEVERITY_KO})],
    "reporting_standards.json": [("items", "id", ("text", "category"), ("source_url",),
                                  {"verification": {"paraphrase-of-literature", "fetched", "landing-page"}})],
    "review_criteria_ko.json": [("journals", "journal_id", ("name",), ("source_url",), {}),
                                ("items", "id", ("journal_id", "kind", "text"), ("source_url",), {}),
                                ("common_criteria", "id", ("text",), ("source_url",), {})],
    "review_exemplars.json": [("items", "id", ("critique", "suggested_fix", "design", "category"), ("source_url",),
                               {"verification": {"fetched"}, "severity": {"major", "minor"},
                                "license": {"CC BY 4.0"}})],
    "terminology_ko_en.json": [("items", "id", ("en", "ko"), ("source_url",),
                                {"verification": {"editorial-convention"}})],
}


def https(value):
    if not isinstance(value, str) or any(char.isspace() for char in value):
        return False
    try:
        url = urlsplit(value)
        return url.scheme == "https" and bool(url.hostname) and url.username is None
    except ValueError:
        return False


def empty(value):
    return value is None or (isinstance(value, str) and not value.strip()) or value == [] or value == {}


def check_section(rows, key, id_field, required, urls, enums):
    out = []

    def add(level, row_id, message):
        out.append({"level": level, "section": key, "id": row_id, "message": message})
    if not isinstance(rows, list):
        add("오류", "-", "'%s'가 목록이 아님" % key)
        return 0, out
    seen = set()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            add("오류", "#%d" % index, "항목이 객체가 아님")
            continue
        row_id = row.get(id_field)
        label = row_id if isinstance(row_id, str) and row_id.strip() else "#%d" % index
        if not isinstance(row_id, str) or not row_id.strip():
            add("오류", label, "%s 없음" % id_field)
        elif row_id in seen:
            add("오류", label, "%s 중복" % id_field)
        else:
            seen.add(row_id)
        for field in required:
            if empty(row.get(field)):
                add("오류", label, "필수 필드 '%s' 비어 있음" % field)
        for field in urls:
            if field not in row:
                continue
            if empty(row[field]):
                add("오류", label, "%s 비어 있음" % field)
            elif not https(row[field]):
                add("오류", label, "%s가 https 주소가 아님: %s" % (field, row[field]))
        for value in row.get("source_urls") or []:
            if not https(value):
                add("오류", label, "source_urls에 https 아닌 주소: %s" % value)
        for field, allowed in enums.items():
            if field in row and row[field] not in allowed:
                add("오류", label, "%s 값 '%s'은 허용 목록 밖" % (field, row[field]))
        if "accessed" in row and not (isinstance(row["accessed"], str) and DATE.fullmatch(row["accessed"])):
            add("경고", label, "accessed 날짜 형식이 YYYY-MM-DD가 아님")
        for field, value in row.items():
            if isinstance(value, str) and len(value) > LONG_FIELD:
                add("경고", label, "'%s'가 %d자로 너무 김" % (field, len(value)))
    return len(rows), out


def check_file(path):
    name = Path(path).name

    def single(level, message, items=0):
        return {"file": name, "items": items,
                "problems": [{"level": level, "section": "-", "id": "-", "message": message}]}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return single("오류", "읽을 수 없음: %s" % type(exc).__name__)
    schema = SCHEMAS.get(name)
    if schema is None:
        return single("경고", "스키마가 정의되지 않은 파일(점검 생략)")
    if not isinstance(data, dict):
        return single("오류", "최상위가 객체가 아님")
    total, problems = 0, []
    for key, id_field, required, urls, enums in schema:
        count, found = check_section(data.get(key), key, id_field, required, urls, enums)
        total += count
        problems.extend(found)
    return {"file": name, "items": total, "problems": problems}


def run(directory=KNOWLEDGE, only=None):
    paths = sorted(Path(directory).glob("*.json"))
    if only:
        paths = [path for path in paths if path.name == only]
    return [check_file(path) for path in paths]


def counts(report):
    return (sum(p["level"] == "오류" for p in report["problems"]),
            sum(p["level"] == "경고" for p in report["problems"]))


def render(reports):
    lines = ["| 파일 | 항목 | 오류 | 경고 |", "|---|---:|---:|---:|"]
    for report in reports:
        errors, warnings = counts(report)
        lines.append("| %s | %d | %d | %d |" % (report["file"], report["items"], errors, warnings))
    for report in reports:
        for problem in report["problems"]:
            lines.append("[%s] %s %s/%s: %s" % (problem["level"], report["file"], problem["section"],
                                                problem["id"], problem["message"]))
    return "\n".join(lines)


def main(argv=None, directory=KNOWLEDGE):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    reports = run(directory, args.only)
    if args.json:
        payload = [{**report, "errors": counts(report)[0], "warnings": counts(report)[1]} for report in reports]
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(render(reports) + "\n")
    return 1 if any(counts(report)[0] for report in reports) else 0


if __name__ == "__main__":
    raise SystemExit(main())
