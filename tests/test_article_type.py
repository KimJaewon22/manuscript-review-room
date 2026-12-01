"""Article-type detection, checklists and reviewer prompt selection (no LLM)."""

import pytest

from media_review.knowledge import load_article_type_checklists, prompt_context as pc
from media_review.preprocess import detect_article_type

EMP = {1: "청소년 SNS 이용과 우울\n초록 본 연구는 설문조사로 가설을 검증했다. 문헌 고찰을 거쳤다.",
       2: "연구 방법 표본 300명 t(298)=2.31, p=.021 F(2, 100)=4.5, p<.01 r=.32, p=.001",
       3: "연구 결과 분석 결과 H1 지지"}
EMP_SECTIONS = [{"name": "method", "start_page": 2, "end_page": 2},
                {"name": "results", "start_page": 3, "end_page": 3}]


def test_protocol_ko_and_en():
    ko = detect_article_type({1: "비만 청소년 개입 연구 프로토콜\n본 연구는 무작위 배정을 할 계획이다. 임상시험 등록 예정이다."})
    assert ko["type"] == "protocol" and ko["evidence"][0]["page"] == 1
    en = detect_article_type({1: "Study protocol for a randomised trial of X\nWe will recruit 200 adults. SPIRIT checklist."})
    assert en["type"] == "protocol" and en["confidence"] >= 0.5


@pytest.mark.parametrize("title,sub", [
    ("A systematic review of fake news interventions", "systematic"),
    ("A scoping review of media literacy", "scoping"),
    ("뉴스 소비 연구 동향: 메타분석", "meta_analysis"),
    ("디지털 저널리즘에 대한 문헌 고찰", "narrative")])
def test_review_subtypes(title, sub):
    out = detect_article_type({1: title + "\n검색 전략과 포함 및 배제 기준에 따라 문헌을 선별했다."})
    assert out["type"] == "review" and out["subtype"] == sub


def test_conceptual_methods_commentary():
    assert detect_article_type({1: "A conceptual framework of platform trust\nWe develop propositions and boundary conditions."})["type"] == "conceptual"
    assert detect_article_type({1: "개념적 논문: 알고리즘 신뢰 모형\n명제를 제안 모형으로 도출한다."})["type"] == "conceptual"
    assert detect_article_type({1: "A new estimator for panel data\nA methodological note with a simulation study (Monte Carlo)."})["type"] == "methods"
    assert detect_article_type({1: "Commentary: on newsroom automation\nA viewpoint essay."})["type"] == "commentary"


def test_empirical_with_literature_review_and_interview_protocol_stays_empirical():
    pages = dict(EMP)
    pages[1] += " Literature review follows. interview protocol, interview protocol."
    out = detect_article_type(pages, designs=[{"design": "survey"}], sections=EMP_SECTIONS)
    assert out["type"] == "empirical" and out["evidence"]


def test_method_and_results_sections_classify_empirical_without_design_keywords():
    out = detect_article_type(
        {1: "News exposure and public opinion", 2: "Methods\nWe collected responses." ,
         3: "Results\nThe analysis showed a difference."})
    assert out["type"] == "empirical" and out["evidence"][0]["cue"] == "structure"


def test_protocol_or_review_cues_prevent_empirical_structure_override():
    protocol = detect_article_type(
        {1: "Study protocol for a randomized trial", 2: "Methods", 3: "Results"},
        sections=EMP_SECTIONS)
    review = detect_article_type(
        {1: "Systematic review of platform research", 2: "Methods", 3: "Results"},
        sections=EMP_SECTIONS)
    assert protocol["type"] == "protocol"
    assert review["type"] == "review"


def test_unknown_when_unsure_and_empty():
    assert detect_article_type({1: "짧은 글. 아무 단서도 없다."})["type"] == "unknown"
    assert detect_article_type({})["type"] == "unknown"


def test_checklists_valid_and_sourced():
    items = load_article_type_checklists()
    assert {i["article_type"] for i in items} == {"protocol", "review", "conceptual"}
    assert all(i["source_url"].startswith("https://") and len(i["text"]) < 120 for i in items)
    sub = {i["id"] for i in load_article_type_checklists("review", "scoping")}
    assert "AT-REV-07" in sub and "AT-REV-06" not in sub and "AT-REV-11" not in sub
    assert "AT-REV-11" in {i["id"] for i in load_article_type_checklists("review", "narrative")}


def _pre(kind, sub="", conf=0.8, v2=True):
    return {"knowledge_v2": v2, "designs": [{"design": "survey"}],
            "article_type": {"type": kind, "subtype": sub, "confidence": conf, "evidence": []}}


def test_type_items_first_and_within_cap():
    pc.reset_injected()
    b = pc.v2_context(_pre("protocol"), "설문 text", "B")
    assert b.startswith("<논문 유형(protocol)") and "AT-PRO-04" in b and "이차 결과변수" in b
    assert len(b) <= pc.V2_CAP
    a = pc.v2_context(_pre("review", "scoping"), "text", "A")
    assert "AT-REV-02" in a and "AT-REV-03" not in a      # search strategy is a B item
    inj = pc.injected_snapshot()
    assert any(i.startswith("AT-PRO") for i in inj["B"]) and any(i.startswith("AT-REV") for i in inj["A"])
    c = pc.v2_context(_pre("conceptual"), "text", "A")
    assert "신규성" in c and "경계조건" in c


@pytest.mark.parametrize("pre", [_pre("empirical"), _pre("unknown"), _pre("protocol", conf=0.3),
                                 {"knowledge_v2": True}])
def test_no_type_block_for_empirical_unknown_lowconf(pre):
    assert "논문 유형" not in pc.v2_context(pre, "text", "B")


def test_flag_off_unchanged():
    assert pc.v2_context(_pre("protocol", v2=False), "text", "B") == ""
    off = _pre("protocol", v2=False)
    assert pc.reviewer_context(off, "text", methods=True, role="B") == pc.reviewer_context(
        {"designs": off["designs"]}, "text", methods=True)
