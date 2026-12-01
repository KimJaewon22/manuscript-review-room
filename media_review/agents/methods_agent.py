from .base import SpecialistAgent


class MethodsAgent(SpecialistAgent):
    """Reviews research design, measurement, and statistics."""

    agent_id = "methods"
    title = "방법·통계 분석가"
    focus = """먼저 연구설계(실험/관찰/설문/내용분석/질적/혼합)를 식별하고 적용 가능한
항목만 검사한다. 모집·표본·결측, 조작화, 신뢰도·타당도, 분석 가정, 효과크기와
불확실성, 다중검정, 강건성, 재현가능성을 확인한다. 미보고와 오류를 구분하며,
관찰자료의 인과 표현과 분석 단위 불일치를 우선 점검한다."""
