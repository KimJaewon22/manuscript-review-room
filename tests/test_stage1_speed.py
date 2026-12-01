import json
import re
from dataclasses import replace

import pytest

from media_review.agents.editor_agent import EditorAgent
from media_review.agents.argument_agent import ArgumentAgent
from media_review.config import ReviewConfig
from media_review.documents import _build_paper, _clean, _remove_repeated_margins
from media_review.llm import OllamaBackend
from media_review.models import Chunk, Paper
from media_review.pipeline import ReviewPipeline, _cache_key, _effective_prompt_version


class CountingLLM:
    def __init__(self):
        self.calls = []

    def chat(self, system, user, max_tokens=None, json_mode=False):
        self.calls.append(user)
        ids = re.findall(r"\[\[SOURCE:(C\d+)\]\]", user)
        if ids:
            return "\n".join("[[CARD:%s]]fact %s[[END:%s]]" % (item, item, item)
                             for item in ids)
        return "dossier [p.1]"


@pytest.mark.parametrize("mode,chunks,expected_calls", [
    ("fast", 6, 3), ("balanced", 6, 7), ("precise", 6, 7),
    ("fast", 1, 2),
])
def test_dossier_call_counts_by_mode(mode, chunks, expected_calls, tmp_path):
    llm = CountingLLM()
    source = [Chunk("C%03d" % i, [i], "source " * 20) for i in range(1, chunks + 1)]
    EditorAgent(llm, fact_card_batch_size=3 if mode == "fast" else 1).build_dossier(
        source, tmp_path / mode)
    assert len(llm.calls) == expected_calls


@pytest.mark.parametrize("mode,expected", [
    ("fast", 1), ("balanced", 3), ("precise", 4),
])
def test_specialist_call_counts_by_mode(mode, expected):
    class LLM:
        def __init__(self):
            self.calls = 0

        def chat(self, system, user, max_tokens=None, json_mode=False):
            self.calls += 1
            return '{"observations":[]}' if json_mode else "summary"

    llm = LLM()
    chunks = [Chunk("C%03d" % i, [i], ("source text %d " % i) * 20)
              for i in range(1, 4)]
    ArgumentAgent(llm).review("Dossier [p.1] [p.2] [p.3]", chunks, mode)
    assert llm.calls == expected


def test_same_document_same_settings_uses_zero_llm_calls(tmp_path, monkeypatch):
    config = ReviewConfig(output_root=tmp_path, review_mode="fast")
    pipeline = ReviewPipeline(config)
    document_dir = tmp_path / "document"
    run_dir = document_dir / "fast-ollama"
    run_dir.mkdir(parents=True)
    final = run_dir / "final_review.md"
    final.write_text("cached", encoding="utf-8")
    (run_dir / "run_state.json").write_text(json.dumps({
        "status": "completed", "mode": "fast", "backend": "ollama",
        "model": config.model, "prompt_version": _effective_prompt_version(config),
        "feedback_digest": "none", "chief": config.chief,
        "minor_pass": config.minor_pass, "minor_pass_llm": config.minor_pass_llm,
    }), encoding="utf-8")
    monkeypatch.setattr("media_review.pipeline.create_backend",
                        lambda _: pytest.fail("cached rerun called the LLM"))
    paper = Paper("document", "source.pdf", 1, [])
    assert pipeline._review(paper, document_dir) == final
    assert pipeline._review(paper, document_dir) == final


def test_cache_key_separates_model_backend_and_prompt():
    config = ReviewConfig()
    keys = {
        _cache_key(config),
        _cache_key(replace(config, model="another")),
        _cache_key(replace(config, backend="codex")),
        _cache_key(replace(config, minor_pass_llm=True)),
        _cache_key(config, prompt_version="next"),
    }
    assert len(keys) == 5


def test_korean_cleanup_and_repeated_margins_preserve_page_boundaries():
    pages = ["Journal Header\n연구\n방법 본문 %d\nFooter 1" % i for i in range(1, 4)]
    cleaned = [_clean(page) for page in _remove_repeated_margins(pages)]
    assert len(cleaned) == 3
    assert all("Journal Header" not in page and "Footer" not in page for page in cleaned)
    assert all("연구 방법" in page for page in cleaned)
    assert [str(i) in page for i, page in enumerate(cleaned, 1)] == [True] * 3
    assert _clean("inter-\nnational") == "international"
    cleaned_latex = _clean(
        'Result <latexit sha1_base64="ABC=">AAAB+XicDATA</latexit> remains')
    assert "<latexit" not in cleaned_latex and "AAAB+XicDATA" not in cleaned_latex


def test_margins_not_removed_for_two_pages():
    assert _remove_repeated_margins(["Header\nbody", "Header\nbody"]) == [
        "Header\nbody", "Header\nbody"]


def test_page_markers_and_page_texts_stay_aligned():
    class Page:
        def __init__(self, number):
            self.number = number

        def extract_text(self):
            return "Journal Header\n" + ("본문%d " % self.number) * 70 + "\nFooter %d" % self.number

    class Reader:
        pages = [Page(1), Page(2), Page(3)]

    paper = _build_paper(Reader(), "a" * 64, "sample.pdf", 500, 0)
    assert paper.page_count == 3
    for number in range(1, 4):
        assert "본문%d" % number in paper.page_texts[number]
        assert "Header" not in paper.page_texts[number]
        assert any("--- PAGE %d ---" % number in chunk.text and number in chunk.pages
                   for chunk in paper.chunks)


def test_ollama_caps_predict_and_preserves_keep_alive(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return b'{"message":{"content":"ok"}}'

    def fake_urlopen(request, timeout):
        captured.update(json.loads(request.data))
        return Response()

    monkeypatch.setattr("media_review.llm.urlopen", fake_urlopen)
    backend = OllamaBackend(ReviewConfig(max_output_tokens=600, keep_alive="30m"))
    assert backend.chat("system", "user", max_tokens=900) == "ok"
    assert captured["options"]["num_predict"] == 600
    assert captured["keep_alive"] == "30m"
