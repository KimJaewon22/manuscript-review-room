from media_review.agents import (
    ArgumentAgent, AuditAgent, EditorAgent, EvidenceAgent,
    IndustryAgent, JournalRecommendationAgent, LiteratureSearchAgent,
    MethodsAgent, NoveltyAgent, TheoryAgent,
)
from media_review.models import Chunk


def test_ten_agents_are_individually_importable():
    agents = [
        ArgumentAgent, TheoryAgent, MethodsAgent, IndustryAgent,
        EvidenceAgent, LiteratureSearchAgent, NoveltyAgent,
        JournalRecommendationAgent, AuditAgent, EditorAgent,
    ]
    assert len(agents) == 10
    assert len({agent.agent_id for agent in agents}) == 10


def test_empty_library_does_not_invent_novelty(tmp_path):
    from media_review.literature import LiteratureStore

    class NeverCalledLlm:
        def chat(self, *_args, **_kwargs):
            raise AssertionError("LLM should not be called for an empty library")

    literature, hits = LiteratureSearchAgent(
        NeverCalledLlm(), LiteratureStore(tmp_path / "library")
    ).review("dossier")
    novelty = NoveltyAgent(NeverCalledLlm()).review("dossier", literature, hits)
    assert not hits
    assert "비어" in literature.content
    assert "판단할 수 없습니다" in novelty.content


def test_all_specialists_apply_shared_validation_and_repair_flow():
    invalid = (
        '{"observations":[{"severity":"major","claim":"오류","pages":[99],'
        '"evidence_quote":"없는 근거","impact":"영향","action":"조치",'
        '"confidence":"high"}]}'
    )
    valid = (
        '{"observations":[{"severity":"major","claim":"검증된 오류","pages":[1],'
        '"evidence_quote":"실제 근거 문장","impact":"영향","action":"조치",'
        '"confidence":"high"}]}'
    )

    class RepairingLlm:
        def __init__(self):
            self.calls = 0

        def chat(self, *_args, **_kwargs):
            self.calls += 1
            return invalid if self.calls % 2 else valid

    specialists = [
        ArgumentAgent, TheoryAgent, MethodsAgent,
        IndustryAgent, EvidenceAgent,
    ]
    chunk = Chunk("C1", [1], "실제 근거 문장", {1: "실제 근거 문장"})
    dossier = "논문 지도 [p.1]\n실제 근거 문장"
    for agent_type in specialists:
        llm = RepairingLlm()
        artifact = agent_type(llm).review(dossier, [chunk], mode="fast")
        assert llm.calls == 2
        assert len(artifact.observations) == 1
        assert artifact.observations[0].evidence_quote == "실제 근거 문장"
