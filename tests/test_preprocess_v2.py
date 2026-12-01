"""v2 stage 1: deterministic pre.json, report checks, template stages."""

import json

import pytest

from media_review.agents import EditorAgent, JournalRecommendationAgent, LiteratureSearchAgent
from media_review.evaluation import REQUIRED_SECTIONS
from media_review.fields import classify_fields
from media_review.journals import JournalCatalog
from media_review.models import Chunk, Observation, Paper, ReviewArtifact
from media_review.preprocess import PRE_VERSION, build_pre, extract_lit_queries, numeric_consistency_candidates
from media_review.report_checks import detect_designs, render_report_checks, run_report_checks

from v2_stub import PAGES, make_paper, run, setup_library, write_catalog


class NoLLM:
    def chat(self, *_args, **_kwargs):
        raise AssertionError("this stage must not call the LLM")


@pytest.fixture
def pre():
    return build_pre(make_paper())


def test_pre_extracts_ids_with_pages(pre):
    stats = {(row["kind"], row["page"]) for row in pre["stats"]}
    assert {("N", 3), ("alpha", 3), ("beta", 4), ("p", 4)} <= stats
    assert [row["id"] for row in pre["stats"]] == ["S%d" % i for i in range(1, len(pre["stats"]) + 1)]
    assert [(row["id"], row["page"]) for row in pre["hypotheses"]] == [("H1", 2), ("RQ1", 2)]
    assert pre["claim_candidates"] and all(row["id"].startswith("C") for row in pre["claim_candidates"])
    assert all(row["page"] != 6 for row in pre["claim_candidates"])  # references skipped
    sections = {row["name"] for row in pre["sections"]}
    assert {"theory", "method", "results", "references"} <= sections
    assert [row["page"] for row in pre["page_index"]] == list(PAGES)
    assert isinstance(pre["signals"], str)
    json.dumps(pre, ensure_ascii=False)  # serializable as pre.json


def test_numeric_consistency_candidate_matches_body_to_figure_or_appendix():
    pages = {
        1: "Results\nEach condition contains twelve (12) experimental realizations.",
        2: "Appendix\nTable A1: The supplementary protocol records 14 runs per condition.",
    }
    candidates = numeric_consistency_candidates(pages)
    assert len(candidates) == 1
    row = candidates[0]
    assert row["unit"] == "runs" and row["status"] == "candidate"
    assert row["main_text"][0]["value"] == 12
    assert row["table_figure_appendix"][0]["value"] == 14
    assert row["pages"] == [1, 2]


def test_numeric_consistency_candidate_does_not_flag_matching_counts_or_units():
    pages = {
        1: "Results\nThe study used 14 runs and 40 participants.",
        2: "Appendix\nFigure A1: 14 runs were included.",
    }
    assert numeric_consistency_candidates(pages) == []


def test_numeric_consistency_candidate_normalizes_n_as_sample_count():
    pages = {1: "Results\nN=338 respondents completed the study.",
             2: "Appendix\nTable A1: N = 336 participants included."}
    candidates = numeric_consistency_candidates(pages)
    assert len(candidates) == 1
    assert candidates[0]["unit"] == "participants"
    assert [row["value"] for row in candidates[0]["main_text"]] == [338]
    assert [row["value"] for row in candidates[0]["table_figure_appendix"]] == [336]


def test_build_pre_persists_numeric_consistency_candidates():
    pages = {1: "Results\nThe study used 12 runs.",
             2: "Appendix\nTable A1: The study used 14 runs."}
    chunks = [Chunk("C%d" % page, [page], text, {page: text})
              for page, text in pages.items()]
    pre = build_pre(Paper("numeric", "numeric.pdf", 2, chunks, pages))
    assert pre["numeric_consistency_candidates"][0]["pages"] == [1, 2]


def test_citations_are_matched_against_reference_list(pre):
    found = {row["author"]: row["in_references"] for row in pre["citations"]}
    assert found["Stroud"] is True and found["김철수"] is True
    assert found["Kohring"] is True  # "Kohring과 Matthes(2007)" keeps first author
    assert found["Smith"] is False


def test_rule_based_literature_queries(pre):
    queries = pre["lit_queries"]
    assert queries[:3] == ["알고리즘 추천", "뉴스 신뢰", "선택적 노출"]
    assert "뉴스 알고리즘 추천이 정치 신뢰에 미치는 영향" in queries
    assert any("알고리즘 추천 이용" in query for query in queries)
    assert len(queries) <= 8
    assert extract_lit_queries("") == []


def test_report_checks_survey_present_and_absent(pre):
    assert [row["design"] for row in pre["designs"]] == ["survey"]
    checks = {row["check"]: row for row in pre["report_checks"]}
    for name in ("scale_source", "scale_translation", "reliability_value", "collection_period"):
        assert checks[name]["status"] == "present" and checks[name]["pages"] == [3]
    for name in ("factor_analysis", "common_method_bias", "irb", "attention_check"):
        assert checks[name]["status"] == "absent" and checks[name]["pages"] == []
    assert "manipulation_check" not in checks  # experiment not detected
    assert checks["citation_reference"]["status"] == "absent"
    assert "Smith(2020)" in checks["citation_reference"]["evidence"]
    ids = [row["id"] for row in pre["report_checks"]]
    assert ids == ["R%d" % i for i in range(1, len(ids) + 1)]
    assert set(row["status"] for row in pre["report_checks"]) <= {"present", "absent"}


def test_report_checks_experiment_and_content_analysis():
    pages = {
        1: "실험 설계\n참가자는 처치 집단과 통제 집단에 무작위로 배정되었다. 자극물은 광고 두 편이다.",
        2: "조작 점검 결과 두 조건의 지각 차이가 유의했다. IRB 승인을 받았다.",
        3: "내용 분석\n두 명의 코더가 코딩북에 따라 기사를 분류했다. 코더 간 신뢰도는 Krippendorff α = .82였다.",
    }
    designs = detect_designs(pages)
    assert {"experiment", "content_analysis"} <= {row["design"] for row in designs}
    checks = {row["check"]: row for row in run_report_checks(pages, designs)}
    assert checks["random_assignment"]["pages"] == [1]
    assert checks["manipulation_check"]["pages"] == [2]
    assert checks["irb"]["pages"] == [2]
    assert checks["intercoder_reliability"]["pages"] == [3]
    assert checks["attention_check"]["status"] == "absent"
    text = render_report_checks(list(checks.values()))
    assert "[p.2]" in text and "찾지 못함" in text


def test_classify_fields_keywords_first_hint_only_on_tie():
    dossier = "- 연구 분야: 광고·마케팅 커뮤니케이션\n"
    manuscript = "플랫폼 알고리즘 추천과 뉴스 플랫폼"
    assert classify_fields(dossier, manuscript) == (
        "platform-algorithm", "media-effects-journalism")
    assert classify_fields(dossier, "분야 단서 없음") == ("advertising-marketing",)
    assert classify_fields(dossier, "광고 뉴스") == ("advertising-marketing",)  # tie -> hint
    assert classify_fields("", "광고 뉴스") == (
        "media-effects-journalism", "advertising-marketing")  # tie, no hint


def test_journal_recommendation_is_template_only(tmp_path):
    write_catalog(tmp_path / "catalog.json")
    artifact = JournalRecommendationAgent(
        NoLLM(), JournalCatalog(tmp_path / "catalog.json")
    ).review("지도", basis_text="algorithm news trust 연구")
    assert "Journal of News Trust" in artifact.content
    assert "JIF: 2.5 (기준연도 2025, 출처 https://example.org/jif)" in artifact.content
    assert artifact.metadata["ranked"] == ["j1"] and artifact.metadata["template"]
    empty = JournalRecommendationAgent(NoLLM(), JournalCatalog(tmp_path / "none.json"))
    assert "비어" in empty.review("지도").content


def test_literature_queries_cost_no_llm_call(tmp_path, monkeypatch):
    setup_library(tmp_path, lambda fake: monkeypatch.setattr(
        "media_review.literature.database.load_pdf", lambda *a, **k: fake))
    from media_review.literature import LiteratureStore

    class OneCall:
        calls = 0

        def chat(self, system, user, **_kwargs):
            OneCall.calls += 1
            assert "검색어" not in system
            return "요약 [문헌ID: lib1, p.1]"

    agent = LiteratureSearchAgent(OneCall(), LiteratureStore(tmp_path / "library"))
    hits = agent.search(["뉴스 신뢰"])
    assert hits and hits[0].document_id == "lib1"
    artifact, returned = agent.review("지도", queries=["뉴스 신뢰"], hits=hits)
    assert OneCall.calls == 1 and returned == hits
    assert artifact.metadata["queries"] == ["뉴스 신뢰"]


def test_synthesize_renders_template_without_llm(pre):
    major = Observation("major", "인과 표현이 설계를 넘는다", [4], "유의한 영향을 미쳤다",
                        "결론 과장", "인과 표현을 연관으로 고친다", "high")
    strength = Observation("strength", "척도 출처가 명확하다", [3], "번안하여 사용하였다",
                           "-", "-", "high")
    verify = Observation("verify", "표본 모집 경로", [1], "응답자 412명", "-", "-", "low")
    reviews = [ReviewArtifact("methods", "방법·통계 분석가", "본문",
                              observations=[major, strength, verify])]
    audit = ReviewArtifact("adversarial_audit", "반대심문 감사자", "감사 요지")
    final = EditorAgent(NoLLM()).synthesize(
        "논문 지도 [p.1]", reviews, audit, pre=pre)
    content = final.content
    headings = [line.lstrip("#").strip() for line in content.splitlines() if line.startswith("# ")]
    for section in REQUIRED_SECTIONS:
        assert any(section in heading for heading in headings), section
    assert "# 판정\n대폭 수정" in content
    assert "인과 표현이 설계를 넘는다 [p.4]" in content
    assert "H1: 알고리즘 추천 이용은" in content
    assert "IRB·연구윤리 승인: 원고 전체(참고문헌 제외)에서 보고를 찾지 못했다" in content
    dismissed = EditorAgent(NoLLM()).synthesize(
        "지도", reviews, audit, dismissed_ids=[major.observation_id], pre=pre)
    assert "# 판정\n소폭 수정" in dismissed.content
    assert "판정에서 제외된 관찰: 1건" in dismissed.content


@pytest.mark.parametrize("mode", ["fast", "balanced"])
def test_pipeline_writes_pre_json_and_drops_three_calls(tmp_path, monkeypatch, mode):
    calls, run_dir, llm = run(
        tmp_path, mode,
        lambda fn: monkeypatch.setattr("media_review.pipeline.create_backend", fn),
        lambda fake: monkeypatch.setattr(
            "media_review.literature.database.load_pdf", lambda *a, **k: fake),
    )
    pre = json.loads((run_dir / "pre.json").read_text(encoding="utf-8"))
    assert pre["version"] == PRE_VERSION and "numeric_consistency_candidates" in pre
    assert pre["lit_hits"] and pre["lit_hits"][0]["id"] == "L1"
    assert pre["journal_rank"][0]["journal_id"] == "j1"
    assert pre["report_checks"]
    prompts = "\n".join(llm.prompts)
    assert "검색어를 만든다" not in prompts      # literature query call removed
    assert "저널 적합도 추천 에이전트다" not in prompts  # journal call removed
    assert "총괄 편집자다" not in prompts          # editor synthesis call removed
    # Stub run of the same paper: bffdbf1 fast 20 / balanced 39; stage 1
    # (c4e728a) 17 / 36; stage 2 reader replaces facts+map+claims: 9 / 24;
    # stage 3 reviewers A/B(/C) replace specialists+literature+novelty: 4 / 5;
    # stage 4: this stub yields no observations, so the editorial reviewer
    # (audit+verify+disagreement+revisions) has nothing to judge: 3 / 4.
    assert calls == {"fast": 3, "balanced": 4}[mode]
    final = (run_dir / "final_review.md").read_text(encoding="utf-8")
    assert "# 판정\n" in final and "설계별 보고 점검표" in final
    selection = json.loads((run_dir / "field_selection.json").read_text(encoding="utf-8"))
    assert selection["source"] == "keywords"
    assert selection["auto"][0] in {"media-effects-journalism", "platform-algorithm"}
    result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    assert result["meta"]["llm_calls"] == calls


def test_counts_same_page_body_caption_and_analysis_sets():
    rows = numeric_consistency_candidates({1: "Results\nEach condition contains 12 runs.\nFigure 1: 14 runs per condition."})
    assert len(rows) == 1
    assert rows[0]["main_text"][0]["value"] == 12
    assert rows[0]["table_figure_appendix"][0]["value"] == 14
    assert not rows[0]["requires_alignment"]
    assert numeric_consistency_candidates({1: "Results\n12 runs per condition.",
                                          2: "Appendix\nFigure 1: 42 runs in total."}) == []
    rows = numeric_consistency_candidates({1: "Methods\nInitially recruited 338 participants.",
                                          2: "Results\nThe final dataset contains 336 participants."})
    assert rows[0]["requires_alignment"]


def test_run_id_column_counts_distinct_rows_not_maximum():
    rows = numeric_consistency_candidates({1: "Results\nThe study used 4 runs.",
                                          2: "Appendix\nRun ID | result\n1 | 0.2\n3 | 0.4\n3 | 0.5\n7 | 0.6"})
    assert rows[0]["table_figure_appendix"][0]["value"] == 3
    assert rows[0]["table_figure_appendix"][0]["run_ids"] == [1, 3, 7]


def test_count_context_does_not_compare_different_named_conditions():
    assert numeric_consistency_candidates({1: "Results\nCondition A has 12 runs.",
                                          2: "Appendix\nFigure 1: Condition B has 14 runs."}) == []
