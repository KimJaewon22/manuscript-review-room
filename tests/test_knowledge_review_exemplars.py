import json
import re
from collections import Counter
from urllib.parse import urlparse

from media_review.knowledge import KNOWLEDGE_DIR

DESIGNS = {"survey", "experiment", "content_analysis", "computational",
           "qualitative", "mixed", "review", "protocol"}
CATEGORIES = {"theory", "method", "stats", "reporting", "writing", "ethics"}
EXCLUDED = ("51210", "145823", "13358", "168930", "13721", "133710")


def _items():
    data = json.loads((KNOWLEDGE_DIR / "review_exemplars.json").read_text(encoding="utf-8"))
    return data["items"]


def test_schema_and_ids():
    items = _items()
    assert len(items) >= 300
    ids = [i["id"] for i in items]
    assert len(ids) == len(set(ids))
    for i in items:
        assert i["design"] in DESIGNS and i["category"] in CATEGORIES
        assert i["severity"] in ("major", "minor")
        assert set(i["applies_to"]) <= DESIGNS
        assert i["critique"].strip() and i["suggested_fix"].strip() and i["paper_topic"].strip()
        assert re.search(r"[가-힣]", i["critique"])
        parsed = urlparse(i["source_url"])
        assert parsed.scheme in ("http", "https") and parsed.netloc
        assert i["license"] and i["accessed"]


def test_balance_and_no_eval_leakage():
    items = _items()
    assert len(Counter(i["design"] for i in items)) >= 7
    papers = {i["source_url"].split("#")[0] for i in items}
    assert len(papers) >= 40
    assert not [i for i in items if any(x in i["source_url"] for x in EXCLUDED)]
