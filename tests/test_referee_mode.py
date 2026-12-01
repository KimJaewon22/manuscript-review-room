"""--referee-mode: omission findings, journal-referee role, verify only for outside information.

Fake backends only; no model call. The off-state hashes were taken from the prompts at the base commit.
The A/B prompt hashes also include the default recall-priority checklist.
"""
import hashlib
import json

import pytest

import v2_stub
from media_review import concern_checklist as cc
from media_review import prompts as P
from media_review.agents.reader_agent import ReaderAgent
from media_review.agents.reviewer_agents import ReviewerAgent
from media_review.cli import _config_from_args, build_parser
from media_review.dedup import dedup_rows
from media_review.models import Observation
from media_review.observations import classify_validation_error, render_observations, validate_observations
from media_review.omission_check import (
    OMISSION_TRUNCATED, find_in_source, omission_id, search_terms,
)
from media_review.pipeline import _cache_key, _effective_prompt_version
from media_review.preprocess import build_pre

READING = {"map": {}, "claims": []}
BASE_HASHES = {
    "A-v3=False": "2fee2a0360104542", "A-v3=True": "6011e91f216ef226",
    "B-v3=False": "f2fb1f811ef73beb", "B-v3=True": "d4b52484970f275d",
    "C-v3=False": "224d66336d09579f", "C-v3=True": "183f0deb2e3e4031",
    "BASE_SYSTEM": "1503b3ecd2729fcf", "READER_PROMPT": "800d4c1789df4d5a",
    "REVIEWER_PROMPT": "ffaa0b34a62f9562", "REVIEWER_PROMPT_V3": "ceefd5fbc0a99d58",
    "REVIEWER_REQUEST_CHECKLIST": "6085551dc478fc80", "REVIEWER_REQUEST_CHECKLIST_V3": "1838976e10a53299",
    "EDITORIAL_PROMPT_V3": "ec21ba8eab941f0d",
}


def _h(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _prompt(key, pre, **kwargs):
    return ReviewerAgent(None, key, mode="fast", profile="full", **kwargs)._prompt(
        pre, READING, "[p.1] source", "scope")


# -- off: nothing changes ---------------------------------------------------------------

@pytest.mark.parametrize("key", ["A", "B", "C"])
@pytest.mark.parametrize("v3", [False, True])
def test_off_reviewer_prompts_are_byte_identical_to_base(key, v3):
    base = {"prompt_v3": True} if v3 else {}
    off = _prompt(key, base)
    assert _h(off) == BASE_HASHES["%s-v3=%s" % (key, v3)]
    assert _prompt(key, dict(base, referee_mode=False)) == off
    assert "omission" not in off and "학술지 심사위원" not in off


def test_off_shared_templates_are_unchanged():
    for name in ("BASE_SYSTEM", "READER_PROMPT", "REVIEWER_PROMPT", "REVIEWER_PROMPT_V3",
                 "REVIEWER_REQUEST_CHECKLIST", "REVIEWER_REQUEST_CHECKLIST_V3", "EDITORIAL_PROMPT_V3"):
        assert _h(getattr(P, name)) == BASE_HASHES[name], name


def test_default_modes_are_on_and_no_flags_restore_old_config():
    cfg = _config_from_args(build_parser().parse_args(["paper.pdf"]))
    assert cfg.referee_mode is True and cfg.full_input is True
    assert _effective_prompt_version(cfg).endswith("-full-v1-ref-v1")
    default_same = _config_from_args(build_parser().parse_args(["paper.pdf", "--referee-mode", "--full-input"]))
    assert default_same == cfg
    old = _config_from_args(build_parser().parse_args(["paper.pdf", "--no-referee-mode", "--no-full-input"]))
    assert old.referee_mode is False and old.full_input is False
    assert "-ref-v1" not in _effective_prompt_version(old)
    assert "-full-v1" not in _effective_prompt_version(old)
    assert _cache_key(old) != _cache_key(cfg)


def test_concern_block_default_is_unchanged():
    items = cc.select_concerns((), path=cc.CHECKLIST_PATH.parent.parent.parent / "tests" / "fixtures"
                               / "concern_checklist_synthetic.json")
    assert cc.concern_block(items) == cc.concern_block(items, referee=False)
    assert "원고에서 근거를 찾지 못하면 쓰지 않는다" in cc.concern_block(items)


# -- on: prompt content -----------------------------------------------------------------

@pytest.mark.parametrize("key", ["A", "B"])
@pytest.mark.parametrize("v3", [False, True])
def test_on_prompt_has_referee_role_omission_rules_and_no_suppression(key, v3):
    pre = {"referee_mode": True, **({"prompt_v3": True} if v3 else {})}
    on = _prompt(key, pre)
    assert P.REFEREE_ROLE in on and P.REFEREE_OMISSION_RULES in on and P.REFEREE_SCOPE_NOTE in on
    assert P.SOURCE_SCOPE_NOTE not in on                         # '부재 지적 금지' is gone
    assert on.count(P.REFEREE_SCOPE_NOTE) == 1
    assert "확인되지 않으면 verify" not in on and "원고에서 확인되지 않으면 verify" not in on
    assert "verify는 판단에 원고 밖 정보" in on
    assert '"evidence_kind":"omission"' in on and "searched_sections" in on
    assert "[p.N] 인용 없는 항목은 버린다" not in on
    # accuracy rules stay
    assert "evidence_quote는" in on and "[p.N]" in on and "comparison_evidence" in on


def test_on_b_replaces_the_r_star_only_absence_rule():
    on = _prompt("B", {"referee_mode": True})
    assert P.REFEREE_B_ABSENCE_RULE in on
    assert "<부재 점검 목록>의 R*만" not in on and "자동 탈락한다. 부재 지적은" not in on
    assert "단순 미보고는 R*이면 absence, 그 밖이면 omission" in on
    assert "표본 크기·모집 경로·응답률·대표성, 각 방법과 사례 선정의 정당화" in on
    assert "표본 크기·모집 경로·응답률·대표성의 적정성" in on          # methods lens


def test_on_a_gets_purpose_ownership_and_korean_scope_only_when_relevant():
    on = _prompt("A", {"referee_mode": True})
    assert "연구 질문·목적의 명시 여부" in on and "명시 없음" in on
    industry = _prompt("A", {"referee_mode": True}, lens_only="theory")
    assert "한국 맥락 점검은 한국어 원고이거나" not in industry


def test_on_with_concern_checklist_turns_none_into_an_omission_finding():
    items = cc.select_concerns((), path=cc.CHECKLIST_PATH.parent.parent.parent / "tests" / "fixtures"
                               / "concern_checklist_synthetic.json")
    pre = {"referee_mode": True, "concern_checklist": items}
    for key in "AB":
        on = _prompt(key, pre)
        assert P.REFEREE_CONCERN_INTRO in on
        assert "원고에서 근거를 찾지 못하면 쓰지 않는다" not in on
        assert "누락 지적(evidence_kind=omission" in on
    assert "원고에서 근거를 찾지 못하면 쓰지 않는다" in _prompt("A", {"concern_checklist": items})


def test_on_sufficiency_block_allows_omission_and_limits_verify():
    from media_review.report_checks import sufficiency_questions
    pre = {"designs": [{"design": "survey"}]}
    text = "online survey"
    off = sufficiency_questions(pre, text)
    on = sufficiency_questions(dict(pre, referee_mode=True), text)
    if off:
        assert "evidence_kind=omission" in on and "evidence_kind=omission" not in off
        assert "R* absent가 아니면 absence로 만들지 않는다" not in on


def test_on_reader_must_not_invent_research_questions():
    assert P.REFEREE_READER_RULE not in P.READER_PROMPT
    on = P.referee_reader_template(P.READER_PROMPT)
    assert P.REFEREE_READER_RULE in on and "연구 질문 [p.N] 또는 명시 없음" in on
    assert on.replace(P.REFEREE_READER_RULE, "").replace(" 또는 명시 없음", "") == P.READER_PROMPT
    paper = v2_stub.make_paper()
    base_pre = build_pre(paper)
    off, _ = ReaderAgent(None, profile="full")._prompt(paper, base_pre)
    ref, _ = ReaderAgent(None, profile="full")._prompt(paper, dict(base_pre, referee_mode=True))
    assert _h(off.split("<전처리 목록>")[0]) != "" and P.REFEREE_READER_RULE not in off
    assert P.REFEREE_READER_RULE in ref and "명시 없음" in ref


# -- omission validation ----------------------------------------------------------------

PAGES = {1: "초록. 응답자 412명을 조사했다.", 2: "방법. 설문은 2023년에 수집했다. 문항은 5점 척도다.",
         3: "결과. 효과가 유의했다.", 4: "참고문헌\nKim (2020). 응답률 연구. Journal of Surveys."}


def omission(**changes):
    row = {"lens": "methods", "evidence_kind": "omission", "severity": "major",
           "claim": "표본의 대표성을 판단할 응답 특성이 보고되지 않았다",
           "searched_sections": [{"section": "방법", "pages": [1, 2]}],
           "search_terms": ["대표성", "representativeness"],
           "impact": "일반화 범위를 판단할 수 없다", "action": "방법 절에 표본 특성을 추가하라",
           "confidence": "medium"}
    row.update(changes)
    return row


def check(rows, pages=PAGES, full=True, allowed=(1, 2, 3)):
    source = "\n".join(pages[p] for p in allowed)
    return validate_observations(
        json.dumps({"observations": rows}, ensure_ascii=False), list(allowed), source,
        {p: pages[p] for p in allowed}, [], full_page_texts=pages if full else None)


def test_missing_item_becomes_a_checked_omission_observation():
    rows, errors = check([omission()])
    assert errors == [] and len(rows) == 1
    obs = rows[0]
    assert obs.evidence_kind == "omission" and obs.needs_human_check
    assert obs.severity == "minor"                                 # major is lowered like absence
    assert obs.pages == [1, 2] and obs.searched_sections == [{"section": "방법", "pages": [1, 2]}]
    assert obs.check_id == omission_id(obs.claim)
    assert "방법 (p.1, p.2)" in obs.evidence_quote and "미발견" in obs.evidence_quote
    out = render_observations(rows)
    assert "사람 확인 필요" in out and "방법 (p.1, p.2)" in out
    assert obs.as_dict()["searched_sections"] and obs.as_dict()["evidence_kind"] == "omission"


def test_omission_is_dropped_when_a_search_term_occurs_anywhere():
    # 'terms' live on a page the reviewer never saw (p.3) -> the whole-manuscript search catches it
    pages = {**PAGES, 3: "결과. 표본의 대표성은 확보되었다."}
    rows, errors = check([omission()], pages=pages)
    assert rows == [] and classify_validation_error(errors[0]) == "omission_present_in_source"
    assert "p.3" in errors[0]


def test_builtin_synonyms_catch_a_lazy_search_term_list():
    pages = {**PAGES, 3: "결과. 응답률은 62%였다."}
    row = omission(claim="응답률이 보고되지 않았다", search_terms=["zzz"])
    rows, errors = check([row], pages=pages)
    assert rows == [] and classify_validation_error(errors[0]) == "omission_present_in_source"
    assert "응답률" in search_terms(row)


def test_reference_list_does_not_count_as_the_manuscript_reporting_it():
    row = omission(claim="응답률이 보고되지 않았다", search_terms=["응답률"])
    rows, errors = check([row])                                    # p.4 cites a title with 응답률
    assert errors == [] and len(rows) == 1


@pytest.mark.parametrize("cue", [
    "입력에서 잘려 확인할 수 없다", "제공된 부분에서 확인되지 않는다", "발췌문에는 내용이 없다",
    "잘린 원고로는 확인 불가", "이 발췌에서는 보고되지 않았다", "현재 제공된 자료에서 확인할 수 없다",
    "not provided in the excerpt", "not visible in the provided portion", "input is truncated",
    "cannot be verified from the supplied excerpt", "the available pages are truncated",
    "only the provided extract was reviewed", "내용이 제공되지 않아 판단할 수 없다",
    "입력 일부만 제공되어 찾을 수 없다", "제공된 발췌에서 해당 항목이 보이지 않는다",
    "본문이 잘려 해당 근거를 확인할 수 없다", "the input text has been truncated",
    "cannot confirm this from the available text", "제공된 페이지에서 찾을 수 없어 확인이 어렵다",
])
def test_judge13_reported_truncation_false_positive_patterns_are_rejected(cue):
    # The legacy checker ignores the free-text explanation and would accept each
    # otherwise well-formed absence claim; the excerpt guard now rejects all 19.
    row = omission(claim="윤리 승인 근거가 보고되지 않았다",
                   search_terms=["missing-unique-term-" + str(len(cue))],
                   evidence_quote=cue)
    assert find_in_source(search_terms(row), PAGES) is None
    baseline_row = dict(row, evidence_quote="")
    _, baseline_error = check_omission_for_test(baseline_row)
    assert baseline_error is None
    rows, errors = check([row])
    assert rows == [] and errors and classify_validation_error(errors[0]) == OMISSION_TRUNCATED


def check_omission_for_test(row):
    from media_review.omission_check import check_omission
    return check_omission(row, (1, 2, 3), PAGES)


def test_genuine_absence_findings_without_truncation_cue_are_preserved():
    claims = [
        "표본 추출 기준이 보고되지 않았다", "윤리 승인 여부가 보고되지 않았다",
        "동의 절차가 보고되지 않았다", "응답률이 보고되지 않았다",
        "면담 언어가 보고되지 않았다", "자료 공개 정책이 보고되지 않았다",
        "코딩 절차가 보고되지 않았다",
    ]
    rows, errors = check([
        omission(claim=claim, search_terms=["unique-absent-term-%d" % i])
        for i, claim in enumerate(claims)
    ])
    assert errors == [] and len(rows) == len(claims)
    assert all(row.evidence_kind == "omission" for row in rows)


def test_truncation_based_verify_claim_is_also_dropped_with_reason():
    quote = "설문은 2023년에 수집했다."
    row = {
        "severity": "verify", "confidence": "medium", "evidence_kind": "quote",
        "claim": "윤리 승인 내용은 제공된 부분에서 확인할 수 없다",
        "impact": "입력 발췌가 잘려 판단하기 어렵다", "action": "원문 전체를 확인하라",
        "pages": [2], "evidence_quote": quote,
    }
    rows, errors = check([row])
    assert rows == [] and errors and classify_validation_error(errors[0]) == OMISSION_TRUNCATED


@pytest.mark.parametrize(("claim", "source"), [
    ("윤리 승인 절차가 보고되지 않았다", "윤리위원회에서 연구를 승인했다(승인번호 44)."),
    ("윤리 검토가 보고되지 않았다", "The protocol was approved by the university research ethics committee (approval no. 44)."),
    ("참여자 동의가 보고되지 않았다", "Participants provided written informed consent; verbal consent was waived."),
    ("연구대상 동의가 보고되지 않았다", "All participants gave assent and oral consent was obtained."),
    ("표집 경로가 보고되지 않았다", "Participants were recruited by purposive and snowball sampling."),
    ("표본 선정 기준이 보고되지 않았다", "Eligibility and inclusion criteria were applied before recruitment."),
])
def test_expanded_ethics_consent_and_sampling_synonyms(claim, source):
    row = omission(claim=claim, search_terms=["never-present-term"])
    rows, errors = check([row], pages={**PAGES, 3: "결과 및 주석. " + source})
    assert rows == [] and errors and classify_validation_error(errors[0]) == "omission_present_in_source"


def test_tables_appendices_and_declarations_are_searchable_but_references_are_not():
    pages = {
        1: "방법\n표 1 주석: IRB 승인번호 44, written consent was obtained.",
        2: "References\nEthics committee approval title in a cited article.",
        3: "Appendix A\nConvenience sampling was used.",
        4: "Declarations\nParticipants provided informed consent.",
    }
    assert find_in_source(["IRB"], pages) is not None
    assert find_in_source(["convenience sampling"], pages) is not None
    assert find_in_source(["informed consent"], pages) is not None
    assert find_in_source(["ethics committee"], pages) is None


@pytest.mark.parametrize("changes", [
    {"searched_sections": []},
    {"searched_sections": [{"section": "방법", "pages": [9]}]},       # page not in the input
    {"searched_sections": [{"section": "", "pages": [1]}]},
    {"searched_sections": "방법"},
    {"search_terms": [], "claim": "연구 설계의 정당화가 보고되지 않았다"},
])
def test_omission_needs_searched_sections_and_terms(changes):
    rows, errors = check([omission(**changes)])
    assert rows == [] and classify_validation_error(errors[0]) == "omission_invalid"


def test_omission_rejected_for_strength_and_when_mode_is_off():
    assert check([omission(severity="strength")])[0] == []
    rows, errors = check([omission()], full=False)
    assert rows == [] and classify_validation_error(errors[0]) == "evidence_kind_invalid"


def test_model_supplied_quote_pages_do_not_leak_into_the_observation():
    rows, _ = check([omission(evidence_quote="지어낸 문장", pages=[3])])
    assert "지어낸" not in rows[0].evidence_quote and rows[0].pages == [1, 2]


def test_same_omission_merges_and_stays_apart_from_other_claims():
    def row(claim):
        return ("methods", Observation("minor", claim, [1], "q", "i", "a", "medium", "omission",
                                       omission_id(claim), True), [])
    kept, merges = dedup_rows([row("응답률 미보고"), row("응답률 미보고"), row("면담 질문지 미제시")])
    assert len(kept) == 2 and len(merges) == 1
    assert kept[0][1].evidence_kind == "omission"


# -- reviewer end to end (fake backend) -------------------------------------------------

class _Scripted:
    def __init__(self, reply):
        self.reply, self.prompts, self.systems = json.dumps(reply, ensure_ascii=False), [], []

    def chat(self, system, user, **_kwargs):
        self.systems.append(system)
        self.prompts.append(user)
        return self.reply


@pytest.fixture
def pre():
    return build_pre(v2_stub.make_paper())


def _omission_reply(**changes):
    return {"observations": [dict(omission(searched_sections=[{"section": "연구 방법", "pages": [3]}],
                                           search_terms=["표본 대표성", "representative"],
                                           claim="표본의 대표성이 보고되지 않았다"), **changes)]}


@pytest.mark.parametrize("key", ["A", "B"])
def test_reviewer_keeps_omission_in_referee_mode(pre, key):
    llm = _Scripted(_omission_reply())
    agent = ReviewerAgent(llm, key, mode="fast")
    outcome = agent.review(v2_stub.make_paper(), dict(pre, referee_mode=True), {"claims": []})
    kept = [obs for _, obs, _ in outcome["rows"]]
    assert [o.evidence_kind for o in kept] == ["omission"] and kept[0].pages == [3]
    assert llm.systems[0] == P.REFEREE_BASE_SYSTEM and P.REFEREE_ROLE in llm.prompts[0]


def test_reviewer_drops_omission_the_manuscript_actually_reports(pre):
    llm = _Scripted(_omission_reply(claim="응답자 수가 보고되지 않았다", search_terms=["N = 412"]))
    agent = ReviewerAgent(llm, "B", mode="fast")
    outcome = agent.review(v2_stub.make_paper(), dict(pre, referee_mode=True), {"claims": []}, allow_repair=False)
    assert outcome["rows"] == []
    assert agent.validation_failures[0]["category"] == "omission_present_in_source"


def test_reviewer_off_mode_rejects_omission_and_uses_base_system(pre):
    llm = _Scripted(_omission_reply())
    agent = ReviewerAgent(llm, "B", mode="fast")
    outcome = agent.review(v2_stub.make_paper(), pre, {"claims": []}, allow_repair=False)
    assert outcome["rows"] == [] and llm.systems[0] == P.BASE_SYSTEM
    assert agent.validation_failures[0]["category"] == "evidence_kind_invalid"
