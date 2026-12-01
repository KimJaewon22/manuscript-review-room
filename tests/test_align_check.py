from media_review.agents.reader_agent import ReaderAgent, validate_reader
from media_review.agents.reviewer_agents import ReviewerAgent
from media_review.cli import _config_from_args, build_parser
from media_review.config import ReviewConfig
from media_review.pipeline import _cache_key, _effective_prompt_version
from media_review.preprocess import build_pre
from media_review.models import Chunk, Paper


def _paper():
    pages = {
        1: "Abstract\nThis study aims to explain news trust. [p.1]",
        2: "Methods\nWe measured trust with a five-item survey. [p.2]",
        3: "Results\nThe findings support the conclusion that trust increased. [p.3]",
    }
    chunks = [Chunk("C%d" % n, [n], text, {n: text}) for n, text in pages.items()]
    return Paper("align-test", "synthetic.pdf", 3, chunks, pages)


def test_alignment_flag_defaults_off_cli_and_keeps_disabled_pre_and_reader_prompt_identical():
    assert ReviewConfig().align_check is False
    assert _config_from_args(build_parser().parse_args(["paper.pdf"])).align_check is False
    assert _config_from_args(build_parser().parse_args(["paper.pdf", "--align-check"])).align_check is True
    paper = _paper()
    assert build_pre(paper) == build_pre(paper, align_check=False)
    agent = ReaderAgent(None, profile="full")
    baseline, _ = agent._prompt(paper, build_pre(paper))
    disabled, _ = agent._prompt(paper, build_pre(paper, align_check=False))
    assert baseline == disabled
    enabled, _ = agent._prompt(paper, build_pre(paper, align_check=True))
    assert '"alignment"' in enabled and "핵심 측정(변수·자료)" in enabled


def test_alignment_reader_output_requires_valid_page_evidence_and_is_given_to_reviewer_a():
    paper = _paper()
    pre = build_pre(paper, align_check=True)
    raw = '''{"map":{"question":"RQ [p.1]","theory":"some theory","design":"[p.2]","findings":"[p.3]","contribution":"contribution"},
      "claims":[],"field_hint":[],"summary":"summary",
      "alignment":{"purpose":{"text":"Explain news trust","pages":[1]},
      "measurement":{"text":"Five-item survey","pages":[2]},
      "conclusion":{"text":"Trust increased","pages":[3]}}}'''
    reading, errors, _ = validate_reader(raw, pre, [1, 2, 3])
    assert not errors
    reviewer = ReviewerAgent(None, "A")
    prompt = reviewer._prompt(pre, reading, "[p.1] Purpose [p.2] Measures [p.3] Results", "full article")
    assert "목적-측정-결론 정렬 자료" in prompt
    assert "측정이 목적에 맞는지" in prompt
    assert "일반론" in prompt
    assert "[p.1]" in prompt and "[p.2]" in prompt and "[p.3]" in prompt
    bad = raw.replace('"pages":[2]', '"pages":[9]')
    parsed, _, _ = validate_reader(bad, pre, [1, 2, 3])
    assert parsed["alignment"]["measurement"] == {"text": "", "pages": []}


def test_align_flag_is_versioned_and_cache_is_separate_only_when_enabled():
    base = ReviewConfig(full_input=False, referee_mode=False)
    enabled = ReviewConfig(full_input=False, referee_mode=False, align_check=True)
    assert not _effective_prompt_version(base).endswith("-align-v1")
    assert _effective_prompt_version(enabled).endswith("-align-v1")
    assert _cache_key(base) != _cache_key(enabled)
