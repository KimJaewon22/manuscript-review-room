"""Deterministic candidate lineage. Diagnostic only: never calls a model."""
import copy
import re

from .models import ABSENCE_KINDS


def _norm(value):
    return " ".join(str(value).split()).casefold()


def _refs(row):
    refs = row.get("refs") if isinstance(row, dict) else None
    return refs if isinstance(refs, list) else []


def input_candidates(pre, reading, prompt, text, pages):
    """Record source coverage independently of reference-list inclusion."""
    records = []
    rows = []
    for key in ("hypotheses", "stats", "claim_candidates", "report_checks", "numeric_consistency_candidates"):
        rows.extend(pre.get(key, []))
    rows.extend(reading.get("claims", []))
    for row in rows:
        rid = str(row["id"])
        evidence = row.get("evidence")
        if not isinstance(evidence, list):
            evidence = [{"page": row.get("page"), "quote": row.get("text") or
                         (evidence if isinstance(evidence, str) else "")}]
        quotes = [e for e in evidence if isinstance(e, dict) and e.get("quote")]
        included = [bool(e.get("page") in pages and _norm(e["quote"]) in _norm(text)) for e in quotes]
        records.append({"source_id": rid, "pages": row.get("pages") or
                        ([row["page"]] if row.get("page") else []),
                        "reference_in_prompt": bool(re.search(r"(?<![A-Za-z0-9])" + re.escape(rid) +
                                                              r"(?![A-Za-z0-9])", prompt)),
                        "evidence_in_input": included,
                        "coverage": ("complete" if included and all(included) else
                                     "partial" if any(included) else "not_in_input" if quotes
                                     else "checklist_or_summary_only")})
    return records


def capture_attempt(reviewer, chunk, attempt, raw, rows, errors, pages, text):
    # Parse here only for diagnostics. The actual validator owns every decision.
    from .agents.reader_agent import _json_object
    prefix = "%s:%s:%s" % (reviewer, chunk, attempt)
    try:
        payload = _json_object(raw)
        candidates = payload.get("observations") if isinstance(payload, dict) else None
    except (ValueError, TypeError):
        candidates = None
    if not isinstance(candidates, list):
        return [{"candidate_id": prefix + ":response", "raw": raw,
                 "validation": {"status": "rejected", "reasons": list(errors), "observation_ids": []},
                 "input": {"pages": list(pages)}}]
    result = []
    for index, candidate in enumerate(candidates, 1):
        reasons = [e for e in errors if e.startswith("%d번" % index)]
        matched = []
        if isinstance(candidate, dict) and not reasons:
            matched = [obs.observation_id for _, obs, _ in rows if
                       obs.claim == str(candidate.get("claim", "")).strip() and
                       (obs.check_id == candidate.get("check_id") if obs.evidence_kind in ABSENCE_KINDS
                        else _norm(obs.evidence_quote) == _norm(candidate.get("evidence_quote", ""))
                        and set(obs.pages) == set(candidate.get("pages", [])))]
        claimed_pages = candidate.get("pages", []) if isinstance(candidate, dict) else []
        quote = candidate.get("evidence_quote", "") if isinstance(candidate, dict) else ""
        result.append({"candidate_id": prefix + ":O%d" % index, "raw": copy.deepcopy(candidate),
                       "input": {"pages": list(pages), "claimed_pages": claimed_pages,
                                 "quote_in_input": bool(quote and _norm(quote) in _norm(text))},
                       "validation": {"status": "kept" if matched else "rejected",
                                      "reasons": reasons or ([] if matched else ["no_validated_observation"]),
                                      "observation_ids": matched}})
    return result


def build_trace(reviewer_reviews, final_reviews, edited, revisions, dismissed=(), recheck=None):
    """Join cached reviewer lineage to actual final IDs and editorial decisions."""
    final = [o for review in final_reviews for o in review.observations]
    final_ids = {o.observation_id for o in final}
    audit = {r["observation_id"]: r for r in edited.get("audit", [])}
    verdicts = {r["observation_id"]: r for r in edited.get("verdicts", [])}
    numbered = {}
    numbered_ids = set()
    for review in reviewer_reviews:
        for obs in review.observations:
            if obs.observation_id not in numbered_ids:
                numbered_ids.add(obs.observation_id)
                numbered["O%d" % (len(numbered) + 1)] = obs.observation_id
    sources, candidates, routes = [], [], []
    seen = set()
    for review in reviewer_reviews:
        meta = review.metadata
        routes.extend(copy.deepcopy(meta.get("routing", [])))
        trace = meta.get("trace")
        if not trace or trace["reviewer"] in seen:
            continue
        seen.add(trace["reviewer"])
        sources.extend(copy.deepcopy(trace.get("inputs", [])))
        for original in trace.get("candidates", []):
            row = copy.deepcopy(original)
            ids = row.get("merge", {}).get("representative_ids", row["validation"]["observation_ids"])
            final_links = [oid for oid in ids if oid in final_ids]
            checks = [verdicts[oid] for oid in ids if oid in verdicts]
            # Verification can change severity, quote and therefore the ID.
            for check in checks:
                if check.get("verdict") not in {"major", "minor"}:
                    continue
                source_obs = next((o for r in reviewer_reviews for o in r.observations
                                   if o.observation_id == check["observation_id"]), None)
                if source_obs:
                    final_links.extend(o.observation_id for r in final_reviews
                                       if r.agent_id == "verification_round" for o in r.observations
                                       if o.claim == source_obs.claim and set(o.pages) & set(source_obs.pages))
            # Precise source recheck may change a verification severity again.
            row["editorial"] = {"audit": [audit[i] for i in ids if i in audit], "verify": checks,
                                "status": edited.get("status", "not_run")}
            row["final"] = {"observation_ids": sorted(set(final_links)),
                            "revision_ids": [r.get("id") for r in revisions if set(
                                numbered.get(link, link) for link in r.get("linked_observation_ids", [])) &
                                (set(ids) | set(final_links))],
                            "dismissed_ids": sorted(set(ids + final_links) & set(dismissed))}
            row["final"]["status"] = ("superseded_by_repair" if row.get("superseded_by_repair") else
                "validation_rejected" if row["validation"]["status"] == "rejected" else
                "dismissed" if set(final_links) & set(dismissed) else "retained" if final_links else "audit_drop" if any(audit.get(i, {}).get("action") == "drop"
                                                                     for i in ids) else "not_in_final")
            candidates.append(row)
    for source in sources:
        for candidate in source.get("candidates", []):
            candidate["generated_candidate_ids"] = [row["candidate_id"] for row in candidates
                if row["candidate_id"].startswith(source["reviewer"] + ":" + str(source["chunk"]) + ":")
                and isinstance(row.get("raw"), dict) and candidate["source_id"] in _refs(row["raw"])]
    for route in routes:
        oid = route["observation_id"]
        route["editorial_action"] = audit.get(oid, {}).get("action", "not_recorded")
        # Pending A is not silently re-labelled as an independent A review.
    return {"version": 1, "inputs": sources, "candidates": candidates, "routing": routes,
            "source_recheck": recheck or {"status": "not_run"},
            "final_observation_ids": sorted(final_ids)}
