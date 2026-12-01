from media_review.agents import ArgumentAgent, LiteratureSearchAgent
from media_review.agents.editor_agent import EditorAgent
from media_review.literature import LiteratureStore
from media_review.models import Chunk
from media_review.pipeline import ReviewInProgressError, ReviewPipeline, _RunLock
from media_review.rules import EVIDENCE_INDEX_HEADING

import pytest


class FakeLlm:
    def __init__(self):
        self.calls = 0
        self.prompts = []

    def chat(self, system, user, max_tokens=None, **_kwargs):
        self.calls += 1
        self.prompts.append(user)
        return "result [p.1]"


def test_fast_mode_reduces_specialist_calls():
    chunks = [Chunk("C001", [1], "a"), Chunk("C002", [2], "b")]
    fast_llm = FakeLlm()
    ArgumentAgent(fast_llm).review("dossier", chunks, "fast")
    assert fast_llm.calls == 1
    precise_llm = FakeLlm()
    ArgumentAgent(precise_llm).review("dossier", chunks, "precise")
    assert precise_llm.calls == 3


def test_fact_card_cache_resumes_without_calls(tmp_path):
    chunks = [Chunk("C001", [1], "a"), Chunk("C002", [2], "b")]
    first = FakeLlm()
    EditorAgent(first).build_dossier(chunks, tmp_path)
    assert first.calls == 3
    resumed = FakeLlm()
    EditorAgent(resumed).build_dossier(chunks, tmp_path)
    assert resumed.calls == 0


def test_duplicate_run_lock(tmp_path, monkeypatch):
    import os
    from media_review.pipeline import _process_started_at
    process_start = _process_started_at(os.getpid()) or 100.0
    probes = []
    monkeypatch.setattr("media_review.pipeline._process_started_at",
                        lambda pid: probes.append(pid) or process_start)
    path = tmp_path / "review.lock"
    with _RunLock(path):
        with pytest.raises(ReviewInProgressError):
            with _RunLock(path):
                pass
    assert not path.exists()
    assert os.getpid() in probes

def test_catalog_digest_changes_when_file_changes(tmp_path):
    catalog = tmp_path / "journal_catalog.json"
    assert ReviewPipeline._catalog_digest(catalog) == "empty"
    catalog.write_text("{}", encoding="utf-8")
    first = ReviewPipeline._catalog_digest(catalog)
    assert first != "empty"
    catalog.write_text('{"journals": []}', encoding="utf-8")
    second = ReviewPipeline._catalog_digest(catalog)
    assert second != first


def test_full_chunk_calls_strip_evidence_index_but_dossier_only_calls_keep_it():
    dossier = (
        "논문 지도 본문\n\n" + EVIDENCE_INDEX_HEADING + "\n"
        "아래 문구는 원문에서 직접 가져온 페이지별 탐색용 발췌다.\n"
        "- [p.1] 원문 스니펫"
    )
    chunks = [Chunk("C001", [1], "청크 원문", {1: "청크 원문"})]

    # fast mode only ever sees the dossier (no direct chunk text), so it is
    # the sole source of page evidence and must keep the index.
    fast_llm = FakeLlm()
    ArgumentAgent(fast_llm).review(dossier, chunks, "fast")
    assert EVIDENCE_INDEX_HEADING in fast_llm.prompts[0]

    # precise mode sends the chunk's own text directly, so resending every
    # page's snippet from the index too would be pure duplication.
    precise_llm = FakeLlm()
    ArgumentAgent(precise_llm).review(dossier, chunks, "precise")
    assert all(EVIDENCE_INDEX_HEADING not in prompt for prompt in precise_llm.prompts)


def test_literature_search_batches_query_embeddings_and_corpus_fetch(
    tmp_path, monkeypatch,
):
    from media_review.models import Paper

    paper = Paper(
        document_id="doc1", source_name="paper.pdf", page_count=1,
        chunks=[Chunk("C001", [1], "미디어 이용과 정치참여를 다룬 논문이다.")],
    )
    monkeypatch.setattr(
        "media_review.literature.database.load_pdf",
        lambda *args, **kwargs: paper,
    )
    store = LiteratureStore(tmp_path / "library")
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4 test")
    store.add(str(pdf_path), title="테스트 논문", year=2024)

    class RecordingEmbedder:
        model = "test-embed"

        def __init__(self):
            self.embed_calls = 0

        def embed(self, texts):
            self.embed_calls += 1
            return [[1.0, 0.0, 0.0] for _ in texts]

    embedder = RecordingEmbedder()
    store.index_embeddings(embedder)
    embedder.embed_calls = 0  # only count calls made during review()

    class MultiQueryLlm:
        def __init__(self):
            self.calls = 0

        def chat(self, system, user, max_tokens=None, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                return "정치참여\n미디어 이용\n소셜미디어"
            return "요약 리뷰 [문헌ID: doc1, p.1]"

    agent = LiteratureSearchAgent(MultiQueryLlm(), store, embedder)
    # v2: queries come from rules/pre.json, so only the summary is an LLM call.
    agent.review("dossier", queries=["정치참여", "미디어 이용", "소셜미디어"])

    # Three generated queries must still cost a single batched embedding
    # call, not one call per query.
    assert embedder.embed_calls == 1


def test_run_lock_records_process_identity_and_heartbeat(tmp_path):
    import json
    from media_review.pipeline import lock_is_live
    path = tmp_path / "review.lock"
    with _RunLock(path):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["pid"] > 0 and data["token"]
        assert data["heartbeat_at"] >= data["started_at"]
        assert lock_is_live(path)
    assert not path.exists()


def test_lock_creation_race_uses_handled_conflict_error(tmp_path, monkeypatch):
    from media_review.pipeline import ReviewInProgressError
    monkeypatch.setattr("media_review.pipeline.os.open",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(FileExistsError()))
    with pytest.raises(ReviewInProgressError):
        with _RunLock(tmp_path / "review.lock"):
            pass


def test_run_lock_reclaims_missing_process_or_stale_heartbeat(tmp_path):
    import json
    import time
    path = tmp_path / "review.lock"
    path.write_text(json.dumps({"pid": 0, "token": "old",
        "started_at": time.time() - 600, "heartbeat_at": time.time() - 600}),
        encoding="utf-8")
    with _RunLock(path):
        current = json.loads(path.read_text(encoding="utf-8"))
        assert current["token"] != "old"


def test_lock_pid_reuse_is_not_considered_live(tmp_path, monkeypatch):
    import json
    import os
    import time
    from media_review.pipeline import lock_is_live
    path = tmp_path / "review.lock"
    path.write_text(json.dumps({"pid": os.getpid(), "token": "reused",
        "process_started_at": 1.0, "started_at": time.time(), "heartbeat_at": time.time()}),
        encoding="utf-8")
    monkeypatch.setattr("media_review.pipeline._process_started_at", lambda _pid: 100.0)
    assert not lock_is_live(path)


def test_abandoned_run_state_is_recovered_as_interrupted(tmp_path):
    import json
    from media_review.pipeline import recover_interrupted_state
    state_path = tmp_path / "run_state.json"
    state_path.write_text(json.dumps({"status": "reader", "updated_at": 1}), encoding="utf-8")
    state = recover_interrupted_state(state_path, tmp_path / "review.lock")
    assert state["status"] == "interrupted"
    assert json.loads(state_path.read_text(encoding="utf-8"))["status"] == "interrupted"


def test_live_lock_preserves_nonterminal_run_state(tmp_path):
    import json
    from media_review.pipeline import recover_interrupted_state
    state_path = tmp_path / "run_state.json"
    state_path.write_text(json.dumps({"status": "reader"}), encoding="utf-8")
    with _RunLock(tmp_path / "review.lock"):
        state = recover_interrupted_state(state_path, tmp_path / "review.lock")
        assert state["status"] == "reader"
