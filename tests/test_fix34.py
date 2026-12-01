import json

from media_review.agents.reviewer_agents import (
    ReviewerAgent, input_coverage, reviewer_b_priority_pages,
)
from media_review.models import Paper
from media_review.observations import rematch_evidence_quote
from media_review.prompts import PROMPT_VERSION


def _paper(pages):
    return Paper("fix34", "synthetic.pdf", len(pages), [], pages)


def test_reviewer_b_prioritizes_protocol_outcome_and_qualitative_pages():
    pages = {
        1: "Introduction",
        2: "Methods\n" + ("Routine method description. " * 130),
        3: "Results\n" + ("Routine result description. " * 130),
        5: "Qualitative analysis procedure: we used open-coding to categorize each video.",
        8: "Secondary outcome definition: successful recruitment is measured at one month.",
        9: "References\nA bibliography entry.",
    }
    pre = {"sections": [
        {"name": "introduction", "start_page": 1, "end_page": 1},
        {"name": "method", "start_page": 2, "end_page": 2},
        {"name": "results", "start_page": 3, "end_page": 3},
        {"name": "discussion", "start_page": 4, "end_page": 8},
        {"name": "references", "start_page": 9, "end_page": 9},
    ]}
    paper = _paper(pages)
    agent = ReviewerAgent(None, "B", mode="fast", profile="local")
    inputs, _cuts = agent.inputs(paper, pre)
    selected_pages, text, _scope = inputs[0]
    assert reviewer_b_priority_pages(paper, pre) == [5, 8]
    assert 5 in selected_pages and 8 in selected_pages
    assert "Qualitative analysis procedure" in text
    assert "Secondary outcome definition" in text
    assert "References" not in text


def test_reviewer_b_full_input_obeys_configured_cap_and_preserves_priority_source_sentences():
    outcome = "The primary outcome was defined as successful recruitment at one month."
    qualitative = "Qualitative analysis used open-coding to classify each interview."
    pages = {
        1: "Methods. " + ("Routine procedures were documented. " * 300) + outcome,
        2: "Results. " + ("Numerical findings are described here. " * 350),
        3: "Qualitative analysis. " + qualitative,
    }
    paper = _paper(pages)
    pre = {"sections": [{"name": "method", "start_page": 1, "end_page": 3}]}
    agent = ReviewerAgent(None, "B", profile="full", max_input_chars=1600)
    rows, cuts = agent.inputs(paper, pre)
    selected, text, _scope = rows[0]
    assert len(text) <= 1600
    assert outcome in text and qualitative in text
    assert text.index(outcome) < text.index("[p.2]")
    assert "[p.1]" in text and "[p.3]" in text
    assert cuts


def test_reviewer_b_local_total_input_respects_config_without_exceeding_call_cap():
    paper = _paper({
        1: "Methods. Primary outcome: recruitment at one month. " + ("details. " * 200),
        2: "Results. " + ("result detail. " * 250),
        3: "Appendix Table A1: " + ("supplementary data. " * 100),
    })
    pre = {"sections": [{"name": "method", "start_page": 1, "end_page": 3}]}
    agent = ReviewerAgent(None, "B", mode="precise", profile="local", max_input_chars=1800)
    rows, _cuts = agent.inputs(paper, pre)
    assert len(rows) <= 4
    assert sum(len(text) for _pages, text, _scope in rows) <= 1800
    assert any("Primary outcome" in text for _pages, text, _scope in rows)


def test_quote_validation_rematches_to_full_page_and_records_recovery():
    phrase = "qualitatively open-coding data manually"
    paper = _paper({2: "Methods section with unrelated content.",
                    5: "The team reviewed videos and qualitatively open-coding data manually."})
    agent = ReviewerAgent(None, "B", mode="fast", profile="local")
    raw = json.dumps({"observations": [{
        "lens": "methods", "severity": "verify", "claim": "질적 코딩 절차를 확인한다",
        "pages": [2], "evidence_quote": phrase, "impact": "재현성",
        "action": "코딩 절차를 설명한다", "confidence": "medium", "refs": [],
    }]}, ensure_ascii=False)
    rows, _novelty, errors, fatal = agent.validate(
        raw, [2], "[p.2] Methods section with unrelated content.", paper, set(), {})
    assert len(rows) == 1 and not errors and not fatal
    assert rows[0][1].pages == [5] and rows[0][1].evidence_quote == phrase
    assert any(row["category"] == "citation_rematched" and row["recovered"]
               for row in agent.validation_failures)


def test_hpv_style_wrong_page_is_corrected_to_page_eight():
    phrase = "Primary outcome was HPV vaccine uptake at follow-up."
    paper = _paper({2: "Methods section unrelated to outcomes.",
                    8: "The primary outcome was HPV vaccine uptake at follow-up."})
    agent = ReviewerAgent(None, "B", mode="fast", profile="local")
    raw = json.dumps({"observations": [{
        "lens": "methods", "severity": "verify", "claim": "Verify the HPV outcome.",
        "pages": [2], "evidence_quote": phrase, "impact": "Outcome may be unclear.",
        "action": "Clarify the endpoint.", "confidence": "medium", "refs": [],
    }]})
    rows, _novelty, errors, fatal = agent.validate(
        raw, [2], "[p.2] Methods section unrelated to outcomes.", paper, set(), {})
    assert len(rows) == 1 and not errors and not fatal
    assert rows[0][1].pages == [8]
    assert rows[0][1].evidence_quote == "primary outcome was HPV vaccine uptake at follow-up."
    assert any(item["category"] == "citation_rematched" and item["new_page"] == 8
               for item in agent.validation_failures)


def test_unmatched_quote_is_dropped_and_trace_records_reason():
    paper = _paper({2: "Methods section with unrelated content.",
                    5: "A very different passage about interviews and recruitment."})
    agent = ReviewerAgent(None, "B", mode="fast", profile="local")
    raw = json.dumps({"observations": [{
        "lens": "methods", "severity": "verify", "claim": "절차 확인",
        "pages": [2], "evidence_quote": "completely invented evidence phrase with many words",
        "impact": "재현성", "action": "확인한다", "confidence": "medium", "refs": [],
    }]}, ensure_ascii=False)
    rows, _novelty, errors, _fatal = agent.validate(
        raw, [2], "[p.2] Methods section with unrelated content.", paper, set(), {})
    assert not rows and any("인용문이 입력에 없음" in error for error in errors)
    assert any(row["category"] == "citation_rematch_rejected" and not row["recovered"]
               for row in agent.validation_failures)


def test_fuzzy_quote_rematch_uses_source_excerpt_and_rejects_weak_match():
    source = {8: "The secondary outcome measured successful recruitment at one month."}
    match = rematch_evidence_quote("secondary outcome measured successfull recruitment at one month", source)
    assert match and match["page"] == 8
    assert match["quote"] == "secondary outcome measured successful recruitment at one month"
    assert rematch_evidence_quote("a completely unrelated claim about something else", source) is None


def test_prompt_version_invalidates_old_reviewer_cache():
    assert PROMPT_VERSION.endswith("-absence-v3-bfill-v1-recall2-v1")



def test_b_backfills_unrecognized_sections_without_references():
    paper = _paper({1: "Primary outcome was measured. " + "context " * 100,
                    2: "body two " * 500, 3: "body three " * 500,
                    4: "body four " * 500, 5: "REFERENCES ONLY " * 500})
    pre = {"sections": [{"name": "method", "start_page": 1, "end_page": 1},
                        {"name": "references", "start_page": 5, "end_page": 5}]}
    rows, _ = ReviewerAgent(None, "B", profile="full", max_input_chars=16000).inputs(paper, pre)
    text = rows[0][1]
    assert 8000 <= len(text) <= 16000
    assert "REFERENCES ONLY" not in text


def test_b_priority_page_is_complete_when_it_fits():
    source = "Primary outcome was measured. Other important details follow."
    paper = _paper({1: source})
    pre = {"sections": [{"name": "method", "start_page": 1, "end_page": 1}]}
    for profile in ("full", "local"):
        rows, _ = ReviewerAgent(None, "B", profile=profile).inputs(paper, pre)
        assert source in rows[0][1]


def test_full_input_expands_b_chunks_to_cover_all_21_nonreference_pages():
    pages = {page: ("Methods page %d. " % page) + ("synthetic detail. " * 195)
             for page in range(1, 22)}
    paper = _paper(pages)
    pre = {"sections": [{"name": "method", "start_page": 1, "end_page": 21}]}
    agent = ReviewerAgent(None, "B", profile="full", max_input_chars=16000,
                          full_input=True, full_input_b_max_chunks=4)

    rows, cuts = agent.inputs(paper, pre)
    coverage = input_coverage(paper, pre, [
        {"reviewer": "B", "pages": row_pages} for row_pages, _text, _scope in rows
    ])

    assert len(rows) == 6  # the previous cap of 4 would have omitted the final pages
    assert coverage["missing_pages"] == []
    assert set(coverage["reviewer_pages"]["B"]) == set(range(1, 22))
    assert not any(cut["status"] == "input_limit" for cut in cuts)
