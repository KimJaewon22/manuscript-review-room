from media_review.agents.reviewer_agents import select_pages
from media_review.documents import _repair_replacement_chars
from media_review.models import Paper
from media_review.observations import (
    absence_claim_conflicts,
    section_absence_conflicts,
)
from media_review.sections import annotate_paper, detect_markers


def test_replacement_glyph_recovery_restores_table_caption_marker():
    broken = "T\ufffdbl\ufffd 2. Sample profile."
    assert not detect_markers({1: broken})
    pages = _repair_replacement_chars([broken])

    assert pages == ["Table 2. Sample profile."]
    assert [(marker.kind, marker.label, marker.page)
            for marker in detect_markers({1: pages[0]})] == [("table", "Table 2", 1)]
    assert absence_claim_conflicts("Table 2 is missing.", {1: pages[0]})


def test_repeated_broken_heading_layer_is_repaired_once():
    pages = _repair_replacement_chars([
        "3 M\ufffdthodsM\ufffdthods", "4 R\ufffdsultsR\ufffdsults",
    ])

    assert pages == ["3 Methods", "4 Results"]


def test_pubmed_abstract_link_is_not_a_heading_and_title_page_is_kept():
    paper = Paper(
        "synthetic-document", "paper.pdf", 3,
        page_texts={
            1: "RESEARCH ARTICLE\nA study title",
            2: "PubMed Abstract | Publisher Full Text",
            3: "Introduction\nStudy text",
        },
    )
    structure = annotate_paper(paper)

    assert structure["page_section"]["2"] == "unknown"
    pages = select_pages(paper, structure, ("abstract", "introduction"))
    assert 1 in pages
    assert 2 not in pages
    assert 3 in pages


def test_abstract_absence_claim_is_blocked_when_full_text_has_abstract():
    assert section_absence_conflicts(
        "No abstract was provided.",
        {1: "Abstract\nThis study examines vaccine attitudes."},
    ) == ["abstract"]


def test_abstract_absence_claim_survives_when_no_abstract_heading_exists():
    assert section_absence_conflicts(
        "No abstract was provided.",
        {1: "RESEARCH ARTICLE\nTitle", 2: "Introduction\nStudy text"},
    ) == []
