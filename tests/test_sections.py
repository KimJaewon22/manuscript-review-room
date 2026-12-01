from media_review.models import Chunk, Paper
from media_review.sections import annotate_paper, detect_markers, detect_sections


PAGE_TEXTS = {
    1: "Abstract\n이 논문은 미디어 이용을 다룬다.",
    2: "1. 서론\n연구의 배경을 설명한다. RQ1: 이용은 무엇과 관련되는가?",
    3: "2. 이론적 배경\nH1: 이용과 만족은 정적 관계다. 프레이밍 이론을 다룬다.",
    4: "3. 연구방법\n표본은 300명이다. Table 1은 인구통계를 보여준다.",
    5: "4. 결과\n분석 결과는 유의미했다. Figure 1은 산점도다.",
    6: "5. 결론\n본 연구는 시사점을 제공한다.",
    7: "참고문헌\nSmith, J. (2020).",
}


def test_detect_sections_maps_pages_in_reading_order():
    spans = detect_sections(PAGE_TEXTS)
    names = [span.name for span in spans]
    assert names == [
        "abstract", "introduction", "theory", "method",
        "results", "conclusion", "references",
    ]
    assert spans[0].start_page == 1 and spans[0].end_page == 1
    assert spans[3].name == "method" and spans[3].start_page == 4


def test_pages_before_first_heading_are_unknown():
    spans = detect_sections({1: "표지 페이지, 제목만 있음.", 2: "Abstract\n요약."})
    assert spans[0].name == "unknown"
    assert spans[1].name == "abstract"


def test_detect_markers_finds_tables_figures_rq_and_hypotheses():
    markers = detect_markers(PAGE_TEXTS)
    kinds = {marker.kind for marker in markers}
    assert kinds == {"research_question", "hypothesis", "table", "figure"}
    table = next(m for m in markers if m.kind == "table")
    assert table.page == 4 and "Table 1" in table.label


def test_annotate_paper_sets_chunk_section_and_structure_map():
    chunks = [
        Chunk("C001", [1, 2], "표지+서론", {1: PAGE_TEXTS[1], 2: PAGE_TEXTS[2]}),
        Chunk("C002", [4], "방법", {4: PAGE_TEXTS[4]}),
    ]
    paper = Paper("doc1", "paper.pdf", len(PAGE_TEXTS), chunks, PAGE_TEXTS)

    structure_map = annotate_paper(paper)

    assert chunks[0].section == "abstract"
    assert chunks[1].section == "method"
    assert paper.sections and paper.sections[0]["name"] == "abstract"
    assert structure_map["page_section"]["4"] == "method"
    assert any(m["kind"] == "table" for m in structure_map["markers"])
