import hashlib
import json
from pathlib import Path

import pytest

from media_review.literature import LiteratureStore
from media_review.models import Chunk, Paper
from tools.retrieval_eval import __main__ as cli
from tools.retrieval_eval import core

PAPERS = [
    ("d1", "소셜미디어 뉴스 이용 연구", 2025, "10.1000/aaa", "소셜미디어 뉴스 이용과 정치 참여의 관계"),
    ("d2", "자살 보도 모방 효과", 2020, "", "자살 보도가 모방 자살에 미치는 효과 베르테르"),
    ("d3", "TF-IDF 어휘 분석", 2018, "10.1000/ccc", "어휘 분석 방법으로 TF-IDF 를 사용한다 뉴스"),
]


class FakeEmbedder:
    model = "fake-hash"

    def embed(self, texts):
        vectors = []
        for text in texts:
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            vectors.append([b / 255.0 for b in digest[:8]])
        return vectors


@pytest.fixture
def store(tmp_path, monkeypatch):
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(b"%PDF-test")
    current = {}
    monkeypatch.setattr(
        "media_review.literature.database.load_pdf", lambda *a, **k: current["paper"]
    )
    lib = LiteratureStore(tmp_path / "lib")
    for doc_id, title, year, doi, text in PAPERS:
        # two chunks per paper so folding is exercised
        current["paper"] = Paper(
            document_id=doc_id, source_name="p.pdf", page_count=2,
            chunks=[Chunk(chunk_id="C1", pages=[1], text=text),
                    Chunk(chunk_id="C2", pages=[2], text=text + " 추가")],
        )
        lib.add(str(pdf), title=title, year=year, doi=doi)
    return lib


# ------------------------------------------------------------------ metrics
def test_metrics_found_missing_and_duplicates():
    ranked = ["x", "a", "x", "b"]
    rel = ["a", "b"]
    assert core.recall_at_k(ranked, rel, 2) == 0.5
    assert core.recall_at_k(ranked, rel, 10) == 1.0
    assert core.hit_at_k(ranked, rel, 1) == 0.0
    assert core.hit_at_k(ranked, rel, 2) == 1.0
    assert core.reciprocal_rank(ranked, rel) == 0.5
    assert core.reciprocal_rank(["x"], rel) == 0.0
    assert core.first_relevant_rank(["x"], rel) is None
    with pytest.raises(ValueError):
        core.recall_at_k(ranked, [], 3)


def test_mean_metrics_and_fold():
    out = core.mean_metrics([{"mrr": 1.0}, {"mrr": 0.0}])
    assert out == {"mrr": 0.5}
    hits = [type("H", (), {"document_id": d}) for d in ("a", "b", "a", "c")]
    assert core.fold_to_documents(hits) == ["a", "b", "c"]


def test_normalize_relevant():
    assert core.normalize_relevant("https://doi.org/10.1000/ABC.") == "doi:10.1000/abc"
    assert core.normalize_relevant("자살 보도 모방 효과|2020") == core.normalize_relevant(
        "자살보도모방효과 | 2020".replace(" | ", "|"))


# --------------------------------------------------------------------- run
def test_keyword_run_folds_to_documents(store):
    queries = [
        {"id": "q1", "query": "소셜미디어 정치 참여", "relevant": ["10.1000/AAA"]},
        {"id": "q2", "query": "베르테르 모방 자살", "relevant": ["자살 보도 모방 효과|2020"]},
        {"id": "q3", "query": "TF-IDF 어휘", "relevant": ["10.1000/zzz"]},
    ]
    result = core.run_evaluation(store, queries, "keyword", ks=[1, 3])
    by_id = {q["id"]: q for q in result["queries"]}
    assert by_id["q1"]["first_relevant_rank"] == 1
    assert by_id["q2"]["first_relevant_rank"] == 1
    assert by_id["q3"]["first_relevant_rank"] is None
    # documents are unique even though each has two matching chunks
    docs = by_id["q1"]["ranked_documents"]
    assert len(docs) == len(set(docs))
    assert result["mode_used"] == "keyword"
    assert result["summary"]["hit@1"] == pytest.approx(2 / 3)


def test_unusable_query_is_recorded_not_raised(store):
    result = core.run_evaluation(
        store, [{"id": "q", "query": "a", "relevant": ["10.1000/aaa"]}], "keyword", ks=[1])
    assert result["queries"][0]["error"]
    assert result["summary"]["mrr"] == 0.0


def test_hybrid_with_fake_embedder(store):
    embedder = FakeEmbedder()
    store.index_embeddings(embedder)
    queries = [{"id": "q1", "query": "소셜미디어 정치 참여", "relevant": ["10.1000/aaa"]}]
    result = core.run_evaluation(store, queries, "hybrid", ks=[1, 5], embedder=embedder)
    assert result["mode_used"] == "hybrid"
    assert result["fallback_reason"] == ""
    assert result["queries"][0]["first_relevant_rank"] is not None


def test_hybrid_falls_back_without_embedder_or_index(store):
    queries = [{"id": "q1", "query": "소셜미디어 정치 참여", "relevant": ["10.1000/aaa"]}]
    no_embedder = core.run_evaluation(store, queries, "hybrid", ks=[1])
    assert no_embedder["mode_used"] == "keyword"
    assert no_embedder["mode_requested"] == "hybrid"
    assert no_embedder["fallback_reason"]
    no_index = core.run_evaluation(store, queries, "hybrid", ks=[1], embedder=FakeEmbedder())
    assert no_index["mode_used"] == "keyword"
    assert "색인" in no_index["fallback_reason"]


# ---------------------------------------------------------------- warnings
def test_load_queries_validation(tmp_path):
    path = tmp_path / "q.json"
    path.write_text(json.dumps([{"id": "a", "query": "x y", "relevant": []}]), encoding="utf-8")
    with pytest.raises(ValueError):
        core.load_queries(path)
    path.write_text(json.dumps([
        {"id": "a", "query": "x", "relevant": ["1"]}, {"id": "a", "query": "y", "relevant": ["1"]},
    ]), encoding="utf-8")
    with pytest.raises(ValueError):
        core.load_queries(path)


def test_small_sample_and_example_warnings():
    example = Path(core.__file__).parent / "examples" / "queries.example.json"
    queries = core.load_queries(example)
    assert len(queries) == 3
    warnings = core.query_warnings(queries)
    assert any("EXAMPLE" in w for w in warnings)
    assert any("표본이 작아" in w for w in warnings)
    big = [{"id": str(i), "query": "q", "relevant": ["x"], "note": ""} for i in range(20)]
    assert core.query_warnings(big) == []


# ----------------------------------------------------------------- compare
def _run(ranks, mode="keyword"):
    queries = [{"id": qid, "first_relevant_rank": rank,
                "metrics": {"mrr": 1.0 / rank if rank else 0.0}} for qid, rank in ranks.items()]
    return {"summary": {"mrr": sum(q["metrics"]["mrr"] for q in queries) / len(queries)},
            "queries": queries, "mode_used": mode}


def test_compare_runs():
    a = _run({"q1": 3, "q2": 1, "q3": None, "q4": 2})
    b = _run({"q1": 1, "q2": 2, "q3": 5, "q4": 2})
    result = core.compare_runs(a, b)
    assert {r["id"] for r in result["improved"]} == {"q1", "q3"}
    assert [r["id"] for r in result["worsened"]] == ["q2"]
    assert result["metrics"]["mrr"]["delta"] == pytest.approx(
        b["summary"]["mrr"] - a["summary"]["mrr"])
    assert any("표본이 작아" in w for w in result["warnings"])
    assert "순위 상승" in core.format_comparison(result)


def test_cli_run_and_compare(store, tmp_path, capsys):
    queries = tmp_path / "q.json"
    queries.write_text(json.dumps(
        [{"id": "q1", "query": "소셜미디어 정치 참여", "relevant": ["10.1000/aaa"]}]),
        encoding="utf-8")
    out = tmp_path / "a.json"
    assert cli.main(["run", "--library", str(store.root), "--queries", str(queries),
                     "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["n_queries"] == 1
    assert cli.main(["compare", str(out), str(out)]) == 0
    assert "metric" in capsys.readouterr().out
