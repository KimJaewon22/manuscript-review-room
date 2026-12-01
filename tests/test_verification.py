from media_review.agents import VerificationAgent
from media_review.models import Chunk, Observation, ReviewArtifact
from media_review.rules import collect_verification_targets


def _verify_row(claim="확인이 필요함"):
    return Observation(
        severity="verify", claim=claim, pages=[1],
        evidence_quote="표본 추출 절차", impact="영향", action="자료 요청",
        confidence="low",
    )


def _chunk():
    text = "표본 추출 절차는 본문에 기술되지 않았다."
    return Chunk("C1", [1], text, {1: text})


def test_only_verify_rows_are_collected_and_deduplicated():
    rows = [
        _verify_row(), _verify_row(),
        Observation("major", "중대", [1], "표본", "영향", "조치", "high"),
    ]
    reviews = [
        ReviewArtifact("argument", "구조·논증 분석가", "내용", observations=rows[:2]),
        ReviewArtifact("methods", "방법·통계 분석가", "내용", observations=rows[2:]),
    ]
    targets = collect_verification_targets(reviews)
    assert len(targets) == 1
    assert targets[0]["agent"] == "구조·논증 분석가"


def test_verification_upgrades_a_verify_row_into_a_counted_major():
    resolved = (
        '{"observations":[{"severity":"major","claim":"표본 절차 미보고 확인",'
        '"pages":[1],"evidence_quote":"표본 추출 절차는 본문에 기술되지 않았다.",'
        '"impact":"재현 불가","action":"절차 기술","confidence":"high"}]}'
    )

    class Llm:
        def chat(self, *_args, **_kwargs):
            return resolved

    review = ReviewArtifact(
        "argument", "구조·논증 분석가", "내용", observations=[_verify_row()]
    )
    targets = collect_verification_targets([review])
    artifact = VerificationAgent(Llm()).resolve("지도", targets, [_chunk()])
    assert len(artifact.observations) == 1
    assert artifact.observations[0].severity == "major"


def test_verification_cannot_invent_evidence_absent_from_the_chunk():
    fabricated = (
        '{"observations":[{"severity":"major","claim":"없는 근거",'
        '"pages":[1],"evidence_quote":"원문에 존재하지 않는 문장",'
        '"impact":"영향","action":"조치","confidence":"high"}]}'
    )

    class Llm:
        def chat(self, *_args, **_kwargs):
            return fabricated

    review = ReviewArtifact(
        "argument", "구조·논증 분석가", "내용", observations=[_verify_row()]
    )
    targets = collect_verification_targets([review])
    artifact = VerificationAgent(Llm()).resolve("지도", targets, [_chunk()])
    assert artifact.observations == []
    assert artifact.metadata["validation_failures"]
    assert (
        artifact.metadata["validation_failures"][0]["category"] == "quote_not_found"
    )


def _verification_target():
    return [{"observation_id": "O1", "agent": "methods", "claim": "count mismatch",
             "pages": [1], "evidence_quote": "The sample count is 12.",
             "action": "Check the reported count."}]


def _verification_chunk():
    text = "The sample count is 12."
    return Chunk("C1", [1], text, {1: text})


def test_chinese_verification_impact_retries_once_with_korean_instruction():
    chinese = "\u8fd9\u4e2a\u7ed3\u679c\u9700\u8981\u4fee\u6539"
    korean = "\ud45c\ubcf8 \uc218\uce58\ub97c \ud655\uc778\ud558\uc138\uc694"
    replies = [
        '{"observations":[{"severity":"major","claim":"sample count mismatch",'
        '"pages":[1],"evidence_quote":"The sample count is 12.",'
        '"impact":"%s","action":"Check the reported count.","confidence":"high"}]}' % chinese,
        '{"observations":[{"severity":"major","claim":"sample count mismatch",'
        '"pages":[1],"evidence_quote":"The sample count is 12.",'
        '"impact":"%s","action":"Check the reported count.","confidence":"high"}]}' % korean,
    ]

    class Llm:
        def __init__(self):
            self.calls = []

        def chat(self, _system, user, **_kwargs):
            self.calls.append(user)
            return replies.pop(0)

    llm = Llm()
    artifact = VerificationAgent(llm).resolve(
        "dossier", _verification_target(), [_verification_chunk()]
    )
    assert len(llm.calls) == 2
    assert "write all claim, impact, and action fields in Korean" in llm.calls[1]
    assert len(artifact.observations) == 1
    failure = artifact.metadata["validation_failures"][0]
    assert failure["category"] == "output_language_error" and failure["recovered"]


def test_chinese_verification_row_is_excluded_after_one_failed_retry():
    chinese = "\u8fd9\u4e2a\u7ed3\u679c\u9700\u8981\u4fee\u6539"
    reply = ('{"observations":[{"severity":"major","claim":"sample count mismatch",'
             '"pages":[1],"evidence_quote":"The sample count is 12.",'
             '"impact":"%s","action":"Check the reported count.","confidence":"high"}]}' % chinese)

    class Llm:
        def __init__(self):
            self.calls = 0

        def chat(self, *_args, **_kwargs):
            self.calls += 1
            return reply

    llm = Llm()
    artifact = VerificationAgent(llm).resolve(
        "dossier", _verification_target(), [_verification_chunk()]
    )
    assert llm.calls == 2 and artifact.observations == []
    assert artifact.metadata["validation_failures"][0]["recovered"] is False


def test_verification_merges_similar_same_page_findings():
    reply = ('{"observations":['
             '{"severity":"major","claim":"sample selection procedure is unclear",'
             '"pages":[1],"evidence_quote":"The sample count is 12.",'
             '"impact":"The sample count may be inconsistent.",'
             '"action":"Reconcile the reported count.","confidence":"high"},'
             '{"severity":"major","claim":"sampling procedure remains unclear",'
             '"pages":[1],"evidence_quote":"The sample count is 12.",'
             '"impact":"The reported sample count may not match.",'
             '"action":"Check the count again.","confidence":"medium"}]}')

    class Llm:
        def chat(self, *_args, **_kwargs):
            return reply

    artifact = VerificationAgent(Llm()).resolve(
        "dossier", _verification_target(), [_verification_chunk()]
    )
    assert len(artifact.observations) == 1
    assert len(artifact.metadata["dedup"]) == 1


def test_missing_source_chunks_yield_no_llm_call():
    class NeverCalledLlm:
        def chat(self, *_args, **_kwargs):
            raise AssertionError("must not guess without source text")

    review = ReviewArtifact(
        "argument", "구조·논증 분석가", "내용", observations=[_verify_row()]
    )
    targets = collect_verification_targets([review])
    artifact = VerificationAgent(NeverCalledLlm()).resolve("지도", targets, [])
    assert artifact.observations == []
    assert "유보" in artifact.content
