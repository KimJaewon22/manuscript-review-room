from .base import SpecialistAgent
from ..fields import FIELDS, FIELD_QUESTIONS, normalize_fields


class IndustryAgent(SpecialistAgent):
    """Checks realism and implications for the media industry."""

    agent_id = "industry"
    title = "미디어 산업 분석가"
    focus = """플랫폼·뉴스룸·광고·정책·이용자 환경에 대한 주장이 원고 근거에서
도출되는지 검사한다. 표본의 시대·지역·플랫폼 범위와 현실 적용 범위를 비교하고,
학술 결과와 실무 권고 사이의 비약을 찾는다. 외부의 최신 산업 사실을 추측하지 않는다."""

    def __init__(self, llm, chunk_workers: int = 1, chunk_batch_size: int = 1,
                 fields=()):
        super().__init__(llm, chunk_workers=chunk_workers,
                         chunk_batch_size=chunk_batch_size)
        selected = normalize_fields(fields)
        questions = "\n".join("- %s: %s" % (FIELDS[key], FIELD_QUESTIONS[key])
                              for key in selected)
        self.focus = self.focus + (
            "\n분야별 점검 질문:\n" + questions if questions else ""
        ) + (
            "\n지적과 수정안에는 원고의 [p.N] 근거를 붙인다. 보완 분석은 원고에 "
            "이미 있는 자료로만 제안한다. 새 자료 수집이 필요하면 '확인 필요'로 표시한다."
        )
