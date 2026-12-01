from .base import SpecialistAgent


class ArgumentAgent(SpecialistAgent):
    """Checks the paper-wide argument rather than isolated sections."""

    agent_id = "argument"
    title = "구조·논증 분석가"
    focus = """연구문제→이론→가설→조작화→분석→결과→결론을 추적한다.
각 연결에서 전제가 실제로 뒷받침되는지, 분석 결과가 질문에 답하는지,
결론이 결과 범위를 넘는지 검사한다. 단순한 문장 구성 취향은 문제로 판정하지 않는다."""
