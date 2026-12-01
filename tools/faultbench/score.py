"""Score faultbench observations with type, changed-text, and page anchors."""
import argparse
import json
import re
from difflib import SequenceMatcher
from pathlib import Path


PATTERNS = {
    "sample_size": re.compile(
        r"\bsample\s*(?:size|number|n)\b|\bnumber\s+of\s+(?:participants|respondents|subjects)\b|"
        r"\b(?:participants|respondents|subjects)\s*(?:n\s*=|\(n\s*=|count|number)\b|"
        r"(?<![가-힣])(?:표본\s*(?:크기|수|규모)|참여자\s*(?:수|규모|명)|응답자\s*(?:수|규모|명))(?![가-힣])",
        re.I),
    "intercoder_reliability": re.compile(
        r"inter[- ]?coder|inter[- ]?rater|coding\s+reliability|krippendorff|cohen.?s\s+kappa|"
        r"\bkappa\b|(?<![가-힣])(?:코더|코딩|평정자).{0,12}신뢰도(?![가-힣])", re.I),
    "ethics_approval": re.compile(
        r"ethic(?:s|al).{0,30}(?:approv|clearance|committee|board|waiv|consent)|"
        r"institutional\s+review\s+board|\birb\b|informed\s+consent|"
        r"(?<![가-힣])(?:연구)?윤리.{0,12}(?:승인|심의|위원회|면제|동의)(?![가-힣])", re.I),
    "numeric_mismatch": re.compile(
        r"\b(?:inconsisten(?:t|cy)|discrepan(?:t|cy)|mismatch|conflict(?:ing)?)\b|"
        r"(?<![가-힣])(?:불일치|서로\s*다르|수치\s*차이)(?![가-힣])|"
        r"(?<![가-힣])(?:Table|Tbl\.?|표)\s*\d+.{0,60}(?:different|inconsisten|discrepan|불일치|다르)", re.I),
    "conclusion_overclaim": re.compile(
        r"overclaim|overstat|overgeneral|\bproved\b|\bproves\b|\bprove\b|\bproven\b|"
        r"claim(?:s|ed)?\s+(?:caus(?:e|al)|definitively)|causal(?:ity)?\s+claim|"
        r"(?<![가-힣])(?:과장|과도한\s*일반화|입증|증명|단정)(?![가-힣])", re.I),
    "unanswered_rq": re.compile(
        r"\bRQ\s*\d+|research\s+question.{0,45}(?:unanswered|unresolved|not\s+addressed|미응답|답하지)|"
        r"(?<![가-힣])연구\s*(?:문제|질문).{0,35}(?:미응답|답하지|다루지\s*않)(?![가-힣])", re.I),
    "missing_reference": re.compile(
        r"missing\s+reference|reference.{0,30}(?:missing|omitted|not\s+found|absent)|"
        r"cited\s+but\s+not\s+(?:listed|included)|not\s+in\s+(?:the\s+)?reference\s+list|"
        r"(?<![가-힣])(?:인용|참고문헌).{0,25}(?:누락|없음|미기재|목록에\s*없)(?![가-힣])", re.I),
}
_TOKEN = re.compile(r"RQ\s*\d+|[A-Z][A-Za-z-]{2,}|\d+(?:[.,]\d+)?%?|[가-힣]{2,}", re.I)
_STOP = {"the", "and", "was", "were", "are", "for", "from", "that", "with", "this",
         "into", "than", "their", "not", "has", "have", "had", "all", "will", "would"}


def _rows(observations):
    if isinstance(observations, dict):
        observations = observations.get("observations", [])
    return [row for row in observations if isinstance(row, dict)]


def _pages(obs):
    pages = obs.get("pages", obs.get("page", []))
    return [pages] if isinstance(pages, int) else [page for page in pages if isinstance(page, int)]


def _obs_text(obs):
    return " ".join(str(obs.get(key, "")) for key in
                    ("claim", "impact", "action", "evidence_quote"))


def _delta_text(item):
    before, after = str(item.get("original", "")), str(item.get("changed", ""))
    chunks = []
    for tag, a1, a2, b1, b2 in SequenceMatcher(None, before, after, autojunk=False).get_opcodes():
        if tag in ("replace", "insert"):
            chunks.append(after[b1:b2])
        if tag in ("replace", "delete"):
            chunks.append(before[a1:a2])
    return " ".join(chunks)


def _anchors(item):
    kind = item["type"]
    delta = _delta_text(item)
    tokens = [m.group(0).casefold() for m in _TOKEN.finditer(delta)]
    if kind == "unanswered_rq":
        return {x.replace(" ", "") for x in tokens if re.fullmatch(r"RQ\s*\d+", x, re.I)}
    if kind == "missing_reference":
        authors = set(re.findall(r"\b([A-Z][A-Za-z-]{2,})\b", str(item.get("changed", ""))))
        return {name.casefold() for name in authors if name.casefold() not in _STOP}
    if kind == "numeric_mismatch":
        return {token.replace(",", "").casefold() for token in tokens
                if re.fullmatch(r"\d+(?:[.,]\d+)?%?", token)}
    if kind == "conclusion_overclaim":
        strong = {"proved", "prove", "proven", "certainly", "definitively", "cause", "causal"}
        return {token for token in tokens if token in strong}
    if kind == "sample_size":
        return {token.replace(",", "") for token in tokens
                if re.fullmatch(r"\d+(?:[.,]\d+)?", token)}
    if kind == "ethics_approval":
        return {token for token in tokens if token in {"irb", "ethics", "ethical", "consent", "approval"}}
    if kind == "intercoder_reliability":
        return {token for token in tokens if token in {"kappa", "krippendorff", "reliability", "coder", "coders"}}
    return set()


def _anchor_match(item, obs):
    anchors = _anchors(item)
    if not anchors:
        return True, []
    text = _obs_text(obs).casefold()
    matched = sorted(anchor for anchor in anchors if anchor in text)
    # In omission faults, the deleted source fragment cannot appear in the
    # paper; category wording plus direct page evidence is the available anchor.
    if item["type"] in {"sample_size", "ethics_approval", "intercoder_reliability"}:
        if matched:
            return True, matched
        cue = PATTERNS[item["type"]].search(text)
        return bool(cue), ["type_phrase"] if cue else []
    return bool(matched), matched


def _matching_observations(kind, page, item, observations, classified):
    typed = [i for i, types in enumerate(classified) if kind in types]
    page_matched = [i for i in typed if page in _pages(observations[i])]
    anchored = []
    for index in page_matched:
        ok, anchors = _anchor_match(item, observations[index])
        if ok:
            anchored.append((index, anchors))
    return typed, page_matched, anchored


def score(observations, key):
    """Return diagnostics per injected fault; a hit requires type, exact page, and key anchor."""
    injections = key["injections"] if isinstance(key, dict) else key
    observations = _rows(observations)
    classified = [{kind for kind, pattern in PATTERNS.items() if pattern.search(_obs_text(obs))}
                  for obs in observations]
    by_type, total, detected, total_page, page_detected = {}, 0, 0, 0, 0
    per_injection = []
    for kind in PATTERNS:
        rows = [item for item in injections if item["type"] == kind]
        type_hits = page_hits = strict_hits = 0
        for item in rows:
            typed, page_rows, anchored = _matching_observations(
                kind, int(item["page"]), item, observations, classified)
            type_hits += bool(typed)
            page_hits += bool(page_rows)
            strict_hits += bool(anchored)
            per_injection.append({
                "type": kind, "page": int(item["page"]),
                "detected": bool(anchored), "type_only": bool(typed),
                "page_only": bool(page_rows),
                "matched_observation_indices": [index for index, _ in anchored],
                "matched_anchors": sorted({anchor for _, anchors in anchored for anchor in anchors}),
            })
        by_type[kind] = {
            "injected": len(rows), "detected": strict_hits,
            "detection_rate": strict_hits / len(rows) if rows else None,
            "type_only": type_hits, "page_matched": page_hits,
            "page_match_rate": page_hits / type_hits if type_hits else None,
        }
        total += len(rows)
        detected += strict_hits
        total_page += page_hits
        page_detected += type_hits
    active = {item["type"] for item in injections}
    unmatched = [i for i, (obs, types) in enumerate(zip(observations, classified))
                 if obs.get("severity") != "strength" and not types.intersection(active)]
    return {
        "by_type": by_type,
        "overall": {"injected": total, "detected": detected,
                    "detection_rate": detected / total if total else None,
                    "type_only": page_detected, "page_matched": total_page,
                    "page_match_rate": total_page / page_detected if page_detected else None},
        "per_injection": per_injection,
        "unmatched_observation_count": len(unmatched),
        "unmatched_observation_indices": unmatched,
        "note": "Strict detection requires the finding type, injected page, and a changed-text anchor where available.",
    }


def compare_manual(run_results, manual):
    """Compare per-injection strict predictions to manual hit/miss verdicts."""
    rows = []
    for run_id, verdicts in manual.items():
        result = run_results.get(run_id, {})
        predictions = {(row["type"], int(row["page"])): bool(row["detected"])
                       for row in result.get("per_injection", [])}
        for label, verdict in verdicts.items():
            kind, raw_page = label.rsplit("@p", 1)
            expected = verdict == "hit"
            predicted = predictions.get((kind, int(raw_page)), False)
            rows.append({"run_id": run_id, "type": kind, "page": int(raw_page),
                         "manual": "hit" if expected else "miss", "predicted": predicted,
                         "agreement": predicted == expected})
    total = len(rows)
    return {"n": total, "agree": sum(row["agreement"] for row in rows),
            "agreement_rate": sum(row["agreement"] for row in rows) / total if total else None,
            "rows": rows}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("observations", type=Path)
    ap.add_argument("answer_key", type=Path)
    ap.add_argument("--output", type=Path)
    args = ap.parse_args()
    result = score(json.loads(args.observations.read_text(encoding="utf-8")),
                   json.loads(args.answer_key.read_text(encoding="utf-8")))
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)


if __name__ == "__main__":
    main()
