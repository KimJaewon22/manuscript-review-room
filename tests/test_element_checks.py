from media_review.config import ReviewConfig
from media_review.element_checks import check_elements
from media_review.pipeline import _cache_key, _effective_prompt_version
from media_review.prompts import PROMPT_VERSION
from media_review.cli import _config_from_args, build_parser


def test_present_reporting_elements_are_not_flagged():
    pages = {
        1: "Abstract\nThe vaccine campaign reached 42% of adult respondents. Smith (2020) describes the approach.",
        2: ("Methods\nWe surveyed 120 participants. Research ethics committee approval was obtained and all participants gave informed consent. "
            "This study used quantitative content analysis; Cohen's kappa was 0.81."),
        3: "Results\nThe vaccine campaign reached 42% of adult respondents.",
        4: "References\nSmith, J. (2020). Example title. Journal, 1(2), 3-4.",
    }
    result = check_elements(pages, {"article_type": {"type": "empirical"}})
    assert result["findings"] == []
    assert result["checked"]["ethics_approval"]["present"]
    assert result["checked"]["sample_size"]["present"]
    assert result["checked"]["intercoder_reliability"]["present"]


def test_absent_elements_have_page_evidence_and_design_gates():
    pages = {
        1: "Abstract\nThe study examines public health communication.",
        2: "Methods\nWe surveyed adult participants using a questionnaire. The study used content analysis of articles.",
        3: "Results\nThe analysis found a relationship.",
        4: "References\n",
    }
    result = check_elements(pages, {"article_type": {"type": "empirical"}})
    checks = {row["check"]: row for row in result["findings"]}
    assert {"ethics_approval", "sample_size", "intercoder_reliability"} <= set(checks)
    for name in ("ethics_approval", "sample_size", "intercoder_reliability"):
        obs = checks[name]["observation"]
        assert obs.pages and obs.evidence_quote
        assert "p." in checks[name]["section"]
    qualitative = check_elements(
        {1: "Methods\nQualitative thematic interviews with participants.", 2: "Results\nThemes were identified."},
        {"article_type": {"type": "empirical"}, "designs": ["qualitative interview"]},
    )
    assert "intercoder_reliability" not in {
        row["check"] for row in qualitative["findings"]
    }
    sample = next(row for row in qualitative["findings"] if row["check"] == "sample_size")
    assert sample["observation"].confidence == "low"


def test_abstract_result_mismatch_and_missing_reference_are_grounded():
    pages = {
        1: "Abstract\nThe vaccine campaign reached 42% of adult respondents.",
        2: "Methods\nThe survey included participants; see Kim (2021).",
        3: "Results\nThe vaccine campaign reached 37% of adult respondents.",
        4: "References\nOther, A. (2019). Unrelated work.",
    }
    result = check_elements(pages, {"article_type": {"type": "empirical"}})
    checks = {row["check"]: row for row in result["findings"]}
    mismatch = checks["abstract_body_numeric_mismatch"]["observation"]
    assert mismatch.pages == [1, 3]
    assert "42%" in mismatch.evidence_quote and "37%" in mismatch.evidence_quote
    missing = checks["cited_reference_missing"]["observation"]
    assert missing.pages == [2] and "Kim" in missing.evidence_quote
    assert "Introduction" not in missing.evidence_quote


def test_author_year_reference_is_not_called_missing_when_surname_is_listed():
    pages = {
        1: "Abstract\nThe work follows Luther (2017).",
        2: "Methods\nA review was conducted.",
        3: "Results\nThe study reports findings.",
        4: "References\nLuther, J. (2017). A listed source. Journal, 3(2), 2-5.",
    }
    result = check_elements(pages, {"article_type": {"type": "empirical"}})
    assert not any(row["check"] == "cited_reference_missing" for row in result["findings"])


def test_feature_is_opt_in_and_versions_only_when_enabled():
    off = ReviewConfig(full_input=False, referee_mode=False)
    on = ReviewConfig(full_input=False, referee_mode=False, element_checks=True)
    base = PROMPT_VERSION + "-limitations-v1-dedup2-article-type-v2-minor-v2-journal-fit-v1"
    assert not off.element_checks
    assert _effective_prompt_version(off) == base + "-local-revisions-v1"
    assert _effective_prompt_version(on).endswith("-elem-v1")
    assert _cache_key(on) != _cache_key(off)
    assert "element-checks-v1" not in _cache_key(off)
    assert not _config_from_args(build_parser().parse_args([])).element_checks
    assert _config_from_args(build_parser().parse_args(["--element-checks"])).element_checks
