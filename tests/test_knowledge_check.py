"""Knowledge file checker: fake files in a temp folder; real files are only read."""
import json

from tools import knowledge_check as kc


def write(folder, name, rows, key="items"):
    (folder / name).write_text(json.dumps({key: rows}, ensure_ascii=False), encoding="utf-8")


def term(i="T1", **extra):
    return {"id": i, "en": "validity", "ko": "타당도", "source_url": "https://example.org/a",
            "verification": "editorial-convention", "accessed": "2026-10-22", **extra}


def messages(tmp_path, name="terminology_ko_en.json"):
    report = kc.run(tmp_path, only=name)[0]
    return [p["message"] for p in report["problems"]], report


def test_clean_file_has_no_problems(tmp_path):
    write(tmp_path, "terminology_ko_en.json", [term("T1"), term("T2")])
    found, report = messages(tmp_path)
    assert found == [] and report["items"] == 2 and kc.main(["--only", "terminology_ko_en.json"], tmp_path) == 0


def test_duplicate_id_empty_field_http_and_bad_enum_are_errors(tmp_path):
    write(tmp_path, "terminology_ko_en.json", [
        term("T1"), term("T1"), term("T3", ko="  "), term("T4", source_url="http://example.org"),
        term("T5", verification="guess")])
    found, _ = messages(tmp_path)
    text = " | ".join(found)
    assert "중복" in text and "'ko' 비어" in text and "https 주소가 아님" in text and "허용 목록 밖" in text
    assert kc.main(["--only", "terminology_ko_en.json"], tmp_path) == 1


def test_long_field_and_bad_date_are_warnings_only(tmp_path):
    write(tmp_path, "terminology_ko_en.json", [term("T1", text="가" * 2001, accessed="어제")])
    report = kc.run(tmp_path)[0]
    assert {p["level"] for p in report["problems"]} == {"경고"}
    assert kc.main([], tmp_path) == 0


def test_unknown_file_warns_instead_of_being_skipped_silently(tmp_path):
    write(tmp_path, "new_knowledge.json", [{"id": "N1"}])
    report = kc.run(tmp_path)[0]
    assert report["problems"][0]["level"] == "경고" and "스키마" in report["problems"][0]["message"]


def test_unreadable_json_is_an_error(tmp_path):
    (tmp_path / "terminology_ko_en.json").write_text("{broken", encoding="utf-8")
    assert kc.run(tmp_path)[0]["problems"][0]["level"] == "오류"


def test_json_output_shape(tmp_path, capsys):
    write(tmp_path, "terminology_ko_en.json", [term("T1")])
    kc.main(["--json"], tmp_path)
    data = json.loads(capsys.readouterr().out)
    assert data[0]["file"] == "terminology_ko_en.json" and data[0]["errors"] == 0 and data[0]["warnings"] == 0


def test_real_knowledge_files_are_checked_without_exceptions_and_unchanged():
    before = {p: p.read_bytes() for p in kc.KNOWLEDGE.glob("*.json")}
    reports = kc.run()
    assert len(reports) == len(before)
    assert all(p.read_bytes() == data for p, data in before.items())
