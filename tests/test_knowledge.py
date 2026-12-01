import json

import pytest

from media_review.knowledge import FILES, KNOWLEDGE_DIR, load_knowledge
from media_review.journals import JournalCatalog


@pytest.mark.parametrize("name", FILES)
def test_every_item_has_source_and_schema(name):
    items = load_knowledge(name)
    assert items
    for item in items:
        assert item["source_url"].startswith("http")
        assert item["accessed"] and item["text"]


def test_design_filter():
    survey = load_knowledge("reporting_standards", "survey")
    ids = {i["id"] for i in survey}
    assert "RS-MEAS-01" in ids and "RS-CA-01" not in ids
    assert any(i["id"] == "RS-QUANT-07" for i in survey)  # applies_to all


def test_unknown_file_and_missing_source(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        load_knowledge("nope")
    import media_review.knowledge as k
    (tmp_path / "reporting_standards.json").write_text(json.dumps(
        {"items": [{"id": "x", "text": "t", "applies_to": ["all"],
                    "source_url": "", "accessed": "2026-10-22"}]}), encoding="utf-8")
    monkeypatch.setattr(k, "KNOWLEDGE_DIR", tmp_path)
    with pytest.raises(ValueError, match="source_url"):
        k.load_knowledge("reporting_standards")


def test_journal_rules_match_catalog_and_hold_no_metrics():
    catalog_ids = {p.journal_id for p in JournalCatalog(
        KNOWLEDGE_DIR.parent.parent / "journal_catalog.json").load(max_age_days=100000)}
    rules = load_knowledge("journal_requirements")
    assert {r["journal_id"] for r in rules} <= catalog_ids
    for rule in rules:
        assert "metrics" not in rule and rule["items"]
