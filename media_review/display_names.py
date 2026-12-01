"""Human facing reviewer names; stable internal agent IDs stay unchanged."""

DISPLAY_NAMES = {
    "argument": "원고 분석가",
    "claim": "원고 분석가",
    "theory": "이론·신규성 심사위원",
    "novelty": "이론·신규성 심사위원",
    "methods": "방법론·통계 심사위원",
    "evidence": "방법론·통계 심사위원",
    "industry": "미디어 분야 심사위원",
    "editor": "편집 감수자",
    "adversarial_audit": "편집 감수자",
    "revision_suggestion": "편집 감수자",
    "revision_check": "편집 감수자",
    "chief": "총괄 편집장",
    "element_checks": "결정적 요소 점검",
}


def display_name(agent_id: str, fallback: str = "") -> str:
    return DISPLAY_NAMES.get(agent_id, fallback or agent_id)
