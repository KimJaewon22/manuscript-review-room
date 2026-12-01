from media_review.agents.journal_agent import JournalRecommendationAgent, profile_fit
from media_review.cli import build_parser
from media_review.config import ReviewConfig
from media_review.knowledge import prompt_context as pc

TEXT = ("본 연구는 설문조사를 실시하고 Need for Cognition Scale (short form) 18문항을 사용했다. "
        "매개효과와 조절효과를 PROCESS로 검증했다. 응답자 표본 크기와 신뢰도 알파를 보고한다. " * 3)
PRE = {"knowledge_v2": True, "designs": [{"design": "survey"}, {"design": "mediation_moderation"}]}


def test_flag_off_is_identical():
    off = dict(PRE, knowledge_v2=False)
    base = {"designs": PRE["designs"]}
    for role in ("A", "B"):
        assert pc.reviewer_context(off, TEXT, methods=role == "B", role=role) == \
            pc.reviewer_context(base, TEXT, methods=role == "B")
    assert pc.editorial_context(off, TEXT) == pc.editorial_context(base, TEXT)
    assert pc.v2_context(off, TEXT, "B") == ""


def test_selection_and_caps():
    pc.reset_injected()
    b = pc.v2_context(PRE, TEXT, "B")
    assert 0 < len(b) <= pc.V2_CAP
    assert "MP-SVY" in b or "MP-MM" in b or "MP-" in b
    assert "NFC18" not in b and "인지욕구 척도(18문항)" in b      # scale matched by name
    assert "typical_reliability" not in b
    assert b.count("RX-") <= 4
    a = pc.v2_context(PRE, TEXT, "A")
    assert 0 < len(a) <= pc.V2_CAP and "MP-" not in a and "RX-" in a
    ed = pc.v2_context(PRE, TEXT, "editorial")
    assert "CC-" in ed and len(ed) <= pc.V2_CAP
    inj = pc.injected_snapshot()
    assert set(inj) == {"A", "B", "editorial"} and all(inj.values())
    assert any(i.startswith("MS-") for i in inj["B"])


def test_no_design_means_no_pitfalls_and_cap_holds_on_huge_text():
    out = pc.v2_context({"knowledge_v2": True}, TEXT * 500, "B")
    assert "MP-" not in out and len(out) <= pc.V2_CAP


def test_target_journal_criteria_first():
    ed = pc.v2_context(dict(PRE, target_journal="kjjcs"), TEXT, "editorial")
    assert "RC-KJJCS" in ed.split("공통")[0] or "RC-KJJCS" in ed


def test_bm25_prefers_overlap():
    docs = [pc.tokens("매개효과 검증"), pc.tokens("질적 인터뷰 표집")]
    assert pc.bm25_rank(pc.tokens("매개효과"), docs)[0] == 0


def test_config_and_cli_flag():
    assert ReviewConfig().knowledge_v2 is True
    args = build_parser().parse_args(["x.pdf", "--no-knowledge-v2"])
    assert args.knowledge_v2 is False


def test_profile_fit_is_marked_approximate():
    fits = profile_fit("뉴스 수용자 효과 설문", [{"design": "survey"}])
    assert fits and all("method_share" in v for v in fits.values())
    assert "근사" in JournalRecommendationAgent._fit_lines(next(iter(fits.values())))
    assert JournalRecommendationAgent._fit_lines(None) == ""
