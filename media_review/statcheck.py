"""Conservative recomputation of common reported test statistics (stdlib only)."""

import math
import re
from typing import Dict, List


def _betacf(a: float, b: float, x: float) -> float:
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1e-300 if abs(d) < 1e-300 else d
    d = 1.0 / d
    h = d
    for m in range(1, 201):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1e-300 if abs(d) < 1e-300 else d
        c = 1.0 + aa / c
        c = 1e-300 if abs(c) < 1e-300 else c
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1e-300 if abs(d) < 1e-300 else d
        c = 1.0 + aa / c
        c = 1e-300 if abs(c) < 1e-300 else c
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-14:
            break
    return h


def _ibeta(a: float, b: float, x: float) -> float:
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                     + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def _gammaincc(a: float, x: float) -> float:
    if x <= 0:
        return 1.0
    if x < a + 1.0:
        term = total = 1.0 / a
        ap = a
        for _ in range(1000):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-15:
                break
        return 1.0 - total * math.exp(-x + a * math.log(x) - math.lgamma(a))
    b = x + 1.0 - a
    c, d = 1.0 / 1e-300, 1.0 / b
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        d = 1e-300 if abs(d) < 1e-300 else d
        c = b + an / c
        c = 1e-300 if abs(c) < 1e-300 else c
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
            break
    return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h


def _p_value(kind: str, value: float, df1=None, df2=None, one_tailed=False) -> float:
    if kind == "t":
        x = df1 / (df1 + value * value)
        two = _ibeta(df1 / 2.0, 0.5, x)
        return two / 2.0 if one_tailed else two
    if kind == "f":
        x = df2 / (df2 + df1 * value)
        return _ibeta(df2 / 2.0, df1 / 2.0, x)
    if kind == "chi2":
        return _gammaincc(df1 / 2.0, value / 2.0)
    normal_two = math.erfc(abs(value) / math.sqrt(2.0))
    return normal_two / 2.0 if one_tailed else normal_two


_NUM = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?"
_P_RE = re.compile(r"\bp\s*(?:=|<|≤|>)\s*(?:0?\.\d+|\.\d+)", re.I)
_STAT_RE = re.compile(
    rf"(?P<t>\bt\s*\(\s*(?P<tdf>\d+(?:\.\d+)?)\s*\)\s*=\s*(?P<tv>{_NUM}))"
    rf"|(?P<f>\bF\s*\(\s*(?P<fdf1>\d+(?:\.\d+)?)\s*,\s*(?P<fdf2>\d+(?:\.\d+)?)\s*\)\s*=\s*(?P<fv>{_NUM}))"
    rf"|(?P<chi>(?:χ\s*(?:\^?\s*2|²)?|chi\s*(?:-?square|\^?\s*2|²))\s*\(\s*(?P<cdf>\d+(?:\.\d+)?)\s*\)\s*=\s*(?P<cv>{_NUM}))"
    rf"|(?P<r>\br\s*\(\s*(?P<rdf>\d+(?:\.\d+)?)\s*\)\s*=\s*(?P<rv>{_NUM}))"
    rf"|(?P<z>\bz\s*=\s*(?P<zv>{_NUM}))", re.I)


def _normalize(text: str) -> str:
    # NFKC's full-width ASCII subset, plus common minus and ideographic space.
    return "".join(" " if ord(char) == 0x3000 else
                   chr(ord(char) - 0xFEE0) if 0xFF01 <= ord(char) <= 0xFF5E else
                   "-" if char in {"−", "－"} else char for char in text)


def _reported_p(match):
    raw = match.group(0).replace(" ", "")
    operator = "<" if ("<" in raw or "≤" in raw) else ">" if ">" in raw else "="
    number = float(re.search(_NUM, raw[1:]).group(0))
    return operator, number


def check_statistics(page_texts: Dict[int, str], limit: int = 100) -> List[dict]:
    """Return only test-statistic/p pairs with usable page evidence."""
    findings = []
    for page, raw_text in sorted(page_texts.items()):
        text = _normalize(raw_text)
        sentence_spans = [(m.start(), m.end(), m.group(0)) for m in
                          re.finditer(r"[^;\n]+?(?:[.!?](?=\s)|;|\n|$)", text)]
        for match in _STAT_RE.finditer(text):
            if len(findings) >= limit:
                return findings
            span = next((row for row in sentence_spans if row[0] <= match.start() < row[1]),
                        (match.start(), min(len(text), match.end() + 100), text[match.start():match.end() + 100]))
            tail = text[match.end():span[1]]
            p_match = _P_RE.search(tail)
            if not p_match:
                continue
            kind = next(name for name in ("t", "f", "chi", "r", "z") if match.group(name))
            if kind == "f":
                family, df1, df2, value = "f", float(match.group("fdf1")), float(match.group("fdf2")), float(match.group("fv"))
            elif kind == "t":
                family, df1, df2, value = "t", float(match.group("tdf")), None, abs(float(match.group("tv")))
            elif kind == "chi":
                family, df1, df2, value = "chi2", float(match.group("cdf")), None, float(match.group("cv"))
            elif kind == "r":
                corr, df1 = float(match.group("rv")), float(match.group("rdf"))
                if abs(corr) >= 1:
                    continue
                family, df2 = "t", None
                value = abs(corr) * math.sqrt(df1 / (1 - corr ** 2))
            else:
                family, df1, df2, value = "z", None, None, float(match.group("zv"))
            if (df1 is not None and (df1 <= 0 or not df1.is_integer())) or (df2 is not None and (df2 <= 0 or not df2.is_integer())):
                continue
            one_tailed = bool(re.search(r"one[- ]tailed|one[- ]sided|단측|일측", span[2], re.I))
            try:
                expected = _p_value(family, value, df1, df2, one_tailed)
            except (ValueError, OverflowError, ZeroDivisionError):
                continue
            reported_op, reported = _reported_p(p_match)
            if not 0 <= reported <= 1 or (family in {"f", "chi2"} and value < 0):
                continue
            p_text = p_match.group(0).replace(" ", "")
            if "." in p_text:
                decimals = len(re.search(r"\.(\d+)", p_text).group(1))
                rounding_tolerance = 0.5 * 10 ** (-decimals)
            else:
                rounding_tolerance = 0.005
            consistent = (
                expected < reported if reported_op == "<" else
                expected > reported if reported_op == ">" else
                abs(expected - reported) <= rounding_tolerance
            )
            if consistent:
                continue
            if reported_op == "=":
                report_is_sig = reported < .05
            elif reported_op == "<":
                report_is_sig = True if reported <= .05 else None
            else:
                report_is_sig = False if reported >= .05 else None
            calc_is_sig = expected < .05
            if report_is_sig is not None and report_is_sig != calc_is_sig:
                check_type, severity = "decision_error", "important"
            elif (reported_op == "=" and
                  abs(expected - reported) <= rounding_tolerance * 2):
                check_type, severity = "rounding_difference", "optional"
            else:
                check_type, severity = "p_value_mismatch", "optional"
            evidence = " ".join(text[max(0, match.start() - 25):min(len(text), p_match.end() + match.end())].split())
            findings.append({
                "id": "ST%d" % (len(findings) + 1), "kind": family,
                "check": check_type, "severity": severity, "page": page,
                "pages": [page], "statistic": match.group(0),
                "reported_p": "%s%.4g" % (reported_op, reported),
                "recomputed_p": expected, "one_tailed": one_tailed,
                "evidence": "[p.%d] %s" % (page, evidence),
            })
    return findings
