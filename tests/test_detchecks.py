import json

from media_review.agents import EditorAgent
from media_review.models import Chunk, Paper, ReviewArtifact
from media_review.preprocess import build_pre
from media_review.refcheck import check_references
from media_review.report_checks import render_automatic_checks
from media_review.statcheck import check_statistics


def test_statcheck_identifies_significance_flip_with_page_evidence():
    rows = check_statistics({1: "Results: t(10) = 3.50, p = .10."})
    assert len(rows) == 1
    assert rows[0]["check"] == "decision_error"
    assert rows[0]["severity"] == "important"
    assert rows[0]["pages"] == [1]
    assert rows[0]["evidence"].startswith("[p.1]")


def test_statcheck_supports_f_chi_square_r_and_z():
    page = ("F(1, 20) = 1.0, p = .001. \u03c7\u00b2(1) = 1.0, p = .001. "
            "r(20) = .2, p = .001. z = 1.8, p = .001.")
    rows = check_statistics({2: page})
    assert [row["kind"] for row in rows] == ["f", "chi2", "t", "z"]
    assert all(row["pages"] == [2] for row in rows)
    assert all(row["check"] == "decision_error" for row in rows)


def test_statcheck_honors_one_tailed_and_fullwidth_formatting():
    fullwidth = "\uff54\uff08\uff11\uff10\uff09\uff1d\uff13\uff0e\uff15\uff0c\uff50\uff1d\uff10\uff0e\uff11\uff10"
    rows = check_statistics({3: "One-tailed t(10)=2.5, p=.20; " + fullwidth})
    assert len(rows) == 2
    assert rows[0]["one_tailed"] is True
    assert rows[0]["check"] == "decision_error"
    assert rows[1]["check"] == "decision_error"


def test_statcheck_consistent_rounded_value_is_not_flagged():
    assert check_statistics({1: "t(10)=2.228, p=.05"}) == []


def test_refcheck_detects_missing_uncited_and_year_mismatch():
    pages = {
        1: "Introduction\nSmith (2020) and (김철수, 2022; Doe et al., 2019) discuss this.",
        2: "References\nSmith, J. (2020). A paper.\n김철수 (2021). Korean title.\nPark, S. (2018). Other work.",
    }
    rows = check_references(pages)
    kinds = [row["kind"] for row in rows]
    assert kinds.count("year_mismatch") == 1
    assert kinds.count("cited_but_missing") == 1
    assert kinds.count("listed_but_uncited") == 2
    assert all(row["evidence"].startswith("[p.") for row in rows)
    assert next(row for row in rows if row["kind"] == "cited_but_missing")["severity"] == "important"


def test_refcheck_skips_when_reference_section_is_not_found():
    assert check_references({1: "Introduction\nKim (2020) argues this."}) == []


def test_refcheck_handles_multiple_authors_suffixes_and_a_b_years():
    korean_author = "\\uAE40\\uC7AC\\uC6D0"
    pages = {
        1: "Body\n(Smith & Jones, 2020; Kim et al., 2021a; " + korean_author + ", 2022)",
        2: "References\nSmith, J., & Jones, A. (2020). Work.\n"
           "Kim, S. et al. (2021a). Work.\n" + korean_author + " (2022). Work.",
    }
    rows = check_references(pages)
    assert rows == []


def test_build_pre_wires_deterministic_checks_without_extra_calls():
    pages = {1: "Results\nt(10)=3.5, p=.10. Smith (2020) cited.",
             2: "References\nSmith, J. (2020). A paper."}
    chunks = [Chunk("C%d" % n, [n], text, {n: text}) for n, text in pages.items()]
    pre = build_pre(Paper("check", "synthetic.pdf", 2, chunks, pages))
    assert {row["kind"] for row in pre["automatic_checks"]} >= {"t", "cited_but_missing"} or any(
        row.get("check") == "decision_error" for row in pre["automatic_checks"])
    json.dumps(pre, ensure_ascii=False)


def test_automatic_checks_renderer_shows_severity_and_page_only():
    rendered = render_automatic_checks([
        {"id": "ST1", "severity": "important", "message": "결정 오류", "evidence": "[p.4] t(10)=3.5, p=.10"},
        {"id": "NO-PAGE", "severity": "important", "message": "drop", "evidence": "no citation"},
    ])
    assert "**중요** ST1" in rendered and "[p.4]" in rendered
    assert "NO-PAGE" not in rendered


def test_final_editorial_template_includes_automatic_checks():
    report = EditorAgent(object()).synthesize(
        "Synthetic dossier", [], ReviewArtifact("audit", "Audit", ""),
        pre={"automatic_checks": [{"id": "RF1", "kind": "cited_but_missing",
                                   "severity": "important", "evidence": "[p.1] Doe (2020)",
                                   "message": "missing reference"}]},
    )
    assert "# 자동 점검" in report.content
    assert "[p.1]" in report.content and "**중요**" in report.content


def test_refcheck_supports_vancouver_initials_and_skips_unknown_reference_layout():
    pages = {1: "Body\nDouek (2021) and Limaye et al. (2020) reported this.",
             2: "References\n1. Douek E: Public accountability and platforms. 2021; 4: 12-20.\n"
                "2. Limaye RJ, Sauer M, Ali J: Building trust. 2020; 8: 4-9."}
    assert check_references(pages) == []
    unknown = {1: "Body\nSmith (2020) cited.",
               2: "References\nSource material published for a broad audience."}
    assert check_references(unknown) == []


def test_refcheck_handles_wrapped_hyphenated_and_unicode_citations():
    pages = {
        1: ("Introduction\n(Goel & Gupta, 2020; Ashrafi-Rizi &\n"
            "Kazempour, 2020) and (Preo\u0163iuc-\nPietro et al ., 2016; "
            "Kleis Nielsen et al ., 2020)."),
        2: ("References\nGoel A, Gupta L: Social Media in COVID-19. 2020; 26.\n"
            "Ashrafi-Rizi H, Kazempour Z: Information Typology. 2020; 8.\n"
            "Preo\u0163iuc-Pietro D: Modelling. 2016; 9.\n"
            "Kleis Nielsen R, Kalogeropoulos A: News use. 2020; 5."),
    }
    assert check_references(pages) == []
