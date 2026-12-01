"""Absence evidence: '~이 보고되지 않았다' backed by a pre.json R* row, never a quote."""

import json

import pytest

import v2_stub
from media_review.agents.editor_agent import EditorAgent
from media_review.agents.reviewer_agents import ReviewerAgent
from media_review.dedup import dedup_rows
from media_review.models import Observation, ReviewArtifact
from media_review.observations import (
    SECTION_PRESENCE_CONFLICT, absence_claim_conflicts,
    classify_validation_error, render_observations, render_revisions,
    validate_observations, validate_revisions,
)
from media_review.preprocess import build_pre
from media_review.rules import collect_verification_targets
from media_review.trace import capture_attempt

PAGES = {1: "원문 근거 문장과 추가 설명"}
CHECKS = [
    {"id": "R3", "check": "reliability_value", "label": "신뢰도 값", "status": "present",
     "pages": [3]},
    {"id": "R4", "check": "factor_analysis", "label": "요인분석·타당도", "status": "absent",
     "pages": []},
]


def absence_row(check_id="R4", **changes):
    row = {"evidence_kind": "absence", "check_id": check_id, "severity": "minor",
           "claim": "타당도 검증이 보고되지 않았다", "impact": "측정 타당도를 판단할 수 없다",
           "action": "요인분석 결과를 보고한다", "confidence": "medium"}
    row.update(changes)
    return row


def check(rows, checks=CHECKS):
    return validate_observations(json.dumps({"observations": rows}, ensure_ascii=False),
                                 [1], PAGES[1], PAGES, checks)


def test_absent_check_passes_without_quote_or_page():
    rows, errors = check([absence_row()])
    assert errors == [] and len(rows) == 1
    obs = rows[0]
    assert obs.evidence_kind == "absence" and obs.check_id == "R4" and obs.pages == []
    assert obs.evidence_quote == "원고 전체에서 요인분석·타당도 보고 없음(자동 점검 R4)"
    assert obs.needs_human_check
    assert obs.as_dict()["check_id"] == "R4"
    assert "근거: 원고 전체에서 요인분석·타당도 보고 없음(자동 점검 R4)" in render_observations(rows)
    assert "사람 확인 필요" in render_observations(rows)


def test_model_supplied_quote_and_pages_are_ignored_for_absence():
    rows, errors = check([absence_row(evidence_quote="지어낸 문장", pages=[9])])
    assert errors == [] and rows[0].pages == []
    assert "지어낸" not in rows[0].evidence_quote


@pytest.mark.parametrize("check_id,category", [
    ("R3", "absence_contradicted"),      # present: the manuscript does report it
    ("R99", "absence_unknown_check"),    # not in the list
    (None, "absence_unknown_check"),
])
def test_present_or_unknown_check_is_rejected(check_id, category):
    rows, errors = check([absence_row(check_id=check_id)])
    assert rows == [] and len(errors) == 1
    assert classify_validation_error(errors[0]) == category


def test_absence_without_check_list_is_rejected():
    rows, errors = validate_observations(
        json.dumps({"observations": [absence_row()]}, ensure_ascii=False),
        [1], PAGES[1], PAGES)
    assert rows == [] and classify_validation_error(errors[0]) == "absence_unknown_check"


def test_absence_claim_is_checked_against_full_pages_without_source_recheck():
    pages = {
        10: "The discussion refers to Figure 4a and Figure 4b.",
        11: "Figure 4a. Most viewed videos.\nFigure 4b. Most commented videos.",
    }
    row = {"severity": "minor", "claim": "Figure 4 is missing from the manuscript",
           "pages": [10], "evidence_quote": "Figure 4a and Figure 4b",
           "impact": "The reader cannot see it.", "action": "Add the figure.",
           "confidence": "medium"}
    valid, errors = validate_observations(
        json.dumps({"observations": [row]}), [10], pages[10], pages, report_checks=[])
    assert valid == []
    assert classify_validation_error(errors[0]) == "absence_source_conflict"


def test_absence_claim_checks_reference_heading_and_alphabetic_entries():
    pages = {1: "References A-L\nA. Allen, J. (2022). Platform news.\n"
                "L. Lee, S. (2021). Media audiences."}
    assert absence_claim_conflicts("No references are present", pages)


def test_absence_claim_checks_body_mentions_when_claim_is_about_citation():
    pages = {1: "Figure 4a appears in the results. Figure 4a. Caption."}
    assert absence_claim_conflicts("Figure 4 is not referenced in the text", pages)


def test_missing_sections_in_excerpt_are_rejected_and_traced():
    pages = {
        1: "This paper examines news exposure among local participants.",
        4: "4 Methods\nCoding procedure and data collection",
        5: "5 Results\nThe first analysis shows a positive association.",
    }
    row = {
        "severity": "minor",
        "claim": "The methods and results sections are missing from the excerpt; text appears truncated.",
        "pages": [1],
        "evidence_quote": pages[1],
        "impact": "Readers cannot verify the reported analysis.",
        "action": "Provide the missing sections.",
        "confidence": "medium",
    }
    raw = json.dumps({"observations": [row]})
    valid, errors = validate_observations(raw, [1], pages[1], pages, report_checks=[])

    assert valid == []
    assert classify_validation_error(errors[0]) == SECTION_PRESENCE_CONFLICT
    trace = capture_attempt("reviewer_B", 1, "first", raw, [], errors, [1], pages[1])
    assert trace[0]["validation"]["status"] == "rejected"
    assert SECTION_PRESENCE_CONFLICT in trace[0]["validation"]["reasons"][0]


def test_missing_section_is_retained_when_full_text_has_no_section_heading():
    text = "This article examines news exposure among local participants."
    pages = {1: text}
    row = {
        "severity": "minor",
        "claim": "The methods section is missing from the manuscript.",
        "pages": [1],
        "evidence_quote": text,
        "impact": "The design cannot be evaluated.",
        "action": "Add a methods section.",
        "confidence": "medium",
    }
    valid, errors = validate_observations(
        json.dumps({"observations": [row]}), [1], text, pages, report_checks=[])

    assert errors == []
    assert len(valid) == 1


def test_major_is_lowered_to_minor_and_strength_is_refused():
    rows, errors = check([absence_row(severity="major")])
    assert errors == [] and rows[0].severity == "minor" and rows[0].needs_human_check
    rows, errors = check([absence_row(severity="strength")])
    assert rows == [] and classify_validation_error(errors[0]) == "absence_invalid"


def test_unknown_evidence_kind_is_rejected_and_required_fields_still_apply():
    rows, errors = check([absence_row(evidence_kind="vibes")])
    assert rows == [] and classify_validation_error(errors[0]) == "evidence_kind_invalid"
    rows, errors = check([absence_row(action="")])
    assert rows == [] and classify_validation_error(errors[0]) == "missing_field"


def test_quote_observations_are_unchanged():
    quote = {"severity": "major", "claim": "과장", "pages": [1],
             "evidence_quote": "원문 근거 문장", "impact": "영향", "action": "수정",
             "confidence": "high"}
    rows, errors = check([quote])
    assert errors == [] and rows[0].evidence_kind == "quote" and rows[0].severity == "major"
    assert set(rows[0].as_dict()) == set(quote)          # no new keys for quotes
    assert Observation(**rows[0].as_dict()) == rows[0]
    bad = dict(quote, evidence_quote="없는 문장")
    rows, errors = check([bad])
    assert rows == [] and classify_validation_error(errors[0]) == "quote_not_found"
    # an explicit kind of 'quote' behaves like the default
    rows, errors = check([dict(quote, evidence_kind="quote")])
    assert errors == [] and rows[0].evidence_kind == "quote"


def test_absence_id_differs_from_quote_id_and_survives_round_trip():
    rows, _ = check([absence_row(), absence_row(check_id="R4", claim="다른 표현")])
    assert rows[0].observation_id != rows[1].observation_id
    assert Observation(**rows[0].as_dict()).observation_id == rows[0].observation_id


# -- revisions ----------------------------------------------------------------

def observation(severity="major"):
    return Observation(severity, "과장된 결론", [1], "원문 근거 문장", "영향", "수정", "high")


def revision(obs, evidence, **changes):
    row = {
        "target": {"page": 1, "quote": "원문 근거 문장"},
        "problem_type": "missing_report", "domain": "effects_journalism",
        "reason": "타당도 검증 미보고", "revision_type": "rewrite",
        "proposed_text": "방법 절에 확인적 요인분석 결과를 한 문단으로 보고한다는 문장을 더한다",
        "priority": "important", "needs_human_judgment": False,
        "evidence": evidence, "needs_verification": False, "request": "",
        "linked_observation_ids": [obs.observation_id],
    }
    row.update(changes)
    return row


def validate(rows, obs, checks=CHECKS):
    return validate_revisions(json.dumps({"revisions": rows}, ensure_ascii=False),
                              PAGES, [obs], report_checks=checks)


ABSENT = {"kind": "absence", "check_id": "R4"}


def test_revision_with_absent_check_passes_and_is_flagged():
    obs = observation()
    rows, errors = validate([revision(obs, [ABSENT])], obs)
    assert errors == {} and len(rows) == 1
    row = rows[0]
    assert row["needs_human_judgment"] and row["needs_verification"]
    assert row["request"] == "저자에게 R4 보고 여부 확인 요청"
    assert row["evidence"] == [{
        "kind": "absence", "check_id": "R4", "citation": "자동 점검 R4",
        "quote": "원고 전체에서 요인분석·타당도 보고 없음(자동 점검 R4)"}]
    text = render_revisions(rows)
    assert "원고 전체에서 요인분석·타당도 보고 없음(자동 점검 R4)" in text
    assert "사람 확인 필요" in text


def test_revision_keeps_a_given_request_and_mixes_with_quote_evidence():
    obs = observation()
    mixed = [{"page": 1, "quote": "원문 근거 문장"}, ABSENT]
    rows, errors = validate([revision(obs, mixed, request="코더 2인 α를 알려 달라")], obs)
    assert errors == {} and rows[0]["request"] == "코더 2인 α를 알려 달라"
    assert rows[0]["evidence"][0]["citation"] == "[p.1]"


@pytest.mark.parametrize("evidence,category", [
    ([{"kind": "absence", "check_id": "R3"}], "absence_contradicted"),
    ([{"kind": "absence", "check_id": "R99"}], "absence_unknown_check"),
    ([{"kind": "absence"}], "absence_unknown_check"),
    ([{"kind": "other", "page": 1, "quote": "원문 근거 문장"}], "revision_quote_mismatch"),
    ([ABSENT, {"page": 1, "quote": "없는 문장"}], "revision_quote_mismatch"),
])
def test_revision_absence_failures(evidence, category):
    obs = observation()
    rows, errors = validate([revision(obs, evidence)], obs)
    assert rows == [] and errors == {category: 1}


def test_revision_absence_without_check_list_is_rejected():
    obs = observation()
    rows, errors = validate([revision(obs, [ABSENT])], obs, checks=None)
    assert rows == [] and errors == {"absence_unknown_check": 1}


def test_absence_revision_critical_is_lowered_to_important():
    obs = observation("major")          # a critical link would otherwise be allowed
    rows, errors = validate([revision(obs, [ABSENT], priority="critical")], obs)
    assert errors == {} and rows[0]["priority"] == "important"
    # a quote revision still keeps 'critical' and its own gate
    quote = [{"page": 1, "quote": "원문 근거 문장"}]
    rows, _ = validate([revision(obs, quote, priority="critical")], obs)
    assert rows[0]["priority"] == "critical" and "kind" not in rows[0]["evidence"][0]
    rows, errors = validate([revision(observation("minor"), quote, priority="critical")],
                            observation("minor"))
    assert errors == {"revision_priority_invalid": 1}


# -- reviewer B, dedup, verify targets, report ----------------------------------

class Scripted:
    def __init__(self, reply):
        self.reply, self.prompts = json.dumps(reply, ensure_ascii=False), []

    def chat(self, system, user, **_kwargs):
        self.prompts.append(user)
        return self.reply


@pytest.fixture
def pre():
    return build_pre(v2_stub.make_paper())


def test_reviewer_b_prompt_lists_absent_checks_and_validates_absence(pre):
    ids = {row["check"]: row["id"] for row in pre["report_checks"]}
    llm = Scripted({"observations": [
        {"lens": "methods", **absence_row(ids["irb"], claim="연구윤리 승인이 보고되지 않았다",
                                          severity="major", refs=[ids["irb"]])},
        {"lens": "methods", **absence_row(ids["scale_source"], claim="척도 출처 없음")},
    ]})
    agent = ReviewerAgent(llm, "B", mode="fast")
    outcome = agent.review(v2_stub.make_paper(), pre, {"claims": []})
    prompt = llm.prompts[0]
    assert "<부재 점검 목록>" in prompt and "%s IRB·연구윤리 승인" % ids["irb"] in prompt
    assert '"evidence_kind":"absence"' in prompt
    kept = [obs for _, obs, _ in outcome["rows"]]
    assert [o.check_id for o in kept] == [ids["irb"]]    # present check dropped
    assert kept[0].severity == "minor" and kept[0].pages == []
    assert agent.validation_failures[0]["category"] == "absence_contradicted"


def test_same_check_absences_merge_and_other_checks_stay_apart():
    def row(check_id, claim):
        return ("methods", Observation(
            "minor", claim, [], "원고 전체에서 x 보고 없음", "i", "a", "medium",
            "absence", check_id, True), [check_id])
    kept, merges = dedup_rows([row("R4", "타당도 검증 미보고"), row("R4", "타당도 검증 없음"),
                               row("R5", "주의 점검 미보고")])
    assert [r[1].check_id for r in kept] == ["R4", "R5"] and len(merges) == 1
    assert kept[0][1].evidence_kind == "absence" and kept[0][1].needs_human_check


def test_absence_is_not_a_verification_target():
    obs = Observation("verify", "미보고", [], "원고 전체에서 x 보고 없음", "i", "a", "low",
                      "absence", "R4", True)
    assert collect_verification_targets([ReviewArtifact("methods", "방법", "", observations=[obs])]) == []


def test_report_shows_absence_and_drops_duplicate_author_question(pre):
    absent = [r for r in pre["report_checks"] if r["status"] == "absent"]
    irb = next(r for r in absent if r["check"] == "irb")
    obs = Observation("minor", "연구윤리 승인이 보고되지 않았다", [],
                      "원고 전체에서 IRB·연구윤리 승인 보고 없음(자동 점검 %s)" % irb["id"],
                      "윤리 검토 여부 불명", "승인 번호를 기재한다", "medium",
                      "absence", irb["id"], True)

    class NoLLM:
        def chat(self, *args, **kwargs):
            raise AssertionError("no LLM in synthesize")

    reviews = [ReviewArtifact("methods", "방법·통계 분석가", "본문", observations=[obs])]
    audit = ReviewArtifact("adversarial_audit", "감사", "")
    content = EditorAgent(NoLLM()).synthesize("지도", reviews, audit, pre=pre).content
    assert "연구윤리 승인이 보고되지 않았다 [원고 전체]" in content
    assert "근거: 원고 전체에서 IRB·연구윤리 승인 보고 없음(자동 점검 %s)" % irb["id"] in content
    questions = content.split("# 저자에게 확인할 질문")[1].split("\n# ")[0]
    assert "%s IRB·연구윤리 승인:" % irb["id"] not in questions   # asked via the finding
    other = next(r for r in absent if r["check"] != "irb")
    assert "%s %s:" % (other["id"], other["label"]) in questions   # untouched checks stay
