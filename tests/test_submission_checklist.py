import json

import pytest

from media_review.config import ReviewConfig
from media_review.models import Paper
from media_review.result import write_result
from media_review.submission_checklist import build_submission_checklist, render_submission_checklist


def paper(text, extra=None):
    return Paper("a" * 16, "synthetic.pdf", 2, page_texts={1: text, 2: extra or "참고문헌\nKim (2020). Title."})


def category(result, name):
    return next(r for r in result["items"] if r["category"] == name)


@pytest.mark.parametrize("journal", ["kjjcs", "kjbts", "media-society", "kjci", "kja", "kjapr", "advertising-research", "kjbtr"])
def test_all_journals_are_deterministic_and_sourced(journal):
    from media_review.knowledge import load_knowledge
    p = paper("국문 초록\n연구 내용을 제시한다.\n핵심어: 뉴스, 신뢰, 미디어\n서론\n본문")
    first = build_submission_checklist(p, journal)
    assert first == build_submission_checklist(p, journal)
    rules = next(j for j in load_knowledge("journal_requirements") if j["journal_id"] == journal)
    originals = {r["id"]: r["text"] for r in rules["items"]}
    assert first["items"]
    for row in first["items"]:
        assert row["rule"] == originals[row["rule_id"]]
        assert row["source_url"] == rules["source_url"]
        assert row["status"] in {"pass", "check", "fail"}
        assert row["pages"] and row["measured"]
        assert all("[p.%d]" % p in row["evidence"] for p in row["pages"])


def test_unknown_unselected_and_no_page_evidence():
    assert build_submission_checklist(paper("text"), None) is None
    assert render_submission_checklist(None) == ""
    unknown = build_submission_checklist(paper("text"), "not-a-journal")
    assert unknown["items"] == [] and unknown["status"] == "check"
    assert "지식 데이터" in render_submission_checklist(unknown)
    p = Paper("id", "synthetic.pdf", 2)
    assert build_submission_checklist(p, "kja")["items"] == []


@pytest.mark.parametrize("count,expected", [(1, "fail"), (3, "pass"), (5, "pass"), (6, "fail")])
def test_keyword_bounds_come_from_rule(count, expected):
    p = paper("초록\n국문 내용\n핵심어: " + ", ".join("용어%d" % i for i in range(count)) + "\n서론\n본문")
    row = category(build_submission_checklist(p, "kja"), "keywords_0")
    assert row["status"] == expected and row["measured"]["count"] == count
    assert row["pages"] == [1]


@pytest.mark.parametrize("count,expected", [(150, "pass"), (151, "fail")])
def test_explicit_abstract_limit_and_measured_words(count, expected):
    p = paper("국문 초록\n" + " ".join(["국문"] * count) + "\n핵심어: 하나, 둘, 셋\n서론\n본문")
    row = category(build_submission_checklist(p, "광고학연구"), "abstract_ko")
    assert row["status"] == expected
    assert row["measured"]["words"] == count
    assert row["pages"] == [1]


def test_approximate_limits_not_invented_and_missing_detection_not_fail():
    p = paper("서론\n본문 내용\n논의\n내용")
    kjjcs = build_submission_checklist(p, "kjjcs")
    assert category(kjjcs, "length")["status"] == "check"
    assert "최대 분량이 없다" in category(kjjcs, "length")["rule"]
    assert category(kjjcs, "abstract_ko")["status"] == "check"
    kjci = build_submission_checklist(p, "kjci")
    assert category(kjci, "abstract_en")["status"] == "check"
    assert not category(kjci, "abstract_en")["measured"]["detected"]
    assert category(kjci, "abstract_en")["pages"] == [1, 2]  # searched scope


def test_english_abstract_measurement_and_no_language_certification():
    p = paper("Abstract\nThese are four words.\nKeywords: one; two; three\nIntroduction\nBody")
    row = category(build_submission_checklist(p, "media-society"), "abstract_en")
    assert row["measured"]["words"] == 4
    assert row["measured"]["latin_characters"] > 0
    assert row["status"] == "check"


def test_style_sections_and_identity_signals_are_hints_only():
    p = paper("국문 초록\n내용\n핵심어: a, b, c\n서론\nKim (2020) body.\n교신저자 author@example.org")
    kjapr = build_submission_checklist(p, "kjapr")
    assert category(kjapr, "reference_style")["measured"]["author_year_signals"] == 2
    assert category(kjapr, "required_sections")["status"] == "check"
    anon = category(kjapr, "anonymization")
    assert anon["status"] == "check" and anon["pages"] == [1]
    assert anon["measured"]["metadata_checked"] is False


def test_result_persists_and_appends_checklist_without_llm_calls(tmp_path, monkeypatch):
    # Fail immediately if result assembly attempts a backend/model call.
    monkeypatch.setattr("media_review.llm.create_backend", lambda *a, **k: pytest.fail("model call"))
    monkeypatch.setattr("media_review.result.LiteratureStore.version", lambda self: "fixture")
    p = paper("국문 초록\n내용\n핵심어: a, b, c\n서론\n본문")
    final = tmp_path / "final_review.md"
    final.write_text("# 검토 보고서\n\n의견 [p.1]", encoding="utf-8")
    config = ReviewConfig(target_journal="kja", library_root=tmp_path / "lib")
    for _ in range(2):
        result = write_result(tmp_path, p, config, 10, 12, 5)
    assert result["meta"]["llm_calls"] == 5
    assert json.loads((tmp_path / "submission_checklist.json").read_text(encoding="utf-8")) == result["submission_checklist"]
    assert final.read_text(encoding="utf-8").count("# 투고 전 체크리스트") == 1
    assert "[p.1]" in (tmp_path / "submission_checklist.md").read_text(encoding="utf-8")


def test_no_target_preserves_report(tmp_path, monkeypatch):
    monkeypatch.setattr("media_review.result.LiteratureStore.version", lambda self: "fixture")
    (tmp_path / "final_review.md").write_text("original", encoding="utf-8")
    result = write_result(tmp_path, paper("text"), ReviewConfig(library_root=tmp_path / "lib"), 1, 2, 4)
    assert "submission_checklist" not in result
    assert (tmp_path / "final_review.md").read_text(encoding="utf-8") == "original"
