"""Static, sourced domain knowledge (reporting standards, journal rules, terms).

Prompt selection and size limits live in prompt_context; callers can also
ask for items by file and design type.
"""

import json
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse

KNOWLEDGE_DIR = Path(__file__).resolve().parent
FILES = ("reporting_standards", "journal_requirements", "terminology_ko_en",
         "journal_profiles")
DESIGN_TYPES = {"survey", "experiment", "content_analysis", "qualitative",
                "platform_data", "mixed", "all"}
_REQUIRED = ("id", "text", "applies_to", "source_url", "accessed")


def _check_item(item: Dict[str, object], where: str) -> None:
    missing = [key for key in _REQUIRED if not item.get(key)]
    if missing:
        raise ValueError("%s: missing %s" % (where, ", ".join(missing)))
    parsed = urlparse(str(item["source_url"]))
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise ValueError("%s: source_url must be an http(s) URL" % where)
    unknown = set(item["applies_to"]).difference(DESIGN_TYPES)
    if unknown:
        raise ValueError("%s: unknown design type %s" % (where, sorted(unknown)))


def load_knowledge(name: str, design: Optional[str] = None) -> List[Dict[str, object]]:
    """Load one knowledge file, validate every item, optionally filter by design."""
    if name not in FILES:
        raise ValueError("Unknown knowledge file: %s" % name)
    data = json.loads((KNOWLEDGE_DIR / (name + ".json")).read_text(encoding="utf-8"))
    items = data.get("items", [])
    seen = set()
    for item in items:
        where = "%s:%s" % (name, item.get("id"))
        _check_item(item, where)
        if item["id"] in seen:
            raise ValueError("%s: duplicate id" % where)
        seen.add(item["id"])
        for sub in item.get("items", []):
            if not sub.get("id") or not sub.get("text"):
                raise ValueError("%s: sub-item needs id and text" % where)
    if design is None:
        return items
    return [i for i in items if "all" in i["applies_to"] or design in i["applies_to"]]


def load_scales(design: Optional[str] = None) -> List[Dict[str, object]]:
    """Load measurement_scales.json (collect-only; not wired into prompts)."""
    data = json.loads((KNOWLEDGE_DIR / "measurement_scales.json").read_text(encoding="utf-8"))
    items = data.get("items", [])
    seen = set()
    for item in items:
        where = "measurement_scales:%s" % item.get("id")
        _check_item(item, where)
        missing = [k for k in ("name_en", "name_ko", "construct", "original_citation",
                               "common_misuse") if not item.get(k)]
        if missing:
            raise ValueError("%s: missing %s" % (where, ", ".join(missing)))
        if item["id"] in seen:
            raise ValueError("%s: duplicate id" % where)
        seen.add(item["id"])
    if design is None:
        return items
    return [i for i in items if "all" in i["applies_to"] or design in i["applies_to"]]


PITFALL_DESIGNS = ("content_analysis", "survey", "experiment", "mediation_moderation",
                   "sem_cfa", "computational", "qualitative", "meta_review")
PITFALL_SEVERITIES = ("치명적", "중요", "선택")
_PITFALL_REQUIRED = ("id", "design", "pitfall", "how_to_detect", "fix",
                     "severity_hint", "source_url", "accessed")


def load_method_pitfalls(design: Optional[str] = None) -> List[Dict[str, object]]:
    """Load method_pitfalls.json, validate every item, optionally filter by design."""
    data = json.loads((KNOWLEDGE_DIR / "method_pitfalls.json").read_text(encoding="utf-8"))
    items = data.get("items", [])
    seen = set()
    for item in items:
        where = "method_pitfalls:%s" % item.get("id")
        missing = [key for key in _PITFALL_REQUIRED if not item.get(key)]
        if missing:
            raise ValueError("%s: missing %s" % (where, ", ".join(missing)))
        if item["design"] not in PITFALL_DESIGNS:
            raise ValueError("%s: unknown design %s" % (where, item["design"]))
        if item["severity_hint"] not in PITFALL_SEVERITIES:
            raise ValueError("%s: unknown severity_hint" % where)
        parsed = urlparse(str(item["source_url"]))
        if parsed.scheme not in ("https", "http") or not parsed.netloc:
            raise ValueError("%s: source_url must be an http(s) URL" % where)
        if item["id"] in seen:
            raise ValueError("%s: duplicate id" % where)
        seen.add(item["id"])
    if design is None:
        return items
    return [i for i in items if i["design"] == design]
REVIEW_CRITERIA_KINDS = {"decision", "evaluation_item", "evaluation_form", "process",
                         "rejection_reason", "ethics"}
FORM_STATUSES = {"items_public", "not_public", "not_found"}


def load_review_criteria() -> Dict[str, object]:
    """Load review_criteria_ko.json (journals, items, common_criteria), validated.

    Data only: not part of FILES and not used by prompt_context.
    """
    data = json.loads((KNOWLEDGE_DIR / "review_criteria_ko.json").read_text(encoding="utf-8"))
    journals = {j["journal_id"]: j for j in data["journals"]}
    for journal in journals.values():
        if journal.get("evaluation_form_status") not in FORM_STATUSES:
            raise ValueError("review_criteria:%s: bad evaluation_form_status" % journal["journal_id"])
    seen = set()
    for item in list(data["items"]) + list(data["common_criteria"]):
        where = "review_criteria:%s" % item.get("id")
        _check_item(item, where)
        if item["id"] in seen:
            raise ValueError("%s: duplicate id" % where)
        seen.add(item["id"])
    for item in data["items"]:
        where = "review_criteria:%s" % item["id"]
        if item["journal_id"] not in journals:
            raise ValueError("%s: unknown journal_id" % where)
        if item.get("kind") not in REVIEW_CRITERIA_KINDS:
            raise ValueError("%s: unknown kind" % where)
    for item in data["common_criteria"]:
        unknown = set(item.get("source_journals", [])).difference(journals)
        if not item.get("source_journals") or unknown:
            raise ValueError("review_criteria:%s: bad source_journals" % item["id"])
    return data


ARTICLE_TYPES = {"protocol", "review", "conceptual", "methods", "commentary"}


def load_article_type_checklists(article_type: Optional[str] = None,
                                 subtype: Optional[str] = None) -> List[Dict[str, object]]:
    """Load article_type_checklists.json in file (= priority) order, validated.

    An item with a non-empty "subtypes" list applies only to those subtypes.
    """
    data = json.loads((KNOWLEDGE_DIR / "article_type_checklists.json").read_text(encoding="utf-8"))
    items, seen = data.get("items", []), set()
    for item in items:
        where = "article_type_checklists:%s" % item.get("id")
        _check_item(item, where)
        if item["id"] in seen:
            raise ValueError("%s: duplicate id" % where)
        seen.add(item["id"])
        if item.get("article_type") not in ARTICLE_TYPES or item.get("role") not in ("A", "B"):
            raise ValueError("%s: bad article_type/role" % where)
    if article_type is None:
        return items
    return [i for i in items if i["article_type"] == article_type
            and (not i.get("subtypes") or subtype in i["subtypes"])]
