from concurrent.futures import ThreadPoolExecutor
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from ..llm import LocalOllama
from ..models import ABSENCE_KINDS, Chunk, ReviewArtifact
from ..dedup import group_report_rows
from ..prompts import BASE_SYSTEM, DOSSIER_PROMPT, FACT_CARD_PROMPT
from ..report_checks import render_automatic_checks, render_report_checks
from ..rules import (
    EVIDENCE_INDEX_HEADING, deterministic_decision, enforce_decision_section,
    page_evidence_index, strip_evidence_index,
)


class EditorAgent:
    """Builds shared context and produces the final evidence-weighted decision."""

    agent_id = "editor"
    title = "총괄 편집자"

    def __init__(self, llm: LocalOllama, fact_card_workers: int = 1,
                 fact_card_batch_size: int = 1):
        self.llm = llm
        self.fact_card_workers = max(1, fact_card_workers)
        self.fact_card_batch_size = max(1, fact_card_batch_size)

    def _fact_card_batch(self, chunks: List[Chunk], cache_dir: Optional[Path]) -> List[str]:
        if len(chunks) == 1:
            return [self._fact_card(chunks[0], cache_dir)]
        paths = [cache_dir / (chunk.chunk_id + ".md") for chunk in chunks] if cache_dir else []
        if paths and all(path.exists() for path in paths):
            return [path.read_text(encoding="utf-8") for path in paths]
        prompt = "Write one fact card for each source. Return exactly one block per ID, " \
                 "each starting with [[CARD:ID]] and ending with [[END:ID]].\n\n"
        prompt += "\n\n".join(
            "[[SOURCE:%s]]\n%s" % (chunk.chunk_id, FACT_CARD_PROMPT.format(
                citation=chunk.citation, chunk_id=chunk.chunk_id, text=chunk.text))
            for chunk in chunks
        )
        raw = self.llm.chat(BASE_SYSTEM, prompt, max_tokens=250 * len(chunks))
        cards = []
        for chunk in chunks:
            pattern = r"\[\[CARD:%s\]\](.*?)\[\[END:%s\]\]" % (
                re.escape(chunk.chunk_id), re.escape(chunk.chunk_id))
            matches = re.findall(pattern, raw, flags=re.DOTALL)
            if len(matches) != 1 or not matches[0].strip():
                return [self._fact_card(item, cache_dir) for item in chunks]
            cards.append(matches[0].strip())
        for path, card in zip(paths, cards):
            path.write_text(card, encoding="utf-8")
        return cards

    def _fact_card(self, chunk: Chunk, cache_dir: Optional[Path]) -> str:
        card_path = cache_dir / (chunk.chunk_id + ".md") if cache_dir else None
        if card_path and card_path.exists():
            return card_path.read_text(encoding="utf-8")
        card = self.llm.chat(
            BASE_SYSTEM,
            FACT_CARD_PROMPT.format(
                citation=chunk.citation,
                chunk_id=chunk.chunk_id,
                text=chunk.text,
            ),
            max_tokens=250,
        )
        if card_path:
            card_path.write_text(card, encoding="utf-8")
        return card

    def build_dossier(
        self, chunks: List[Chunk], cache_dir: Optional[Path] = None
    ) -> str:
        if cache_dir:
            cache_dir.mkdir(parents=True, exist_ok=True)
            dossier_path = cache_dir / "global_dossier.md"
            if dossier_path.exists():
                return dossier_path.read_text(encoding="utf-8")
        batches = [chunks[index:index + self.fact_card_batch_size]
                   for index in range(0, len(chunks), self.fact_card_batch_size)]
        worker_count = max(1, min(self.fact_card_workers, len(batches) or 1))
        if worker_count == 1:
            results = [self._fact_card_batch(batch, cache_dir) for batch in batches]
        else:
            # Chunks are read independently (each is its own prompt), and
            # ThreadPoolExecutor.map returns results in submission order, so
            # this cannot reorder or duplicate cards even when several
            # chunks finish out of order.
            with ThreadPoolExecutor(max_workers=worker_count) as executor:
                results = list(executor.map(
                    lambda batch: self._fact_card_batch(batch, cache_dir), batches))
        fact_cards = [card for result in results for card in result]
        cards = [
            "## %s %s\n%s" % (chunk.chunk_id, chunk.citation, card)
            for chunk, card in zip(chunks, fact_cards)
        ]
        dossier = self.llm.chat(
            BASE_SYSTEM,
            DOSSIER_PROMPT.format(cards="\n\n".join(cards)),
            max_tokens=900,
        )
        evidence_index = page_evidence_index(chunks)
        if evidence_index:
            dossier += (
                "\n\n%s\n"
                "아래 문구는 원문에서 직접 가져온 페이지별 탐색용 발췌다.\n"
                % EVIDENCE_INDEX_HEADING
                + evidence_index
            )
        if cache_dir:
            dossier_path.write_text(dossier, encoding="utf-8")
        return dossier

    @staticmethod
    def _pages(row) -> str:
        return " ".join("[p.%d]" % page for page in sorted(set(row.pages))) or "[원고 전체]"

    @classmethod
    def _line(cls, title: str, row, detail: bool = True) -> str:
        text = "%s: %s %s" % (title, row.claim, cls._pages(row))
        if detail:
            text += " — 근거: %s / 영향: %s / 수정: %s (확신도 %s)" % (
                row.evidence_quote if row.evidence_kind in ABSENCE_KINDS
                else "“%s”" % row.evidence_quote,
                row.impact, row.action, row.confidence)
        return "- " + text

    def synthesize(
        self, dossier: str, reviews: List[ReviewArtifact], audit: ReviewArtifact,
        evidence_cards: str = "", unresolved_disagreements: int = 0,
        dismissed_ids: Iterable[str] = (), pre: Optional[Dict[str, object]] = None,
    ) -> ReviewArtifact:
        """Render the final report from validated observations; no LLM call.

        The verdict is `deterministic_decision`, and every finding below is
        a validated Observation with its own page/quote, so the report can
        never cite something a specialist did not prove.
        """
        dismissed = set(dismissed_ids)
        pre = pre or {}
        majors, decision = deterministic_decision(
            reviews, unresolved_disagreements, dismissed
        )
        rows = [
            (review, row) for review in reviews for row in review.observations
            if row.observation_id not in dismissed
        ]
        rows, presentation_merges = group_report_rows(rows)
        major_rows = [(r, o) for r, o in rows
                      if o.severity == "major" and o.confidence in {"high", "medium"}]
        minor_rows = [(r, o) for r, o in rows
                      if o.severity == "minor" or (
                          o.severity == "major" and o.confidence not in {"high", "medium"})]
        strengths = [(r, o) for r, o in rows if o.severity == "strength"]
        verify_rows = [(r, o) for r, o in rows if o.severity == "verify"]
        checks = list(pre.get("report_checks", []))
        absent = [row for row in checks if row.get("status") == "absent"]

        def bullets(items, detail=True, empty="- 해당 관찰 없음"):
            return "\n".join(self._line(r.title, o, detail) for r, o in items) or empty

        summary = (
            "검증된 관찰 %d건(중대 %d, 경미 %d, 강점 %d, 확인 필요 %d)을 종합한 판정은 "
            "'%s'이다." % (len(rows), len(major_rows), len(minor_rows),
                          len(strengths), len(verify_rows), decision)
        )
        if major_rows:
            summary += " 핵심 문제: " + "; ".join(
                "%s %s" % (o.claim, self._pages(o)) for _, o in major_rows[:2]) + "."
        if strengths:
            summary += " 주요 강점: %s %s." % (
                strengths[0][1].claim, self._pages(strengths[0][1]))

        map_text = strip_evidence_index(dossier).strip()[:3000]
        novelty = next((r.content for r in reviews if r.agent_id == "novelty"), "")
        argument = [(r, o) for r, o in rows if r.agent_id in {"argument", "theory"}
                    and o.severity != "strength"]
        hypotheses = "\n".join(
            "- %s: %s [p.%d]" % (row["id"], row["text"], row["page"])
            for row in pre.get("hypotheses", [])
        )
        industry = [(r, o) for r, o in rows if r.agent_id == "industry"]
        questions = [self._line(r.title, o, False) + " — 원고에서 확인 필요"
                     for r, o in verify_rows]
        # An R* already raised as an absence finding is not asked a second time.
        raised = {o.check_id for _, o in rows if o.evidence_kind in ABSENCE_KINDS}
        questions += [
            "- %s %s: 원고 전체(참고문헌 제외)에서 보고를 찾지 못했다. 보고 여부를 확인해 달라."
            % (row["id"], row["label"]) for row in absent if row["id"] not in raised
        ]
        major_ids = {o.observation_id for _, o in major_rows}
        checklist = [
            "- [ ] (%s) %s %s" % ("중대" if o.observation_id in major_ids else "경미",
                                  o.action, self._pages(o))
            for _, o in major_rows + minor_rows
        ]
        author_actions = list(dict.fromkeys(
            "- [ ] %s %s" % (o.action, self._pages(o)) for _, o in major_rows + minor_rows
        ))
        basis = ["- " + item for item in majors] or ["- 검증된 중대 문제 없음"]
        basis.append(
            "- 규칙: 확신도 high/medium인 검증된 중대 문제 0건이면 소폭 수정, 1~2건이면 "
            "대폭 수정, 3건 이상이면 재검토 권고. 미해결 불일치가 있으면 최소 대폭 수정."
        )
        if dismissed:
            # Stated explicitly so the report cannot quietly resurrect a
            # finding a human already rejected as a "중대 수정 사항".
            basis.append(
                "- 사람 검토에서 이의가 제기되어 판정에서 제외된 관찰: %d건. "
                "이 항목들은 중대 수정 사항으로 다시 제시하지 않는다." % len(dismissed))
        confidence = "높음" if all(o.confidence == "high" for _, o in major_rows) else "보통"
        basis.append("- 확신도: %s (중대 문제의 관찰 확신도 기준)" % confidence)

        def joined(*parts):
            return "\n\n".join(part for part in parts if part)

        if presentation_merges:
            basis.append("- Cross-lens presentation grouping: %d known duplicate pairs; source observations and decision counts retained." % len(presentation_merges))
        sections = [
            ("총평", summary),
            ("논문 전체 논지와 기여", joined(
                map_text,
                "## 선행연구 대비\n" + novelty.strip()[:1500] if novelty.strip() else "",
                "## 근거 카드 요약\n" + evidence_cards if evidence_cards else "",
            )),
            ("연구질문-이론-방법-결과-결론 정합성", joined(
                "## 원고의 가설·연구문제(결정적 추출)\n" + hypotheses if hypotheses else "",
                "## 논증·이론 관찰\n" + bullets(argument),
            )),
            ("주요 강점", bullets(strengths, detail=False)),
            ("중대 수정 사항 (우선순위, 근거, 영향, 수정 방법)", bullets(major_rows)),
            ("경미한 수정 사항", bullets(minor_rows)),
            ("수정 우선순위 체크리스트", "\n".join(checklist) or "- 수정 항목 없음"),
            ("미디어 산업·정책적 함의의 타당성", bullets(industry)),
            ("저자에게 확인할 질문", "\n".join(questions) or "- 추가 질문 없음"),
            ("저자 수정 체크리스트", "\n".join(author_actions) or "- 수정 항목 없음"),
            ("판정", decision),
            ("판정 근거와 확신도", "\n".join(basis)),
            ("검토 범위 및 한계", joined(
                "이 판정은 원고 품질 평가이며 사실 검증이나 표절 검사 결과가 아니다. "
                "선행연구 비교는 로컬 선행연구 DB 안에서만 했다. 이 보고서는 검증을 통과한 "
                "관찰을 결정적 템플릿으로 조립했다.",
                "## 설계별 보고 점검표\n" + render_report_checks(checks) if checks else "",
                "## 반대심문 감사 요지\n" + audit.content.strip()[:1500]
                if audit.content.strip() else "",
            )),
            ("발표용 요약", summary),
        ]
        content = "\n\n".join("# %s\n%s" % (heading, body) for heading, body in sections)
        content += "\n\n# 자동 점검\n" + render_automatic_checks(pre.get("automatic_checks", []))
        content = enforce_decision_section(content, decision)
        return ReviewArtifact(self.agent_id, self.title, content,
                              {"template": True, "decision": decision})
