from .base import SpecialistAgent


class EvidenceAgent(SpecialistAgent):
    """Audits consistency among claims, numbers, tables, and conclusions."""

    agent_id = "evidence"
    title = "근거·일관성 감사자"
    focus = """초록·방법·결과·표·결론 사이의 표본수, 계수, 부호, p값, 신뢰구간,
효과크기와 주장 방향을 대조한다. 비유의 결과 누락, 사전 가설과 사후 해석 혼동,
상관관계의 인과화, 모집단·기간·플랫폼 밖 일반화를 우선 검사한다."""
