from .base import SpecialistAgent


class TheoryAgent(SpecialistAgent):
    """Reviews media and communication theory."""

    agent_id = "theory"
    title = "미디어 이론 분석가"
    focus = """핵심 개념의 정의와 구별, 이론의 적용 범위, 이론에서 가설이 도출되는
논리, 경쟁 설명, 결과가 실제 이론적 기여로 이어지는지 검사한다.
인용 수가 적다는 이유만으로 이론적 결함이라고 판정하지 않는다."""
