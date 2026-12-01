import json

import pytest

from media_review.knowledge import KNOWLEDGE_DIR, FILES, load_review_criteria


def test_loads_and_covers_journals():
    data = load_review_criteria()
    assert data["items"] and data["common_criteria"]
    ids = {j["journal_id"] for j in data["journals"]}
    assert {"kjjcs", "media-society", "kja"} <= ids
    for item in data["items"]:
        assert item["criterion"] == item["text"]
        assert item["source_url"].startswith("http")


def test_known_journal_ids_match_catalog():
    from media_review.journals import JournalCatalog
    catalog = {p.journal_id for p in JournalCatalog(
        KNOWLEDGE_DIR.parent.parent / "journal_catalog.json").load(max_age_days=100000)}
    data = load_review_criteria()
    for j in data["journals"]:
        if j["evaluation_form_status"] != "not_found":
            assert j["journal_id"] in catalog


def test_not_public_journals_have_no_invented_item_scores():
    data = load_review_criteria()
    public = {j["journal_id"] for j in data["journals"]
              if j["evaluation_form_status"] == "items_public"}
    for item in data["items"]:
        if item["kind"] == "evaluation_item" and item["journal_id"] not in public:
            assert item["weight_or_scale"] is None


def test_short_paraphrase_and_not_wired():
    assert "review_criteria_ko" not in FILES
    data = load_review_criteria()
    assert all(len(i["text"]) < 400 for i in data["items"])
    assert (KNOWLEDGE_DIR / "review_criteria_ko.json").stat().st_size < 1_000_000


def test_validation_rejects_bad_records(tmp_path, monkeypatch):
    import media_review.knowledge as k
    data = json.loads((KNOWLEDGE_DIR / "review_criteria_ko.json").read_text(encoding="utf-8"))
    data["items"][0]["journal_id"] = "nope"
    (tmp_path / "review_criteria_ko.json").write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(k, "KNOWLEDGE_DIR", tmp_path)
    with pytest.raises(ValueError, match="journal_id"):
        k.load_review_criteria()
