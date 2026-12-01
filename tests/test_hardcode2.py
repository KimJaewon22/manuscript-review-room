import re
from pathlib import Path

from media_review.agents.reviewer_agents import (
    ReviewerAgent, _candidate_checks_block, _hypothesis_stat_rows,
)
from media_review.models import Paper
from media_review.preprocess import build_pre


SAMPLES = Path(__file__).resolve().parent / "fixtures" / "synthetic"


def _sample(number):
    text = (SAMPLES / ("sample_%02d.md" % number)).read_text(encoding="utf-8")
    pages = {index: part.strip() for index, part in
             enumerate(re.split(r"=== PAGE ===\s*", text)[1:], start=1)}
    paper = Paper("sample-%02d" % number, "sample.pdf", len(pages), [], pages)
    return paper, build_pre(paper)


class NoModel:
    def __init__(self):
        self.prompts = []

    def chat(self, _system, prompt, **_kwargs):
        self.prompts.append(prompt)
        return '{"observations": []}'


def _all_pages_text(paper):
    return "\n".join("[p.%d]\n%s" % (page, paper.page_texts[page])
                     for page in sorted(paper.page_texts))


def test_synthetic_hs_absence_and_citation_candidate_counts():
    counts = []
    for number in (1, 2, 3):
        paper, pre = _sample(number)
        hs = _hypothesis_stat_rows(pre, {"claims": []}, _all_pages_text(paper))
        mismatches = [row for row in hs if row["inconsistency_candidate"]]
        absent = [row for row in pre["report_checks"] if row["status"] == "absent"]
        citations = [row for row in pre["citations"] if row["in_references"] is False]
        counts.append((len(mismatches), len(absent), len(citations)))
    assert counts == [(1, 0, 0), (0, 6, 0), (0, 0, 0)]

    sample1, pre1 = _sample(1)
    flagged = [row for row in _hypothesis_stat_rows(pre1, {}, _all_pages_text(sample1))
               if row["inconsistency_candidate"]]
    assert [(row["hypothesis_id"], row["stat_id"], row["p_value"])
            for row in flagged] == [("H2", "S4", "p=.21")]
    sample2, pre2 = _sample(2)
    absent_ids = {row["id"] for row in pre2["report_checks"] if row["status"] == "absent"}
    assert "R4" in absent_ids  # seeded missing manipulation check


def test_reviewer_prompt_has_hs_and_absence_candidates_without_extra_calls():
    paper, pre = _sample(1)
    llm = NoModel()
    outcome = ReviewerAgent(llm, "B", profile="full").review(
        paper, pre, {"map": {}, "claims": []})
    assert outcome["llm_calls"] == 1
    assert "<H-S 판정표" in llm.prompts[0]
    assert "H2 ↔ S4 (p=.21, 비유의)" in llm.prompts[0]
    assert "부분 지지" in llm.prompts[0]

    paper2, pre2 = _sample(2)
    assert "R4" in _candidate_checks_block(pre2, "B")
    assert "자동 확정 아님" in _candidate_checks_block(pre2, "B")


def test_citation_mismatch_candidate_is_given_to_literature_lens():
    paper, pre = _sample(1)
    pre["citations"] = [{"author": "Unknown Author", "year": "2021",
                         "page": 2, "in_references": False}]
    llm = NoModel()
    ReviewerAgent(llm, "A", profile="full").review(
        paper, pre, {"map": {}, "claims": []})
    assert "Unknown Author (2021), [p.2]" in llm.prompts[0]
    assert "확인 후보" in llm.prompts[0]


def test_full_profile_uses_reviewer_sections_and_records_input_reduction():
    paper, pre = _sample(1)
    llm = NoModel()
    outcome = ReviewerAgent(llm, "B", profile="full").review(
        paper, pre, {"map": {}, "claims": []})
    input_metrics = outcome["input"]
    assert input_metrics["pages"] == [1, 2, 3, 4, 5]
    assert input_metrics["selected_text_chars"] > 0
    assert input_metrics["reduction_rate"] <= 1
    assert "\n[p.2]\n" in llm.prompts[0]


def test_p_value_threshold_only_marks_unambiguous_significance():
    from media_review.agents.reviewer_agents import _p_significance

    assert _p_significance("p<.01") is True
    assert _p_significance("p=.21") is False
    assert _p_significance("p>.001") is None
