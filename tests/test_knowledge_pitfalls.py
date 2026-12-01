import json

import pytest

import media_review.knowledge as k
from media_review.knowledge import KNOWLEDGE_DIR, PITFALL_DESIGNS, load_method_pitfalls


def test_pitfalls_schema_and_size():
    items = load_method_pitfalls()
    assert 60 <= len(items) <= 130
    assert {i["design"] for i in items} == set(PITFALL_DESIGNS)
    assert (KNOWLEDGE_DIR / "method_pitfalls.json").stat().st_size < 1_000_000
    for item in items:
        assert item["id"].startswith("MP-")
        assert any("가" <= ch <= "힣" for ch in item["pitfall"] + item["fix"])
        assert item["source_url"].startswith("https://")


def test_pitfalls_no_long_quotes_and_unique_pitfalls():
    items = load_method_pitfalls()
    assert len({i["pitfall"] for i in items}) == len(items)
    for item in items:
        for field in ("pitfall", "how_to_detect", "fix"):
            assert len(item[field]) <= 220, item["id"]


def test_pitfalls_design_filter():
    for design in PITFALL_DESIGNS:
        rows = load_method_pitfalls(design)
        assert rows and all(r["design"] == design for r in rows)


def test_pitfalls_reject_bad_item(tmp_path, monkeypatch):
    bad = {"items": [{"id": "MP-X", "design": "survey", "pitfall": "p", "how_to_detect": "d",
                      "fix": "f", "severity_hint": "중요", "source_url": "", "accessed": "2026-10-23"}]}
    (tmp_path / "method_pitfalls.json").write_text(json.dumps(bad), encoding="utf-8")
    monkeypatch.setattr(k, "KNOWLEDGE_DIR", tmp_path)
    with pytest.raises(ValueError, match="source_url"):
        k.load_method_pitfalls()
