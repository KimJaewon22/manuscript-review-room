import hashlib
from dataclasses import dataclass, field
from typing import Dict, List


# Observations backed by a deterministic check instead of a quote (no source quote/page of their own).
ABSENCE_KINDS = frozenset({"absence", "omission"})


@dataclass
class Observation:
    severity: str
    claim: str
    pages: List[int]
    evidence_quote: str
    impact: str
    action: str
    confidence: str
    # Absence evidence: no quote exists; `check_id` names the pre.json R*
    # row (status=absent) that backs the claim. Quote observations keep the
    # defaults and their dict form is unchanged.
    evidence_kind: str = "quote"
    check_id: str = ""
    needs_human_check: bool = False
    # kind=omission only (--referee-mode): [{"section": str, "pages": [int]}] the reviewer searched.
    searched_sections: List[dict] = field(default_factory=list)

    @property
    def observation_id(self) -> str:
        """Stable content-derived id so a human verdict recorded against one
        finding still matches the same finding on a later run. Derived from
        the fields a rerun reproduces (severity/claim/quote/pages) and never
        stored in as_dict(), which must stay constructor-compatible."""
        basis = ("absence:" + self.check_id if self.evidence_kind in ABSENCE_KINDS
                 else " ".join(self.evidence_quote.casefold().split()))
        canonical = "|".join((
            self.severity,
            " ".join(self.claim.casefold().split()),
            basis,
            ",".join(str(page) for page in sorted(set(self.pages))),
        ))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]

    def as_dict(self) -> Dict[str, object]:
        row = {
            "severity": self.severity,
            "claim": self.claim,
            "pages": self.pages,
            "evidence_quote": self.evidence_quote,
            "impact": self.impact,
            "action": self.action,
            "confidence": self.confidence,
        }
        if self.evidence_kind in ABSENCE_KINDS:
            row.update(evidence_kind=self.evidence_kind, check_id=self.check_id,
                       needs_human_check=self.needs_human_check)
            if self.searched_sections:
                row["searched_sections"] = self.searched_sections
        return row


@dataclass
class Chunk:
    chunk_id: str
    pages: List[int]
    text: str
    page_texts: Dict[int, str] = field(default_factory=dict)
    section: str = ""

    @property
    def citation(self) -> str:
        if len(self.pages) == 1:
            return "[p.%d]" % self.pages[0]
        return "[pp.%d-%d]" % (self.pages[0], self.pages[-1])


@dataclass
class Paper:
    document_id: str
    source_name: str
    page_count: int
    chunks: List[Chunk] = field(default_factory=list)
    page_texts: Dict[int, str] = field(default_factory=dict)
    sections: List[Dict[str, object]] = field(default_factory=list)
    source_sha256: str = ""
    parser: str = "pypdf"
    image_pages: List[int] = field(default_factory=list)


@dataclass
class ReviewArtifact:
    agent_id: str
    title: str
    content: str
    metadata: Dict[str, object] = field(default_factory=dict)
    observations: List[Observation] = field(default_factory=list)
