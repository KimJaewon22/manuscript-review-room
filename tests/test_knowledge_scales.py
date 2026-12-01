import json

import pytest

from media_review.knowledge import KNOWLEDGE_DIR, load_scales

EXCLUDED_DOIS = (  # evaluation corpus papers must never appear
    "10.12688/f1000research.51210.1", "10.12688/f1000research.145823.1",
    "10.12688/openreseurope.13358.1", "10.12688/f1000research.168930.1",
    "10.12688/openreseurope.13721.1", "10.12688/f1000research.133710.1")


def test_scales_schema_and_size():
    items = load_scales()
    assert 40 <= len(items) <= 80
    assert (KNOWLEDGE_DIR / "measurement_scales.json").stat().st_size < 1_000_000
    for item in items:
        assert item["source_url"].startswith("https://doi.org/10.")
        assert item["typical_reliability"] is None or item["typical_reliability"]
        assert item["n_items"] is None or isinstance(item["n_items"], int)
        assert "korean_validation" in item and "response_format" in item


def test_scales_no_leakage_and_no_item_wording():
    raw = (KNOWLEDGE_DIR / "measurement_scales.json").read_text(encoding="utf-8")
    assert not any(doi in raw for doi in EXCLUDED_DOIS)
    for item in load_scales():
        assert len(item["text"]) < 300


def test_scales_design_filter_and_duplicates(tmp_path, monkeypatch):
    assert load_scales("survey")
    import media_review.knowledge as k
    data = json.loads((KNOWLEDGE_DIR / "measurement_scales.json").read_text(encoding="utf-8"))
    data["items"].append(dict(data["items"][0]))
    (tmp_path / "measurement_scales.json").write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(k, "KNOWLEDGE_DIR", tmp_path)
    with pytest.raises(ValueError, match="duplicate"):
        k.load_scales()
