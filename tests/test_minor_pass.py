"""Minor-point pass: deterministic detectors, the optional LOW call, wiring."""

import json

import pytest

from media_review.agents import minor_agent
from media_review.agents.minor_agent import (
    MinorAgent, body_pages, deterministic_findings, detect_abbreviations,
    detect_duplicates, detect_figure_refs, detect_informal, detect_number_mismatch,
)
from media_review.cli import build_parser
from media_review.config import ReviewConfig
from media_review.models import Chunk, Observation, Paper
from media_review.model_tiers import stage_tier


def make(pages):
    chunks = [Chunk("C%03d" % p, [p], t, {p: t}) for p, t in pages.items()]
    return Paper("doc", "doc.pdf", len(pages), chunks, dict(pages))


PAGES = {
    1: "뉴스 신뢰 연구\n초록\n본 연구는 응답자 N = 512 을 대상으로 했다. 알고리즘 추천은 신뢰를 높였다(β = .35). "
       "주제어: 신뢰",
    2: "서론\n저는 이 문제가 중요하다고 생각한다. 이 연구는 SMQ 척도를 사용하여 뉴스 이용을 측정하였다. "
       "SMQ 점수는 높을수록 이용이 많음을 뜻한다.\n"
       "추천 알고리즘은 이용자가 접하는 뉴스의 범위와 순서를 바꾸어 다양한 정보에 대한 노출을 매개하고, "
       "이러한 노출은 뉴스 신뢰 형성과 정치적 태도에 영향을 주는 중요한 요인으로 작용한다고 알려져 있다.",
    3: "방법\n응답자는 N = 412이다. 추천 알고리즘은 이용자가 접하는 뉴스의 범위와 순서를 바꾸어 다양한 정보에 대한 노출을 매개하고, "
       "이러한 노출은 뉴스 신뢰 형성과 정치적 태도에 영향을 주는 중요한 요인으로 작용한다고 알려져 있다.\n"
       "표 1에 기술통계를, 표 3에 회귀분석을 제시한다.\n표 1. 기술통계\n그림 1. 모형",
    4: "결과\n알고리즘 이용은 신뢰에 영향을 미쳤다(β = .21, p < .01). 그림 2에서 보듯 차이가 있다.",
    5: "참고문헌\nStroud (2008). Media use.",
}


@pytest.fixture
def paper():
    return make(PAGES)


def test_body_pages_stop_at_reference_list(paper):
    assert sorted(body_pages(paper)) == [1, 2, 3, 4]


def test_long_duplicate_sentence_detected_with_both_pages(paper):
    rows = detect_duplicates(body_pages(paper))
    assert len(rows) == 1 and rows[0].pages == [2, 3] and rows[0].severity == "minor"
    assert "추천 알고리즘은 이용자가" in rows[0].evidence_quote


def test_undefined_abbreviation_only_when_never_defined(paper):
    rows = detect_abbreviations(body_pages(paper))
    assert len(rows) == 1 and "SMQ" in rows[0].claim
    defined = make({1: "서론\n소셜미디어 질문지(SMQ)를 썼다. SMQ 점수가 높다. SMQ 평균은 3이다."})
    assert detect_abbreviations(body_pages(defined)) == []
    common = make({1: "서론\nANOVA와 ANOVA 결과, SD와 SD."})
    assert detect_abbreviations(body_pages(common)) == []


def test_abstract_number_mismatch_is_major_and_numeric_equal_ignored(paper):
    rows = detect_number_mismatch(body_pages(paper))
    claims = " ".join(row.claim for row in rows)
    assert all(row.severity == "major" and row.pages == [1] for row in rows)
    assert "N(512)" in claims and "β(.35)" in claims
    same = make({1: "초록\n응답자 N = 412. β = .21 이었다. 주제어: 가", 3: "결과 N = 412, β = 0.21"})
    assert detect_number_mismatch(body_pages(same)) == []


def test_figure_reference_without_caption(paper):
    rows = detect_figure_refs(body_pages(paper), paper.page_texts)
    claims = sorted(row.claim for row in rows)
    assert len(rows) == 2 and "표 3" in claims[1] and "그림 2" in claims[0]
    no_captions = make({1: "표 2에 제시한다."})
    assert detect_figure_refs(body_pages(no_captions), no_captions.page_texts) == []


def test_figure_and_table_subcaptions_and_fig_abbreviation_are_present():
    doc = make({
        1: "The text refers to Figure 4a, Figure 4b, Fig. S1, and Table 2-1.",
        2: "Figure 4a. First panel.\nFigure 4b. Second panel.\n"
           "Fig. S1: Supplement.\nTable 2-1. Subtable.",
    })
    assert detect_figure_refs(body_pages(doc), doc.page_texts) == []


def test_first_person_and_informal(paper):
    rows = detect_informal(body_pages(paper))
    assert len(rows) == 1 and "저는" in rows[0].claim and rows[0].pages == [2]
    assert detect_informal(body_pages(make({1: "본 연구는 해요체를 쓰지 않는다. 그런데 참 좋았어요 ㅎㅎ"})))


def test_every_deterministic_quote_is_on_its_page(paper):
    rows = deterministic_findings(paper)
    assert rows
    for row in rows:
        flat = [" ".join(paper.page_texts[p].split()).lower() for p in row.pages]
        assert any(" ".join(row.evidence_quote.split()).lower() in text for text in flat), row.claim


def test_deterministic_default_excludes_weak_style_and_abbreviation_findings(paper):
    claims = [row.claim for row in deterministic_findings(paper)]
    assert not any("약어" in claim or "1인칭" in claim or "구어체" in claim for claim in claims)


def test_deterministic_findings_have_five_item_cap():
    long = ("이 연구는 플랫폼의 정보 노출 방식과 이용자의 판단에 미치는 영향을 분석하고, "
            "다양한 결과를 비교하여 그 차이를 설명하는 중요한 과정으로 구성되어 있다.")
    pages = {1: "초록 본 연구는 N = 1000 응답자를 분석했다. 주제어: 플랫폼",
             2: "방법 표본은 N = 500이며 표 7에 결과를 제시한다. " + long,
             3: "결과 그림 9와 표 8에 분석을 제시한다. " + long}
    assert len(deterministic_findings(make(pages))) <= 5


class Scripted:
    def __init__(self, reply):
        self.reply, self.calls = reply, []

    def chat(self, system, user, max_tokens=None, json_mode=False, **_):
        self.calls.append(user)
        return self.reply if isinstance(self.reply, str) else json.dumps(
            self.reply, ensure_ascii=False)


def row(claim, page, quote, severity="minor"):
    return {"severity": severity, "claim": claim, "pages": [page], "evidence_quote": quote,
            "impact": "영향", "action": "조치", "confidence": "high"}


def test_llm_call_is_one_and_verified(paper):
    llm = Scripted({"observations": [
        row("이상치 처리 미보고", 4, "알고리즘 이용은 신뢰에 영향을 미쳤다"),
        row("없는 인용", 4, "원고에 없는 문장입니다"),
        row("강점", 4, "차이가 있다", severity="strength"),
    ]})
    outcome = MinorAgent(llm, use_llm=True).review(paper)
    assert outcome["llm_calls"] == 1 and len(llm.calls) == 1
    assert outcome["llm"] == 1
    assert "이상치 처리 미보고" in [r.claim for r in outcome["rows"]]
    assert "없는 인용" not in [r.claim for r in outcome["rows"]]


def test_llm_chinese_rows_dropped_without_retry(paper):
    llm = Scripted({"observations": [
        row("这是一个关于数据的问题没有报告缺失值处理", 4, "알고리즘 이용은 신뢰에 영향을 미쳤다")]})
    outcome = MinorAgent(llm, use_llm=True).review(paper)
    assert outcome["llm"] == 0 and len(llm.calls) == 1


def test_no_llm_means_zero_calls(paper):
    llm = Scripted({"observations": []})
    outcome = MinorAgent(llm, use_llm=False).review(paper)
    assert llm.calls == [] and outcome["llm_calls"] == 0 and outcome["deterministic"] > 0


def test_garbage_llm_reply_adds_nothing(paper):
    outcome = MinorAgent(Scripted("not json"), use_llm=True).review(paper)
    assert outcome["llm"] == 0 and outcome["llm_calls"] == 1


def test_rows_similar_to_reviewer_findings_collapse(paper):
    det = deterministic_findings(paper)[0]
    twin = Observation(**det.as_dict())
    outcome = MinorAgent(None, use_llm=False).review(paper, [twin])
    assert all(r.evidence_quote != det.evidence_quote for r in outcome["rows"])


def test_artifact_renders_rows(paper):
    outcome = MinorAgent(None, use_llm=False).review(paper)
    artifact = MinorAgent(None).artifact(outcome)
    assert artifact.agent_id == "minor_pass" and artifact.observations == outcome["rows"]
    assert "[p." in artifact.content


def test_minor_llm_is_opt_in_and_cli_flag():
    assert ReviewConfig().minor_pass is True
    assert ReviewConfig().minor_pass_llm is False
    parser = build_parser()
    assert parser.parse_args(["x.pdf"]).minor_pass_llm is False
    assert parser.parse_args(["x.pdf", "--minor-pass-llm"]).minor_pass_llm is True


def test_stage_is_low_tier():
    assert stage_tier("minor_pass") == "low"


def test_call_limit_adds_one():
    from media_review.budget import call_limit
    assert call_limit("fast", "local", minor=True) == call_limit("fast", "local") + 1
    assert call_limit("fast", "local", override=5, minor=True) == 5


def test_pipeline_adds_one_call_and_merges_findings(tmp_path, monkeypatch):
    import v2_stub
    from media_review.pipeline import ReviewPipeline

    class Llm(v2_stub.StubLLM):
        def chat(self, system, user, max_tokens=None, json_mode=False, **kw):
            if "사소한 표기·보고 문제만" in user:
                self.prompts.append(user)
                return json.dumps({"observations": [row(
                    "이상치 처리 미보고", 4, "분석 결과 알고리즘 이용은 뉴스 신뢰에 유의한 영향을 미쳤다")]},
                    ensure_ascii=False)
            return super().chat(system, user, max_tokens, json_mode, **kw)

    def run(minor):
        llm = Llm()
        root = tmp_path / ("m" if minor else "n")
        root.mkdir()
        v2_stub.setup_library(root, lambda fake: monkeypatch.setattr(
            "media_review.literature.database.load_pdf", lambda *a, **k: fake))
        v2_stub.write_catalog(root / "catalog.json")
        monkeypatch.setattr("media_review.pipeline.create_backend", lambda _c: llm)
        config = ReviewConfig(
            output_root=root / "runs", library_root=root / "library",
            journal_catalog=root / "catalog.json", review_mode="fast",
            specialist_workers=1, fact_card_workers=1, minor_pass=True,
            minor_pass_llm=minor)
        config.output_root.mkdir()
        pipeline = ReviewPipeline(config)
        paper = v2_stub.make_paper()
        run_dir = config.output_root / paper.document_id
        run_dir.mkdir()
        (run_dir / "manifest.json").write_text(json.dumps({"page_count": paper.page_count}),
                                               encoding="utf-8")
        pipeline._review(paper, run_dir)
        return pipeline.llm_calls, llm, run_dir

    off_calls, _, _ = run(False)
    on_calls, llm, run_dir = run(True)
    assert on_calls == off_calls + 1
    assert any("사소한 표기·보고 문제만" in p for p in llm.prompts)
    assert list(run_dir.glob("**/minor_pass.json"))
    final = next(run_dir.glob("*/final_review.md")).read_text(encoding="utf-8")
    assert "이상치 처리 미보고" in final


def test_appendix_table_after_references_counts_as_present():
    """Table A1/A2 captions sit in an appendix after the reference list; the
    body mentions must not be reported as missing (influencer_audience_fit)."""
    doc = make({
        1: "초록\n본문은 Table A1 과 Table A2 를 참조한다. Table A3 도 언급한다.",
        2: "References\nStroud (2008). Media use.",
        3: "Appendix\nTable A1. Literature review.\nTable A2. Experimental conditions.",
    })
    rows = [row for row in deterministic_findings(doc) if "원고에 없음" in row.claim]
    assert [row.claim for row in rows] == ["표 a3을(를) 언급하나 해당 표이(가) 원고에 없음"]
