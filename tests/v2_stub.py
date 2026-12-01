"""Synthetic manuscript + stub LLM shared by the v2 stage-1 tests.

Kept free of pytest so the same stub can count calls on an older build.
"""

import json
import re
from datetime import date

PAGES = {
    1: "뉴스 알고리즘 추천이 정치 신뢰에 미치는 영향\n"
       "주제어: 알고리즘 추천, 뉴스 신뢰, 선택적 노출\n초록\n"
       "본 연구는 온라인 설문을 통해 응답자 412명의 뉴스 이용을 조사했다.",
    2: "이론적 배경\n선택적 노출 이론(Stroud, 2008)과 김철수(2019)의 논의를 따른다.\n"
       "H1: 알고리즘 추천 이용은 뉴스 신뢰에 정적인 영향을 미칠 것이다.\n"
       "RQ1: 플랫폼별 차이는 어떠한가?",
    3: "연구 방법\n설문은 2023년 5월에 수집하였다. 응답자는 N = 412이다. "
       "뉴스 신뢰 척도는 Kohring과 Matthes(2007)가 개발한 문항을 번안하여 사용하였다. "
       "신뢰도는 Cronbach's α = .87이었다.",
    4: "연구 결과\n분석 결과 알고리즘 이용은 뉴스 신뢰에 유의한 영향을 미쳤다(β = .21, p < .01). "
       "이는 추천이 신뢰를 높인다는 것을 보여준다.",
    5: "논의\n유튜브와 네이버 뉴스 플랫폼 이용자의 신뢰 차이는 저널리즘 실무에 시사점을 준다. "
       "(Smith et al., 2020)",
    6: "참고문헌\nStroud, N. J. (2008). Media use and political predispositions.\n"
       "김철수 (2019). 뉴스 신뢰 연구.\n"
       "Kohring, M., & Matthes, J. (2007). Trust in news media.",
}


def make_paper():
    from media_review.models import Chunk, Paper

    chunks = [
        Chunk("C%03d" % page, [page], "--- PAGE %d ---\n%s" % (page, text), {page: text})
        for page, text in PAGES.items()
    ]
    return Paper("v2doc", "v2.pdf", len(PAGES), chunks, dict(PAGES),
                 source_sha256="v2doc" * 4)


READER_REPLY = {
    "map": {"question": "알고리즘 추천 이용과 뉴스 신뢰 [p.2]",
            "theory": "선택적 노출 이론 [p.2]", "design": "온라인 설문 N=412 [p.3]",
            "findings": "추천 이용이 신뢰를 높임 [p.4]",
            "contribution": "플랫폼별 신뢰 차이의 실무 시사점 [p.5]"},
    "claims": [
        {"id": "K1", "text": "알고리즘 추천 이용은 뉴스 신뢰를 높인다", "pages": [4],
         "support": ["C1", "S5"]},
        {"id": "K2", "text": "추천 이용이 신뢰에 정적 영향을 준다는 가설", "pages": [2],
         "support": ["H1"]},
    ],
    "field_hint": ["platform-algorithm"],
    "summary": "설문으로 알고리즘 추천 이용과 뉴스 신뢰의 관계를 검증했다.",
}


class StubLLM:
    """Valid-but-empty outputs for every stage; records each prompt."""

    def __init__(self):
        self.prompts = []

    def chat(self, system, user, max_tokens=None, json_mode=False, **_kwargs):
        self.prompts.append(user)
        ids = re.findall(r"\[\[SOURCE:(C\d+)\]\]", user)
        if ids:
            return "\n".join("[[CARD:%s]]사실 %s [p.1][[END:%s]]" % (i, i, i) for i in ids)
        if json_mode and "'원고 분석가'" in user:
            return json.dumps(READER_REPLY, ensure_ascii=False)
        if json_mode:
            return json.dumps({"observations": [], "claims": [], "cards": [],
                               "revisions": [], "resolutions": []})
        return "- 연구 분야: 확인 필요\n논문 지도 [p.1]\n정치참여\n미디어 이용"


def write_catalog(path):
    path.write_text(json.dumps({"journals": [{
        "journal_id": "j1", "name": "Journal of News Trust",
        "publisher": "Pub", "scope": "news trust algorithm platform journalism",
        "indexing": ["SSCI"],
        "metrics": {"JIF": {"value": 2.5, "year": 2025,
                            "source_url": "https://example.org/jif"}},
        "constraints": {"word_limit": 8000},
        "recent_articles": [{"title": "Algorithmic news trust", "year": 2026}],
        "source_url": "https://example.org/j1",
        "checked_at": date.today().isoformat(),
    }]}), encoding="utf-8")


def setup_library(root, load_pdf_target):
    """Register one library paper; `load_pdf_target(fake)` patches load_pdf."""
    from media_review.literature import LiteratureStore
    from media_review.models import Chunk, Paper

    fake = Paper(
        document_id="lib1", source_name="lib.pdf", page_count=1,
        chunks=[Chunk("C001", [1], "알고리즘 추천과 뉴스 신뢰, 선택적 노출을 다룬 논문이다.")],
    )
    load_pdf_target(fake)
    pdf = root / "lib.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    store = LiteratureStore(root / "library")
    store.add(str(pdf), title="뉴스 신뢰 연구", year=2024)
    return store


def run(tmp_path, mode, create_backend_target, load_pdf_target, chief=False, target_journal=None,
        llm=None, **config_overrides):
    """Run the full pipeline on the synthetic paper; return (calls, run_dir, llm)."""
    from media_review.config import ReviewConfig
    from media_review.pipeline import ReviewPipeline

    setup_library(tmp_path, load_pdf_target)
    write_catalog(tmp_path / "catalog.json")
    llm = llm or StubLLM()
    create_backend_target(lambda _config: llm)
    config = ReviewConfig(
        output_root=tmp_path / "runs", library_root=tmp_path / "library",
        journal_catalog=tmp_path / "catalog.json", review_mode=mode,
        specialist_workers=1, fact_card_workers=1, chief=chief,
        target_journal=target_journal, **config_overrides,
    )
    config.output_root.mkdir()
    pipeline = ReviewPipeline(config)
    paper = make_paper()
    run_dir = config.output_root / paper.document_id
    run_dir.mkdir()
    (run_dir / "manifest.json").write_text(json.dumps({"page_count": paper.page_count}),
                                           encoding="utf-8")
    pipeline._review(paper, run_dir)
    return pipeline.llm_calls, run_dir / (mode + "-ollama"), llm
