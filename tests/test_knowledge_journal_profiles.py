import re

from media_review.journals import JournalCatalog
from media_review.knowledge import KNOWLEDGE_DIR, load_knowledge

_EVAL = re.compile(r"f1000|open research europe|E-MAT|testicular", re.I)


def _catalog_ids():
    return {p.journal_id for p in JournalCatalog(
        KNOWLEDGE_DIR.parent.parent / "journal_catalog.json").load(max_age_days=100000)}


def test_one_profile_per_catalog_journal():
    rows = load_knowledge("journal_profiles")
    ids = [r["journal_id"] for r in rows]
    assert sorted(ids) == sorted(_catalog_ids())


def test_ok_profiles_are_complete_and_sourced():
    rows = load_knowledge("journal_profiles")
    ok = [r for r in rows if r["status"] == "ok"]
    assert len(ok) >= 8
    for r in ok:
        assert r["n_articles_sampled"] >= 20 and r["sampled_period"]
        assert 1 <= len(r["topic_keywords"]) <= 20
        assert all(k["term"] and k["n_titles"] > 0 for k in r["topic_keywords"])
        mix = r["method_mix"]
        assert set(mix) >= {"survey", "experiment", "content_analysis",
                            "computational", "qualitative", "review", "unclassified"}
        assert all(0 <= v <= 1 for v in mix.values())
        assert 5 <= len(r["sample_titles"]) <= 10
        for s in r["sample_titles"]:
            assert s["url"].startswith("https://doi.org/") and s["title"]
        assert r["source_urls"] and all(u.startswith("http") for u in r["source_urls"])


def test_unavailable_profiles_state_reason():
    for r in load_knowledge("journal_profiles"):
        if r["status"] == "unavailable":
            assert r["reason"] and "topic_keywords" not in r


def test_no_metrics_no_abstracts_no_eval_papers():
    for r in load_knowledge("journal_profiles"):
        assert "metrics" not in r and "abstract" not in r
        for s in r.get("sample_titles", []):
            assert not _EVAL.search(s["title"])
