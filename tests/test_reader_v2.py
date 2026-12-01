"""v2 stage 2: the reader ('원고 분석가') replaces fact cards, map and claims."""

import json

import pytest

from media_review.agents.reader_agent import (
    FULL_PLAN, FULL_TEXT_LIMIT, LOCAL_TEXT_LIMIT, ReaderAgent, _clip_distributed,
    compact_input, evidence_cards, render_dossier,
    validate_reader,
)
from media_review.claims import EvidenceCard
from media_review.fields import classify_fields
from media_review.models import Chunk, Paper
from media_review.preprocess import build_pre

from v2_stub import PAGES, READER_REPLY, make_paper, run


@pytest.fixture
def paper():
    return make_paper()


@pytest.fixture
def pre(paper):
    return build_pre(paper)


def _long_paper():
    filler = "알고리즘 추천 이용자의 뉴스 신뢰 응답을 분석하였다. " * 120
    pages = {page: text + "\n" + filler for page, text in PAGES.items()}
    pages[6] = PAGES[6]
    chunks = [Chunk("C%03d" % page, [page], text, {page: text})
              for page, text in pages.items()]
    return Paper("longdoc", "long.pdf", len(pages), chunks, pages)


class ScriptedLlm:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def chat(self, system, user, max_tokens=None, json_mode=False, **_kwargs):
        self.calls.append({"user": user, "max_tokens": max_tokens, "json_mode": json_mode})
        return self.replies.pop(0)


def test_compact_input_is_deterministic_bounded_and_records_cuts():
    paper = _long_paper()
    pre = build_pre(paper)
    text, cuts = compact_input(paper, pre)
    again, cuts_again = compact_input(paper, pre)
    assert (text, cuts) == (again, cuts_again)
    assert len(text) <= LOCAL_TEXT_LIMIT
    assert "[p.1]" in text and "[p.4]" in text
    truncated = {row["section"] for row in cuts if row["status"] == "truncated"}
    assert {"abstract", "method", "results"} <= truncated
    intro = next(row for row in cuts if row["section"] == "introduction")
    assert intro["kept"] == "tail" and intro["kept_chars"] < intro["total_chars"]
    assert "참고문헌" not in text  # reference pages are never fed to the reader


def test_compact_input_short_paper_is_complete_and_lists_missing(paper, pre):
    text, cuts = compact_input(paper, pre)
    assert not [row for row in cuts if row["status"] == "truncated"]
    for page in range(1, 6):
        assert "[p.%d]" % page in text
    no_method = dict(PAGES)
    no_method[3] = "응답자 특성은 다음과 같다."
    short = Paper("d", "d.pdf", 6, [], no_method)
    _, cuts = compact_input(short, build_pre(short))
    assert {"section": "method", "pages": [], "kept_chars": 0, "total_chars": 0,
            "status": "missing"} in cuts


def test_full_profile_distributes_excerpts_across_long_sections():
    excerpt = _clip_distributed([(1, "a" * 500), (2, "b" * 500), (3, "c" * 500)],
                                180, "balanced")
    assert len(excerpt) <= 180
    assert all("[p.%d]" % page in excerpt for page in (1, 2, 3))
    assert FULL_PLAN[0][0] == "front_matter"


def test_full_profile_includes_unknown_front_pages_and_distributes_all_sections():
    paper = _long_paper()
    pre = build_pre(paper)
    text, cuts = compact_input(paper, pre, limit=FULL_TEXT_LIMIT, plan=FULL_PLAN)
    # Synthetic PDFs often have no explicit section heading on their opening
    # pages; those pages still carry the title, question and abstract.
    assert "[p.1]" in text
    assert len(text) <= FULL_TEXT_LIMIT
    assert all(f"[p.{page}]" in text for page in range(1, 6))
    assert not any(row["section"] == "other" and row["status"] == "skipped"
                   for row in cuts)


def test_validate_reader_keeps_only_known_ids_and_real_pages(pre):
    raw = json.dumps({
        "map": {"question": "q [p.2]", "theory": "t", "design": "d",
                "findings": "f", "contribution": ""},
        "claims": [
            {"id": "X9", "text": "유효", "pages": [4], "support": ["C1", "S99"]},
            {"id": "X8", "text": "없는 페이지", "pages": [40], "support": ["C1"]},
            {"id": "X7", "text": "근거 없음", "pages": [4], "support": ["Z1"]},
            {"id": "X6", "text": "가설", "pages": [2], "support": ["H1", "R1"]},
        ],
        "field_hint": ["플랫폼·알고리즘", "platform-algorithm", "unknown", "news"],
        "summary": "요약",
    })
    result, errors, fatal = validate_reader(raw, pre, range(1, 7))
    assert not fatal
    assert [row["id"] for row in result["claims"]] == ["K1", "K2"]
    assert result["claims"][0]["support"] == ["C1"]
    assert result["claims"][1]["support"] == ["H1", "R1"]
    assert result["field_hint"] == ["platform-algorithm"]
    assert any("S99" in error for error in errors)
    assert any("pages 오류" in error for error in errors)
    assert any("map.contribution" in error for error in errors)


@pytest.mark.parametrize("raw", ["not json", '{"claims": []}', '{"map": {}, "claims": 3}'])
def test_validate_reader_fatal_shapes(raw, pre):
    assert validate_reader(raw, pre, range(1, 7))[2]


def test_validate_reader_extracts_json_from_cli_noise(pre):
    raw = "Sure, here it is:\n" + json.dumps(READER_REPLY, ensure_ascii=False) + "\nDone."
    result, _, fatal = validate_reader(raw, pre, range(1, 7))
    assert not fatal and len(result["claims"]) == 2


def test_reader_repairs_once_then_gives_up(paper, pre):
    good = json.dumps(READER_REPLY, ensure_ascii=False)
    llm = ScriptedLlm("garbage", good)
    result = ReaderAgent(llm).read(paper, pre)
    assert len(llm.calls) == 2 and result["llm_calls"] == 2
    assert "검증에 실패했다" in llm.calls[1]["user"]
    assert len(result["claims"]) == 2

    llm = ScriptedLlm("garbage", "still garbage", good)
    result = ReaderAgent(llm).read(paper, pre)
    assert len(llm.calls) == 2  # repair at most once
    assert result["claims"] == [] and result["map"]["question"] == ""
    assert any("사용 불가" in error for error in result["errors"])


def test_reader_reports_cli_timeout_as_failure_not_call_cap(paper, pre):
    class TimedOut(ScriptedLlm):
        def chat(self, *args, **kwargs):
            failure = RuntimeError("timed out")
            failure.reason = "timeout"
            raise failure

    result = ReaderAgent(TimedOut(), profile="full").read(paper, pre)
    assert result["failure"] == "timeout"
    assert any("호출 실패: timeout" in error for error in result["errors"])


def test_reader_profiles_and_cache(tmp_path):
    paper = _long_paper()
    pre = build_pre(paper)
    good = json.dumps(READER_REPLY, ensure_ascii=False)
    local = ScriptedLlm(good)
    result = ReaderAgent(local, profile="local").read(paper, pre, tmp_path / "r.json")
    assert local.calls[0]["max_tokens"] == 700 and local.calls[0]["json_mode"]
    assert result["input"]["profile"] == "local"
    assert result["input"]["text_chars"] <= LOCAL_TEXT_LIMIT
    assert "잘렸거나 없다" in local.calls[0]["user"]
    full = ScriptedLlm(good)
    result = ReaderAgent(full, profile="full").read(paper, pre)
    assert result["input"]["cuts"]
    assert result["input"]["text_chars"] <= FULL_TEXT_LIMIT
    assert "관련 섹션별 페이지 발췌" in full.calls[0]["user"]
    assert "Kohring, M., & Matthes" not in full.calls[0]["user"]
    cached = ScriptedLlm()
    assert ReaderAgent(cached).read(paper, pre, tmp_path / "r.json")["claims"]
    assert cached.calls == []
    with pytest.raises(ValueError):
        ReaderAgent(cached, profile="cloud")


def test_evidence_cards_use_literal_pre_quotes(paper, pre):
    result, _, _ = validate_reader(json.dumps(READER_REPLY, ensure_ascii=False),
                                   pre, range(1, 7))
    cards = evidence_cards(result, pre, paper)
    assert [card.claim_id for card in cards] == ["K1", "K2"]
    first = cards[0]
    assert isinstance(first, EvidenceCard) and first.page == 4
    assert first.evidence_text in " ".join(PAGES[4].split())
    assert first.evidence_type == "result" and first.chunk_id == "C004"
    assert first.confidence == "high"  # two support ids
    assert set(first.as_dict()) == {"claim_id", "claim_text", "evidence_text", "page",
                                    "section", "chunk_id", "confidence", "evidence_type"}


def test_rendered_dossier_keeps_field_line_and_evidence_index(paper, pre):
    result, _, _ = validate_reader(json.dumps(READER_REPLY, ensure_ascii=False),
                                   pre, range(1, 7))
    result["input"] = {"cuts": [{"section": "results", "pages": [4], "kept_chars": 10,
                                 "total_chars": 99, "status": "truncated"}]}
    dossier = render_dossier(result, paper.chunks)
    assert dossier.startswith("- 연구 분야: 플랫폼·알고리즘")
    assert classify_fields(dossier) == ("platform-algorithm",)
    assert "K1 알고리즘 추천 이용은 뉴스 신뢰를 높인다 [p.4] (근거: C1, S5)" in dossier
    assert "99자 중 10자만 읽음 [pp.4-4]" in dossier
    assert "[p.6]" in dossier  # page evidence index still appended


def test_pipeline_uses_one_reader_call_and_keeps_artifacts(tmp_path, monkeypatch):
    calls, run_dir, llm = run(
        tmp_path, "fast",
        lambda fn: monkeypatch.setattr("media_review.pipeline.create_backend", fn),
        lambda fake: monkeypatch.setattr(
            "media_review.literature.database.load_pdf", lambda *a, **k: fake),
    )
    prompts = "\n".join(llm.prompts)
    assert sum("'원고 분석가'" in prompt for prompt in llm.prompts) == 1
    assert "[[SOURCE:" not in prompts            # fact-card calls removed
    assert "근거 카드로 만들어라" not in prompts   # per-chunk claim calls removed
    assert "전역 논문 지도를 작성하라" not in prompts  # dossier call removed
    reading = json.loads((run_dir / "reader.json").read_text(encoding="utf-8"))
    assert reading["input"]["profile"] == "local" and reading["llm_calls"] == 1
    dossier = (run_dir / "global_dossier.md").read_text(encoding="utf-8")
    assert "연구 분야: 플랫폼·알고리즘" in dossier
    cards = json.loads((run_dir / "evidence_cards.json").read_text(encoding="utf-8"))
    assert [card["claim_id"] for card in cards] == ["K1", "K2"]
    selection = json.loads((run_dir / "field_selection.json").read_text(encoding="utf-8"))
    assert selection["hint"] == ["platform-algorithm"]
    final = (run_dir / "final_review.md").read_text(encoding="utf-8")
    assert "K1 [result] p.4" in final  # evidence-card digest reaches the report
