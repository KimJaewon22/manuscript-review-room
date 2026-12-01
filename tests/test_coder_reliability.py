"""Coder-agreement check: fires only on an explicit multi-coder procedure with no agreement
statistic anywhere in the manuscript, and says 'verify', never 'wrong'."""
from media_review.agents.minor_agent import deterministic_findings
from media_review.coder_reliability import detect_coder_reliability
from media_review.models import Chunk, Paper


def pages(*texts):
    return {i + 1: text for i, text in enumerate(texts)}


METHOD = ("Method\nWe analysed 412 news articles. Two coders independently coded each article "
          "using a codebook with eight categories. Disagreements were resolved by discussion.")


def test_independent_coding_without_any_agreement_statistic_is_flagged():
    rows = detect_coder_reliability(pages("Abstract\nA content analysis of news.", METHOD))
    assert len(rows) == 1
    row = rows[0]
    assert row.severity == "verify" and row.pages == [2] and row.confidence == "medium"
    assert "Two coders independently coded" in row.evidence_quote
    assert "원문에서 확인하지 못했다" in row.claim and "Krippendorff" in row.action


def test_reported_agreement_in_any_form_suppresses_the_warning():
    for sentence in ("Intercoder reliability was acceptable (Krippendorff's alpha = .82).",
                     "Cohen's kappa was 0.79 across all categories.",
                     "Percent agreement reached 91%, so kappa .85 was computed.",
                     "코더 간 신뢰도는 크리펜도르프 알파 .81로 양호했다."):
        assert detect_coder_reliability(pages(METHOD + " " + sentence)) == [], sentence


def test_a_reliability_term_without_a_value_also_counts_as_reported():
    # The author mentions the check; whether the number is there is a different finding.
    assert detect_coder_reliability(pages(METHOD + " Intercoder agreement was assessed.")) == []


def test_a_codebook_alone_does_not_establish_several_coders():
    assert detect_coder_reliability(pages(
        "Method\nOne researcher coded all posts with a codebook of six categories.")) == []


def test_compound_words_and_coding_technique_names_are_not_several_coders():
    # Sentence from a single-analyst thematic analysis that used to fire ("three" ... "coding").
    for sentence in (
        "the research incorporates applied thematic analysis (ATA), a three-stage process of: "
        "(1) qualitatively open-coding data manually; (2) then iteratively amalgamating codes",
        "A two-step procedure was used: axial-coding followed by selective coding by the author.",
        "The second-order coding scheme was developed inductively.",
    ):
        assert detect_coder_reliability(pages("Method\n" + sentence)) == [], sentence
    # The real multi-coder phrasings still fire.
    for sentence in ("Three coders coded the sample.", "A second coder coded 20% of the articles.",
                     "Two independent coders coded each post."):
        assert len(detect_coder_reliability(pages("Method\n" + sentence))) == 1, sentence


def test_no_coding_procedure_means_no_warning():
    assert detect_coder_reliability(pages("Method\nA survey of 300 students was conducted online.")) == []


def test_agreement_mentioned_only_in_the_reference_list_does_not_hide_the_gap():
    refs = "References\nKrippendorff, K. (2004). Content analysis. Sage. Kappa statistics in coding."
    rows = detect_coder_reliability(pages(METHOD, refs))
    assert len(rows) == 1 and rows[0].pages == [1]


def test_korean_manuscript_is_supported():
    text = "방법\n두 명의 코더가 독립적으로 코딩하였다. 불일치는 협의로 해결하였다."
    rows = detect_coder_reliability(pages(text))
    assert len(rows) == 1 and "독립" in rows[0].evidence_quote


def test_the_default_minor_pass_includes_it_first_and_the_quote_is_on_the_page():
    page_texts = pages("Abstract\nA content analysis.", METHOD)
    paper = Paper("doc", "doc.pdf", 2, [Chunk("C001", [1, 2], "\n".join(page_texts.values()), page_texts)],
                  dict(page_texts))
    rows = deterministic_findings(paper)
    assert rows and "코더 간 신뢰도" in rows[0].claim
    flat_page = " ".join(page_texts[rows[0].pages[0]].split())
    assert rows[0].evidence_quote in flat_page
