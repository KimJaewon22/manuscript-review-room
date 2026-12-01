"""Content analysis that describes independent coding but never reports coder agreement.

Deterministic (no model call). It fires only when the manuscript explicitly says
that more than one coder coded the material AND no reliability statistic or term
(Krippendorff's alpha, kappa, percent agreement, 코더 간 신뢰도 ...) appears
anywhere outside the reference list. Because it asserts that something is
missing, the result is a 'verify' finding that asks the author to check, never a
verdict.

Measured on 20 fault-injected papers (answer keys, none used for tuning this
module): 6 of 9 removed-reliability variants flagged, 2 warnings on variants
without that injection (both from one base paper whose original may simply not
report agreement). See docs/coder_reliability_check.md.
"""
import re
from typing import List

from .element_checks import _RELIABILITY
from .models import Observation
from .omission_check import _searchable_pages, find_in_source

# "three-stage process ... open-coding" is one analyst's procedure, not several coders:
# a number word followed by a hyphen is a compound (three-stage, two-step), and a
# hyphen before "coding" is a technique name (open-coding, axial-coding).
_NUM = r"(?:two|three|multiple|second)\b(?![-‐-–]\w)"
_CODER = r"(?<![-‐-–])\b(?:coders?|coded|coding)\b"
# An explicit coding procedure: several coders, independent coding, double coding.
# A codebook on its own does not establish that more than one person coded.
_PROCEDURE = re.compile(
    r"independen\w*|" + _NUM + r".{0,55}" + _CODER + r"|"
    r"독립.{0,20}코딩|복수.{0,15}코더", re.I)
# Any mention that points at the coding step, used only to locate the quote.
_CUE = re.compile(
    r"(?:independen\w*|" + _NUM + r").{0,55}" + _CODER + r"|\b(?:double[- ]cod\w+|"
    r"inter[- ]?(?:coder|rater)|codebook)\b|독립.{0,20}코딩|복수.{0,15}코더", re.I)
# A reliability statistic with a value.
_VALUE = re.compile(
    r"(?:\b(?:krippendorff\w*|kappa|icc|inter[- ]?(?:coder|rater)|agreement)\b|"
    r"카파|코더\s*간|크리펜도르프)[^.!?\n]{0,55}?"
    r"(?:[01]?\.\d+|\b\d{1,3}(?:\.\d+)?\s*%|\b1\.0\b)", re.I)
# Spelling variants count as "mentioned": an author who names the check has not omitted it.
_TERMS = ("intercoder reliability", "inter-coder reliability", "intercoder agreement",
          "inter-coder agreement", "interrater reliability", "inter-rater reliability",
          "interrater agreement", "inter-rater agreement", "krippendorff", "kappa",
          "코더 간 신뢰도", "코더 간 일치도", "평정자 간 신뢰도")

CLAIM = "내용분석에서 코더 간 신뢰도(일치도) 수치를 원문에서 확인하지 못했다"
IMPACT = "여러 사람이 코딩했다면 코딩의 일관성을 보여 주는 지표가 없어 결과를 믿기 어렵다."
ACTION = ("독립 코더 수와 코더 간 신뢰도 지표(예: Krippendorff's alpha, Cohen's kappa)와 값을 보고한다. "
          "이미 있다면 어디에 있는지 확인한다.")


def _flat(text: str) -> str:
    return " ".join(str(text or "").split())


def detect_coder_reliability(page_texts) -> List[Observation]:
    """At most one 'verify' observation, quoted from the page that describes the coding."""
    pages = _searchable_pages(page_texts)
    whole = "\n".join(_flat(text) for _, text in sorted(pages.items()))
    if _RELIABILITY.search(whole) or _VALUE.search(whole) or find_in_source(_TERMS, page_texts):
        return []
    for page, text in sorted(pages.items()):
        flat = _flat(text)
        cue = _CUE.search(flat)
        if not cue:
            continue
        start = max(0, cue.start() - 140)
        window = flat[start:start + 1500]
        if not _PROCEDURE.search(window):
            continue
        quote = flat[start:start + 220]
        return [Observation(
            severity="verify", claim=CLAIM, pages=[page], evidence_quote=quote,
            impact=IMPACT, action=ACTION, confidence="medium")]
    return []
