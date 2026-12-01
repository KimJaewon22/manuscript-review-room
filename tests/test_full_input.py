"""--full-input (suffix -full-v1): every non-reference page reaches a reviewer,
the editor sees the quoted source pages. Default on; explicit off keeps old bytes and calls.
No model calls (fake backend)."""

import v2_stub
from media_review.agents.editorial_agent import EditorialAgent
from media_review.agents.reviewer_agents import (
    LENS_SECTIONS, ReviewerAgent, input_coverage, reviewer_b_full_chunks,
)
from media_review.config import ReviewConfig
from media_review.models import Chunk, Observation, Paper, ReviewArtifact
from media_review.pipeline import _cache_key, _effective_prompt_version
from media_review.preprocess import build_pre


class FakeLLM:
    def __init__(self, reply='{"observations": []}'):
        self.reply, self.calls = reply, []

    def chat(self, system, user, **kwargs):
        self.calls.append(user)
        return self.reply


def long_paper(pages=21, chars=3800):
    texts = {p: ("본문 %d쪽. " % p) + ("가나다라마바사 " * (chars // 8)) for p in range(1, pages + 1)}
    texts[pages] = "참고문헌\nStroud (2008)."
    chunks = [Chunk("C%03d" % p, [p], "--- PAGE %d ---\n%s" % (p, t), {p: t}) for p, t in texts.items()]
    return Paper("long", "long.pdf", pages, chunks, texts, source_sha256="x" * 20)


def long_pre(pages=21):
    spans = [("abstract", 1, 1), ("introduction", 2, 4), ("method", 5, 7), ("results", 8, 9),
             ("discussion", 10, 11), ("conclusion", 12, 12),
             # mislabelled tail like the diagnosed preprint paper
             ("other", 13, pages - 1), ("references", pages, pages)]
    return {"sections": [{"name": n, "start_page": a, "end_page": b} for n, a, b in spans],
            "numeric_consistency_candidates": []}


def reviewer(key, **kw):
    return ReviewerAgent(FakeLLM(), key, mode="fast", profile="full", max_input_chars=16000, **kw)


def rows_for(paper, pre, **kw):
    out = []
    for key in ("A", "B"):
        agent = reviewer(key, **kw)
        for pages, text, _ in agent.inputs(paper, pre)[0]:
            out.append({"reviewer": key, "pages": pages})
    return out


def test_default_on_and_explicit_off_config_suffix_and_cache_key():
    config = ReviewConfig()
    assert config.full_input is True and config.referee_mode is True
    assert _effective_prompt_version(config).endswith("-full-v1-ref-v1")
    off = ReviewConfig(full_input=False, referee_mode=False)
    assert "-full-v1" not in _effective_prompt_version(off)
    assert "-ref-v1" not in _effective_prompt_version(off)
    lens = ReviewConfig(full_input=True, full_input_lens_split=True, referee_mode=False)
    assert _effective_prompt_version(lens).endswith("-full-v1-lens")
    assert _cache_key(config) != _cache_key(off)


def test_cli_can_disable_both_default_on_modes():
    from media_review.cli import _config_from_args, build_parser
    default = _config_from_args(build_parser().parse_args(["paper.pdf"]))
    off = _config_from_args(build_parser().parse_args(["paper.pdf", "--no-full-input", "--no-referee-mode"]))
    assert default.full_input and default.referee_mode
    assert not off.full_input and not off.referee_mode


def test_off_reviewer_b_inputs_unchanged_and_long_paper_has_blind_pages():
    paper, pre = long_paper(), long_pre()
    base = reviewer("B")
    explicit_off = reviewer("B", full_input=False)
    assert base.inputs(paper, pre) == explicit_off.inputs(paper, pre)
    assert len(base.inputs(paper, pre)[0]) == 1
    assert input_coverage(paper, pre, rows_for(paper, pre))["missing_pages"]  # the diagnosed gap


def test_full_input_covers_every_non_reference_page():
    paper, pre = long_paper(), long_pre()
    rows = rows_for(paper, pre, full_input=True)
    cov = input_coverage(paper, pre, rows)
    assert cov["missing_pages"] == []
    assert 21 not in cov["expected_pages"]  # references excluded
    b_calls = [r for r in rows if r["reviewer"] == "B"]
    assert len(b_calls) > 1


def test_full_input_chunks_respect_char_limit_and_record_overflow():
    paper = long_paper(pages=30)
    chunks, cuts = reviewer_b_full_chunks(paper, list(range(1, 30)), 16000, 2)
    assert len(chunks) > 2 and all(len(text) <= 16000 for _, text in chunks)
    assert not any(c["status"] == "input_limit" for c in cuts)
    dropped = {c["pages"][0] for c in cuts if c["status"] == "truncated"}
    kept = {p for pages, _ in chunks for p in pages}
    assert kept == set(range(1, 30)) and not dropped & kept


def test_full_input_runs_every_chunk_with_fake_backend():
    paper, pre = long_paper(), long_pre()
    agent = ReviewerAgent(FakeLLM(), "B", mode="fast", profile="full", full_input=True)
    outcome = agent.review(paper, pre, {"map": {}, "claims": []})
    assert outcome["llm_calls"] == outcome["input"]["chunks"] > 1
    assert outcome["skipped_chunks"] == 0
    assert any("full-input source part 1/" in c for c in agent.llm.calls)


def test_lens_split_gives_each_lens_different_sections_and_still_covers():
    paper, pre = long_paper(), long_pre()
    pages = {}
    for lens in ("argument", "theory", "industry"):
        agent = reviewer("A", lens_only=lens, full_input=True, full_input_lens_split=True)
        pages[lens] = {p for ps, _, _ in agent.inputs(paper, pre)[0] for p in ps}
    assert pages["argument"] != pages["theory"] and pages["theory"] != pages["industry"]
    rows = [{"reviewer": "A-" + k, "pages": sorted(v)} for k, v in pages.items()]
    b_pages = [p for ps, _, _ in reviewer("B", full_input=True).inputs(paper, pre)[0] for p in ps]
    rows.append({"reviewer": "B", "pages": b_pages})
    assert input_coverage(paper, pre, rows)["missing_pages"] == []
    # without the sub-option every lens reads the same input
    same = [reviewer("A", lens_only=name, full_input=True).inputs(paper, pre) for name in LENS_SECTIONS]
    assert same[0] == same[1] == same[2]


# -- editorial ---------------------------------------------------------------
def editorial_setup():
    paper = v2_stub.make_paper()
    pre = build_pre(paper)
    obs = Observation("major", "상관 결과를 인과로 해석", [4], "추천이 신뢰를 높인다", "영향", "조치", "high")
    review = ReviewArtifact("argument", "이론·신규성 심사위원", "", {"reviewer": "A", "lens": "argument"}, [obs])
    return paper, pre, review


def test_editorial_off_prompt_is_byte_identical_and_has_no_source_page():
    paper, pre, review = editorial_setup()
    args = (EditorialAgent.number([review]), [], [], pre, v2_stub.READER_REPLY, "[p.4] 원문 발췌", [])
    default = EditorialAgent(None, profile="full").prompt(*args)
    off = EditorialAgent(None, profile="full", full_input=False).prompt(*args)
    assert default == off and "원문 발췌" not in default


def test_editorial_full_input_includes_quoted_pages_within_cap_and_records():
    paper, pre, review = editorial_setup()
    reply = '{"audit":[],"verify":[],"disagreement":[],"revisions":[],"limitation_assessments":[]}'
    llm = FakeLLM(reply)
    agent = EditorialAgent(llm, profile="full", full_input=True, full_input_chars=1500)
    outcome = agent.review(paper, pre, v2_stub.READER_REPLY, [review], [], [])
    prompt = llm.calls[0]
    assert "추천이 신뢰를 높인다" in prompt
    assert "원문 발췌가 있다" in prompt
    assert 0 < outcome["input"]["prompt_page_chars"] <= 1500
    off = FakeLLM(reply)
    EditorialAgent(off, profile="full").review(paper, pre, v2_stub.READER_REPLY, [review], [], [])
    assert len(prompt) > len(off.calls[0])
    assert outcome["input"]["prompt_page_chars"] > 0


def test_editorial_cap_cuts_pages_and_reports_them():
    paper = long_paper(pages=6, chars=3000)
    agent = EditorialAgent(None, profile="full", full_input=True, full_input_chars=2000)
    cited = {p: ["본문 %d쪽." % p] for p in range(1, 6)}
    kept, text, cut = agent.pages(paper, set(cited), cited)
    assert len(text) <= 2000 and cut and set(kept) | set(cut) == set(cited)
