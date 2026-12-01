"""Within-reviewer duplicate merge (media_review.dedup); synthetic text only."""
import pytest

from media_review.dedup import (
    CLAIM_SIMILARITY_THRESHOLD, claim_similarity, dedup_rows,
)
from media_review.models import Observation
from media_review.rules import detect_disagreements
from media_review.models import ReviewArtifact

PARAPHRASES = [
    ("가설 H1의 이론적 근거가 선행연구와 연결되지 않는다",
     "가설 H1의 이론적 근거가 선행연구와 충분히 연결되지 않는다"),
    ("기여가 기존 연구와 어떻게 다른지 명확하지 않다",
     "기존 연구와 비교한 기여의 차별성이 명확하지 않다"),
    ("표본이 대학생에 한정되어 일반화가 어렵다",
     "표본이 대학생으로 한정되어 있어 일반화가 어렵다"),
]
DISTINCT = [
    ("가설 H1의 이론적 근거가 선행연구와 연결되지 않는다",
     "표본 크기가 작아 통계적 검정력이 부족하다"),
    ("가설 H1의 이론적 근거가 부족하다", "가설 H2의 측정 도구 신뢰도가 보고되지 않았다"),
    ("신규성 주장이 과장되어 있다", "결과 해석에서 인과 표현을 사용했다"),
    ("가설 H1의 이론적 근거가 부족하다", "가설 H1의 효과 크기 해석이 과장되었다"),
    ("선행연구와의 차별성이 명확하지 않다", "선행연구 인용이 최신 문헌을 포함하지 않는다"),
    ("이론적 틀이 연구 설계와 맞지 않는다", "이론적 틀의 개념 정의가 모호하다"),
]


def _obs(claim, pages, severity="major", quote="q", confidence="medium", action="a"):
    return Observation(severity=severity, claim=claim, pages=list(pages),
                       evidence_quote=quote, impact="i", action=action,
                       confidence=confidence)


def test_threshold_separates_paraphrases_from_distinct_claims():
    low_paraphrase = min(claim_similarity(a, b) for a, b in PARAPHRASES)
    high_distinct = max(claim_similarity(a, b) for a, b in DISTINCT)
    assert high_distinct < CLAIM_SIMILARITY_THRESHOLD <= low_paraphrase


def test_merges_overlapping_pages_and_similar_claims():
    a, b = PARAPHRASES[0]
    rows = [("theory", _obs(a, [2], "minor", "quote A", "high"), ["K1"]),
            ("novelty", _obs(b, [2, 3], "major", "quote B"), ["K1", "H1"])]
    kept, records = dedup_rows(rows)
    assert len(kept) == 1
    lens, merged, refs = kept[0]
    assert (lens, merged.severity, merged.claim) == ("novelty", "major", b)
    assert merged.pages == [2, 3] and merged.evidence_quote == "quote B"
    assert refs == ["K1", "H1"]
    record = records[0]
    assert record["representative_id"] == merged.observation_id
    assert sorted(record["original_ids"]) == sorted(
        [rows[0][1].observation_id, rows[1][1].observation_id])
    assert record["merged_ids"] == [rows[0][1].observation_id]
    assert record["evidence_quotes"] == ["quote A", "quote B"]


def test_no_merge_without_page_overlap_or_with_distinct_claims():
    a, b = PARAPHRASES[0]
    assert len(dedup_rows([("x", _obs(a, [1]), []), ("y", _obs(b, [5]), [])])[0]) == 2
    c, d = DISTINCT[0]
    assert len(dedup_rows([("x", _obs(c, [1]), []), ("y", _obs(d, [1]), [])])[0]) == 2


def test_strength_never_merges_with_a_problem():
    a, b = PARAPHRASES[0]
    kept, records = dedup_rows([("x", _obs(a, [1], "strength"), []),
                                ("y", _obs(b, [1], "major"), [])])
    assert len(kept) == 2 and records == []


def test_three_way_split_collapses_to_one():
    a, b = PARAPHRASES[1]
    kept, records = dedup_rows([("t", _obs(a, [4], "verify"), []),
                                ("n", _obs(b, [4], "minor"), []),
                                ("t", _obs(a + " 점이 보인다", [4, 6], "minor"), [])])
    assert len(kept) == 1 and len(records) == 1
    assert kept[0][1].pages == [4, 6] and kept[0][1].severity == "minor"


def test_reviewers_are_never_merged_against_each_other():
    """Dedup is per reviewer call, so cross-reviewer pairs still disagree."""
    a, b = PARAPHRASES[0]
    from_a, _ = dedup_rows([("theory", _obs(a, [2], "major"), [])])
    from_b, _ = dedup_rows([("methods", _obs(a, [2], "minor"), [])])
    assert len(from_a) == len(from_b) == 1
    reviews = [
        ReviewArtifact("theory", "A", "", metadata={"reviewer": "A"},
                       observations=[from_a[0][1]]),
        ReviewArtifact("methods", "B", "", metadata={"reviewer": "B"},
                       observations=[from_b[0][1]]),
    ]
    detect_disagreements(reviews)  # must still see both rows (no exception)


@pytest.mark.parametrize("rows", [[], [("x", _obs("단독 지적", [1]), [])]])
def test_nothing_to_merge(rows):
    kept, records = dedup_rows(rows)
    assert kept == rows and records == []

# Realistic synthetic Korean wording, rather than tiny edits to one sentence.
@pytest.mark.parametrize('left,right,cause_action', [
    ('뉴스 신뢰 척도의 내적 일관성 계수가 제시되지 않았다',
     '뉴스 신뢰 척도에 대한 신뢰도 보고가 누락되어 측정의 일관성을 판단하기 어렵다',
     '뉴스 신뢰 척도의 신뢰도 계수를 보고한다'),
    ('H1은 이론적 근거 없이 도출되어 논리적 연결이 약하다',
     '선행 논의에서 H1으로 이어지는 이론 연결을 설명하지 않아 가설 도출 근거가 부족하다',
     'H1의 이론적 근거와 도출 과정을 보완한다'),
    ('대학생 편의표본이므로 전체 뉴스 이용자에 대한 일반화가 제한된다',
     '대학생에게 편중된 표집은 모집단 대표성을 보장하지 않는다',
     '대학생 편의표본의 대표성 한계를 명시한다'),
    ('H1은 횡단 설문 결과만으로 인과를 단정한다',
     'H1의 단면 설문 자료로 원인과 결과의 방향을 확정할 수 없다',
     'H1의 인과 해석을 관계 서술로 수정한다'),
    ('신뢰 척도의 구성 타당도를 확인할 요인 구조가 없다',
     '신뢰 척도에 대한 타당도 검증 결과가 제시되지 않았다',
     '신뢰 척도의 요인 구조와 타당도를 보고한다'),
])
def test_realistic_korean_same_cause_merges(left, right, cause_action):
    # The exact source quote supplies a target when claims name no variable.
    rows = [('methods', _obs(left, [3], quote='합성 원고의 측정 설명', action=cause_action), []),
            ('evidence', _obs(right, [3, 4], quote='합성 원고의 측정 설명', action=cause_action), [])]
    kept, records = dedup_rows(rows)
    assert len(kept) == 1
    assert records[0]['reason']
    assert records[0]['original_ids'] == [row[1].observation_id for row in rows]


@pytest.mark.parametrize('left,right', [
    ('뉴스 신뢰 척도의 신뢰도가 보고되지 않아 측정 근거가 부족하다',
     '뉴스 신뢰 척도의 타당도가 보고되지 않아 측정 근거가 부족하다'),
    ('뉴스 신뢰 변수는 조작적 정의가 모호하여 해석이 어렵다',
     '뉴스 신뢰 변수는 통제 변수 누락으로 해석이 어렵다'),
    ('H1은 이론적 근거가 부족하다', 'H2는 이론적 근거가 부족하다'),
    ('신뢰 척도의 신뢰도가 보고되지 않았다', '참여 척도의 신뢰도가 보고되지 않았다'),
    ('표본은 대학생에 편중되어 대표성이 부족하다', '표본 크기가 작아 검정력이 부족하다'),
])
def test_same_topic_different_cause_or_target_never_merges(left, right):
    rows = [('methods', _obs(left, [3], action='근거를 보완한다'), []),
            ('methods', _obs(right, [3], action='근거를 보완한다'), [])]
    assert len(dedup_rows(rows)[0]) == 2


def test_incompatible_actions_and_transitive_bridge_do_not_merge():
    a = _obs('H1의 이론 근거가 부족하다', [2], action='H1을 삭제한다')
    b = _obs(a.claim, [2], action='H1의 이론 근거를 보완한다')
    assert len(dedup_rows([('t', a, []), ('t', b, [])])[0]) == 2
    rows = [('x', _obs(str(i), [1]), []) for i in range(3)]
    kept, _ = dedup_rows(rows, similarity=lambda a, b: abs(int(a.claim)-int(b.claim)) <= 1)
    assert len(kept) == 2


def test_same_quote_cause_and_action_can_bridge_page_sets():
    a = _obs('H1의 이론적 근거가 부족하다', [2], quote='가설 도출 설명', action='H1의 이론 근거 보완')
    b = _obs('H1 도출 과정의 이론 연결이 누락됐다', [3], quote=a.evidence_quote, action=a.action)
    kept, records = dedup_rows([('t', a, []), ('t', b, [])])
    assert len(kept) == 1 and kept[0][1].pages == [2, 3]
    assert records[0]['reason'] == 'same_target_cause_and_action'


def test_same_reliability_topic_different_failure_does_not_merge():
    a = _obs('뉴스 신뢰 척도의 신뢰도가 낮아 결과 해석의 근거가 약하다', [3])
    b = _obs('뉴스 신뢰 척도의 신뢰도가 보고되지 않아 결과 해석의 근거가 약하다', [3])
    assert len(dedup_rows([('m', a, []), ('m', b, [])])[0]) == 2


def test_named_variables_with_same_last_word_are_distinct():
    a = _obs('뉴스 신뢰 척도의 신뢰도 근거가 부족하다', [3])
    b = _obs('정치 신뢰 척도의 신뢰도 근거가 부족하다', [3])
    assert len(dedup_rows([('m', a, []), ('m', b, [])])[0]) == 2


def test_report_grouping_only_merges_known_cross_lens_patterns():
    from media_review.dedup import group_report_rows
    a = _obs("Positive news caused interaction", [1], action="Avoid causal claims")
    b = _obs("Positive news caused interaction with different wording", [7], action="Avoid causal claims")
    reviews = [(ReviewArtifact("A", "A", ""), a), (ReviewArtifact("B", "B", ""), b)]
    grouped, merges = group_report_rows(reviews)
    assert len(grouped) == 1 and merges[0]["reason"] == "positive_news_interaction_causality"
    assert grouped[0][1].pages == [1, 7]

    c = _obs("Total link volume is high", [2])
    d = _obs("Links per post show low participation", [8])
    grouped, merges = group_report_rows([(ReviewArtifact("A", "A", ""), c),
                                        (ReviewArtifact("B", "B", ""), d)])
    assert len(grouped) == 1 and merges[0]["reason"] == "link_aggregate_vs_per_post"

    e = _obs("Positive news associated with interaction", [3])
    f = _obs("Sample size is too small", [9])
    assert len(group_report_rows([(ReviewArtifact("A", "A", ""), e),
                                  (ReviewArtifact("B", "B", ""), f)])[0]) == 2
