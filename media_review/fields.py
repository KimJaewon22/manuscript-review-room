"""Fixed media fields selected from the existing global dossier response."""

import re
from typing import Iterable, Optional, Tuple

FIELDS = {
    "media-effects-journalism": "미디어 효과·저널리즘",
    "communication-theory": "커뮤니케이션 이론",
    "advertising-marketing": "광고·마케팅 커뮤니케이션",
    "platform-algorithm": "플랫폼·알고리즘",
}

FIELD_QUESTIONS = {
    "media-effects-journalism": (
        "노출은 실제 이용인가 자기보고인가? 미디어→태도 효과와 선택적 노출을 "
        "설계가 구분하는가? 뉴스 품질·신뢰는 수용자 지각인가 콘텐츠 속성인가? "
        "매체 단위와 인과 서술의 범위가 원고 측정과 일치하는가?"
    ),
    "communication-theory": (
        "이론이 가설을 도출하는가, 장식인가? 이론의 적용 조건과 분석 수준이 "
        "연구 맥락에 맞는가? 개념 정의와 측정이 일치하는가? 결과가 이론을 "
        "확장·수정·반박하는지 원고가 밝히는가?"
    ),
    "advertising-marketing": (
        "태도·의도·실제 행동의 측정 수준을 넘는 결론인가? 광고 자극물의 조건별 "
        "통제와 조작 점검이 보고됐는가? 브랜드·제품 맥락과 표본 소비자층을 넘는 "
        "일반화나 매출 효과 주장이 있는가?"
    ),
    "platform-algorithm": (
        "알고리즘은 직접 측정했는가, 해석에만 등장하는가? 플랫폼 기능·수집 시점이 "
        "원고에 적혔는가? 이용자 행동과 플랫폼 설계 효과를 구분하는가? "
        "수집 방식의 편향과 플랫폼·기간 범위를 결론에 반영했는가?"
    ),
}

# "흔한 결함" lines of docs/media_rubric.md section 2, fed to reviewer C
# (the 미디어 분야 심사위원) next to FIELD_QUESTIONS.
FIELD_PITFALLS = {
    "media-effects-journalism": (
        "횡단 자료로 '효과'라고 서술함 / 노출 빈도와 주의 집중을 혼용함 / 매체 단위가 "
        "섞여 효과 귀속이 불분명함 / 저널리즘 규범 판단을 측정 없이 해석에 넣음"
    ),
    "communication-theory": (
        "이론을 근거 없이 병렬 나열함 / 개인 수준 이론으로 집단·사회 수준 결론을 냄 / "
        "결과가 이론과 어긋나는데 기여를 '확장'으로만 서술함 / 핵심 개념 정의가 장마다 다름"
    ),
    "advertising-marketing": (
        "구매 의도로 실제 구매·매출 효과를 주장함 / 조작 점검 미보고 또는 실패 무시 / "
        "단일 브랜드·범주 자극물로 일반화함 / 광고 효과와 플랫폼 노출 효과를 구분하지 않음"
    ),
    "platform-algorithm": (
        "추천 시스템을 관찰하지 않고 결과를 알고리즘 탓으로 돌림 / 한 플랫폼 결과를 "
        "소셜미디어 전반으로 일반화함 / 수집 기간과 기능 변경 시점 겹침을 언급하지 않음 / "
        "정책 권고가 결과와 연결되지 않음"
    ),
}

_ALIASES = {
    **{key: key for key in FIELDS},
    **{label: key for key, label in FIELDS.items()},
}


def normalize_fields(values: Iterable[str]) -> Tuple[str, ...]:
    result = []
    for value in values:
        key = _ALIASES.get(value.strip())
        if key is None:
            raise ValueError("Unknown media field: %s" % value)
        if key not in result:
            result.append(key)
    if len(result) > 2:
        raise ValueError("Choose at most two media fields.")
    return tuple(result)


FIELD_TERMS = {
    "media-effects-journalism": ("뉴스", "저널리즘", "미디어 효과", "언론", "기사", "보도",
                                 "journalism", "news"),
    "communication-theory": ("커뮤니케이션 이론", "이론 검증", "이론적 기여", "이론적 함의",
                             "communication theory"),
    "advertising-marketing": ("광고", "브랜드", "마케팅", "구매 의도", "소비자",
                              "advertising", "brand", "marketing"),
    "platform-algorithm": ("플랫폼", "알고리즘", "추천 시스템", "소셜미디어", "유튜브",
                           "platform", "algorithm", "social media"),
}


def field_scores(text: str) -> dict:
    folded = text.casefold()
    return {key: sum(folded.count(term.casefold()) for term in words)
            for key, words in FIELD_TERMS.items()}


def _dossier_hint(dossier: str) -> Tuple[str, ...]:
    match = re.search(r"^\s*(?:[-*]\s*)?연구 분야\s*:\s*(.+)$", dossier,
                      flags=re.MULTILINE)
    if not match:
        return ()
    candidates = re.split(r"\s*[,，;；|/]\s*", match.group(1))
    result = []
    for candidate in candidates:
        key = _ALIASES.get(candidate.strip())
        if key and key not in result:
            result.append(key)
        if len(result) == 2:
            break
    return tuple(result)


def _keyword_ranking(scores: dict) -> Tuple[str, ...]:
    return tuple(key for key in sorted(scores, key=lambda item: -scores[item])
                 if scores[key])[:2]


def classify_fields(dossier: str, text: Optional[str] = None) -> Tuple[str, ...]:
    """Pick at most two fields.

    With manuscript `text` (v2), keyword scores over the manuscript come
    first; the dossier's '연구 분야:' line is only a tie-breaker, used when
    every score is 0 or the top two scores are equal. Without `text` the
    legacy order applies: dossier line first, keywords as fallback.
    """
    hint = _dossier_hint(dossier)
    if text is None:
        return hint or _keyword_ranking(field_scores(dossier))
    scores = field_scores(text)
    ranked = sorted(scores, key=lambda item: -scores[item])
    top = scores[ranked[0]]
    if top == 0:
        return hint
    if scores[ranked[1]] == top and hint:
        return hint
    return _keyword_ranking(scores)
