"""Editorial context-fit: deterministic drops/downgrades for findings that
demand things outside the manuscript's type, aim or population."""

import json

import pytest

from media_review.agents.editorial_agent import (
    EditorialAgent, context_fit, context_profile, context_note,
)
from media_review.models import Chunk, Observation, Paper, ReviewArtifact
from media_review.report_checks import term_defined_pages

EN_PAGES = {
    1: "Purpose: this study aims to test a rapid recruitment SWAT in two hospitals. "
       "In this protocol, 'retention' is defined as completing the final visit.",
    2: "We recruited 120 adults in Germany. The recruitment team used phone calls. "
       "Attrition was reported in Table 2.",
    3: "Discussion. The results apply to all trials of this size.",
}
KO_PAGES = {
    1: "본 연구의 목적은 국내 뉴스 이용자의 신뢰를 검증하는 것이다. 한국 성인 200명을 모집했다.",
    2: "본 연구에서 '신뢰'는 응답자가 뉴스를 믿는 정도로 정의한다.",
}


def make(pages):
    chunks = [Chunk("C%03d" % p, [p], "--- PAGE %d ---\n%s" % (p, t), {p: t})
              for p, t in pages.items()]
    return Paper("ctx", "ctx.pdf", len(pages), chunks, dict(pages), source_sha256="c" * 20)


def finding(claim, page=2, quote="The recruitment team used phone calls.",
            severity="major", action="조치", impact="영향", **extra):
    return Observation(severity, claim, [page], quote, impact, action, "high", **extra)


def numbered(*observations):
    review = ReviewArtifact("argument", "심사", "", {"lens": "argument"}, list(observations))
    return EditorialAgent.number([review])


def run(observations, pre, pages=EN_PAGES):
    return context_fit(numbered(*observations), pre, make(pages))


def test_theory_demand_downgraded_for_practical_type():
    decisions, _ = run([finding("실무 SWAT 논문에 이론적 프레임워크가 없다")],
                       {"article_type": "protocol"})
    assert decisions["O1"]["action"] == "downgrade"
    assert decisions["O1"]["rule"] == "theory_demand_for_practical"
    assert "[자동]" in decisions["O1"]["reason"]


@pytest.mark.parametrize("pre", [
    {},                                         # no type: unknown
    {"article_type": "unknown"},
    {"article_type": "empirical_theory_testing"},
    {"article_type": {"type": "theoretical"}},
    {"article_type": 7},                        # garbage is read as unknown
])
def test_theory_demand_kept_when_type_is_not_practical(pre):
    decisions, _ = run([finding("이론적 프레임워크가 없다")], pre)
    assert decisions == {}


def test_theory_demand_kept_when_manuscript_itself_claims_theory():
    pages = {**EN_PAGES, 2: "We extend agenda-setting theory to recruitment."}
    decisions, _ = run([finding("이론적 프레임워크가 약하다", quote="We extend agenda-setting theory")],
                       {"article_type": {"type": "practical_trial"}}, pages)
    assert decisions == {}


def test_practical_type_read_from_dict():
    decisions, _ = run([finding("theoretical framework is missing")],
                       {"article_type": {"type": "practical_trial"}})
    assert decisions["O1"]["action"] == "downgrade"


def test_korean_generalisation_is_not_filtered_without_manuscript_requirement():
    decisions, hints = run([finding("한국 이용자로 일반화하기 어렵다")], {})
    assert decisions == {} and hints == []


def test_korean_generalisation_kept_when_paper_mentions_korea():
    pages = {**EN_PAGES, 3: "A follow-up in Korea is planned."}
    decisions, _ = run([finding("한국 이용자로 일반화하기 어렵다")], {}, pages)
    assert decisions == {}


def test_korean_generalisation_kept_for_korean_manuscript():
    decisions, _ = run([finding("한국 이용자로 일반화하기 어렵다", page=1,
                                quote="한국 성인 200명을 모집했다")], {}, KO_PAGES)
    assert decisions == {}


def test_korean_generalisation_context_requires_an_explicit_manuscript_scope():
    pages = {**EN_PAGES, 1: "Purpose: this study aims to generalize these findings to Korea."}
    decisions, hints = run([finding("한국 이용자로 일반화하기 어렵다")], {}, pages)
    assert decisions == {}
    assert hints[0]["term"] == "원고의 한국 일반화 범위"


def test_korean_norm_dropped_without_korean_target_and_kept_with_one():
    obs = finding("국내 학술지 투고 규정에 맞지 않는다")
    assert run([obs], {})[0]["O1"]["rule"] == "korean_norm_without_korean_target"
    assert run([obs], {"journal_rank": [{"name": "한국언론학보"}]})[0] == {}
    assert run([obs], {"journal_rank": [{"name": "Korean Journal of Communication"}]})[0] == {}
    assert run([obs], {"journal_rank": [{"name": "Trials"}]})[0]["O1"]["action"] == "drop"


def test_unclaimed_generalisation_downgraded_for_practical_only():
    obs = finding("다른 병원으로 일반화하기 어렵다(외적 타당도)")
    assert run([obs], {"article_type": "case_report"})[0]["O1"]["action"] == "downgrade"
    assert run([obs], {})[0] == {}


def test_generalisation_kept_when_manuscript_overclaims():
    obs = finding("일반화 주장이 과도하다", page=3,
                  quote="The results apply to all trials of this size.")
    quote = "The results apply to all trials"
    pages = {**EN_PAGES, 3: "결과는 모든 임상시험에 일반화할 수 있다."}
    obs = finding("일반화 주장이 과도하다", page=3, quote="모든 임상시험에 일반화할 수 있다")
    assert run([obs], {"article_type": "protocol"}, pages)[0] == {}
    assert quote  # keep linter quiet about the English sample


def test_defined_term_flagged_undefined_is_dropped_with_page():
    obs = finding("'retention' 개념이 정의되지 않았다", page=2)
    decisions, _ = run([obs], {})
    assert decisions["O1"]["rule"] == "term_defined_in_manuscript"
    assert "p.1" in decisions["O1"]["reason"]


def test_truly_undefined_term_is_kept():
    decisions, _ = run([finding("'crowding' 개념이 정의되지 않았다")], {})
    assert decisions == {}


def test_plain_mention_is_not_a_definition():
    pages = {1: "We measured retention at day 30.", 2: "Retention was low."}
    assert term_defined_pages("retention", pages, [1, 2]) == []
    assert term_defined_pages("retention", {1: "Retention is defined as the final visit."}, [1]) == [1]


def test_missing_report_with_term_nearby_becomes_hint_not_drop():
    obs = finding("'Attrition' 보고가 누락되었다", page=2)
    decisions, hints = run([obs], {})
    assert decisions == {}
    assert hints and hints[0]["term"] == "Attrition" and hints[0]["pages"] == [2]
    note = context_note(context_profile({}, make(EN_PAGES)), hints)
    assert "O1" in note and "Attrition" in note


def test_missing_report_without_term_is_untouched():
    decisions, hints = run([finding("'Power' 계산 보고가 누락되었다")], {})
    assert decisions == {} and hints == []


def test_absence_finding_backed_by_check_is_never_overruled():
    obs = Observation("major", "이론적 프레임워크 보고 누락", [], "", "영향", "조치", "high",
                      evidence_kind="absence", check_id="R1")
    assert run([obs], {"article_type": "protocol"})[0] == {}


def test_skip_leaves_already_decided_findings_alone():
    obs = finding("이론적 프레임워크가 없다")
    fit, _ = context_fit(numbered(obs), {"article_type": "protocol"}, make(EN_PAGES), skip={"O1"})
    assert fit == {}


def test_apply_audit_downgrades_and_drops_automatically():
    keep = finding("표본 크기 근거가 없다")
    down = finding("이론적 프레임워크가 없다")
    drop = finding("한국 일반화가 어렵다")
    rows = numbered(keep, down, drop)
    review = ReviewArtifact("argument", "심사", "", {"lens": "argument"}, [keep, down, drop])
    fit, _ = context_fit(rows, {"article_type": "protocol"}, make(EN_PAGES))
    reviews, decisions = EditorialAgent.apply_audit([review], rows, {}, fit)
    kept = reviews[0].observations
    assert [o.claim for o in kept] == [keep.claim, down.claim, drop.claim]
    assert kept[0].confidence == "high" and kept[1].confidence == "low"
    assert {d["obs_id"]: d["action"] for d in decisions} == {"O2": "downgrade"}


class Scripted:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def chat(self, system, user, **kwargs):
        self.calls.append(user)
        return self.replies.pop(0)


def test_review_records_decisions_and_uses_one_call():
    keep = finding("표본 크기 근거가 없다")
    down = finding("이론적 프레임워크가 없다")
    drop = finding("한국 일반화가 어렵다")
    attr = finding("'Attrition' 보고가 누락되었다")
    review = ReviewArtifact("argument", "심사", "", {"lens": "argument"}, [keep, down, drop, attr])
    llm = Scripted(json.dumps({"audit": [], "verify": [], "disagreement": [], "revisions": []}))
    out = EditorialAgent(llm).review(make(EN_PAGES), {"article_type": "protocol"}, {}, [review], [], [])
    assert out["llm_calls"] == 1 and len(llm.calls) == 1
    assert {(r["obs_id"], r["action"], r["rule"]) for r in out["context_fit"]} == {
        ("O2", "downgrade", "theory_demand_for_practical"),
        ("O4", "hint", "term_present_nearby")}
    assert out["context_profile"]["article_type"] == "protocol"
    # decided findings are not shown to the model; the hint and context are
    prompt = llm.calls[0]
    assert "O2 [" not in prompt and "O3 [" in prompt and "O1 [" in prompt
    assert "<맥락 점검>" in prompt and "Attrition" in prompt
    assert [o.claim for o in out["reviews"][0].observations] == [
        keep.claim, down.claim, drop.claim, attr.claim]
    assert out["reviews"][0].observations[1].confidence == "low"
