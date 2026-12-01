import json
import sys

import pytest

from media_review.security import SecurityError
from test_retrieval_eval import FakeEmbedder, store
from tools.retrieval_eval import core
from tools.retrieval_eval.__main__ import main


@pytest.mark.parametrize(("spec", "model"), [("ollama", "bge-m3"), ("ollama:custom", "custom")])
def test_builtin_cli_metadata_without_network(store, tmp_path, monkeypatch, spec, model):
    def forbidden(*args, **kwargs):
        pytest.fail("network attempted")

    monkeypatch.setattr("media_review.embeddings.urlopen", forbidden)
    queries, output = tmp_path / "queries.json", tmp_path / "out.json"
    queries.write_text(json.dumps([{"id": "q", "query": "news", "relevant": ["doc:a"]}]))
    assert main(["run", "--library", str(store.root), "--queries", str(queries),
                 "--mode", "hybrid", "--embedder", spec, "--out", str(output)]) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["embedder"] == {"kind": "ollama", "model": model, "host": "http://127.0.0.1:11434"}
    assert "media_review.library_cli index" in result["fallback_reason"]


def test_factory_and_loopback_validation(monkeypatch):
    monkeypatch.setitem(sys.modules, "fake_embedder_module", sys.modules[__name__])
    assert isinstance(core.load_embedder("fake_embedder_module:FakeEmbedder"), FakeEmbedder)
    client = core.load_embedder("ollama")
    assert isinstance(client, core.LocalEmbedder)
    monkeypatch.setattr(core, "LocalEmbedder", lambda **kw: type(client)(host="http://192.0.2.1:11434", **kw))
    with pytest.raises(SecurityError):
        core.load_embedder("ollama:custom")


@pytest.mark.parametrize("failure", [ConnectionError(), TimeoutError(), RuntimeError(), [[float("nan")]]])
def test_late_embedding_failure_repeats_every_query_as_keyword(store, failure):
    class FailingEmbedder(FakeEmbedder):
        calls = 0

        def embed(self, texts):
            self.calls += 1
            if self.calls == 2:
                if isinstance(failure, Exception):
                    raise failure
                return failure
            return super().embed(texts)

    store.index_embeddings(FakeEmbedder())
    queries = [{"id": str(i), "query": "news", "relevant": ["doc:a"]} for i in range(2)]
    embedder = FailingEmbedder()
    expected = core.run_evaluation(store, queries)
    actual = core.run_evaluation(store, queries, "hybrid", embedder=embedder)
    assert embedder.calls == 2
    assert actual["mode_used"] == "keyword"
    assert "물러남" in actual["fallback_reason"]
    assert actual["summary"] == expected["summary"]
    assert actual["queries"] == expected["queries"]


def test_compare_warns_about_different_models():
    a = {"summary": {}, "queries": [], "mode_used": "hybrid", "embedder": {"model": "first"}}
    b = dict(a, embedder={"model": "second"})
    assert "임베더 모델" in core.format_comparison(core.compare_runs(a, b))
