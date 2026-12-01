"""Individually defined review agents."""

from .argument_agent import ArgumentAgent
from .audit_agent import AuditAgent
from .claim_agent import ClaimAgent
from .disagreement_agent import DisagreementAgent
from .editor_agent import EditorAgent
from .evidence_agent import EvidenceAgent
from .industry_agent import IndustryAgent
from .journal_agent import JournalRecommendationAgent
from .literature_search_agent import LiteratureSearchAgent
from .methods_agent import MethodsAgent
from .novelty_agent import NoveltyAgent
from .revision_agent import RevisionAgent
from .theory_agent import TheoryAgent
from .verification_agent import VerificationAgent

# The 10 review agents documented in README.md ("에이전트 구성 (총 10개)").
# ClaimAgent, DisagreementAgent, RevisionAgent, and VerificationAgent are
# support agents (like the dossier's fact cards) that feed the editor or run
# conditionally / out-of-band, not core review agents themselves, so they are
# intentionally excluded from this count.
__all__ = [
    "ArgumentAgent", "TheoryAgent", "MethodsAgent", "IndustryAgent",
    "EvidenceAgent", "LiteratureSearchAgent", "NoveltyAgent",
    "JournalRecommendationAgent",
    "AuditAgent", "EditorAgent",
    "ClaimAgent", "DisagreementAgent", "RevisionAgent", "VerificationAgent",
]
