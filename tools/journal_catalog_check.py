"""Offline provenance, schema and expiry checks for the domestic catalog."""
import argparse
import json
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
if __package__ in ("", None):
    sys.path.insert(0, str(ROOT))

from media_review.fields import FIELDS
from media_review.journals import JournalCatalog

MAX_AGE = 400
URL_FIELDS = ("homepage_url", "submission_url", "rules_url", "scope_source_url")


def https(value):
    if not isinstance(value, str) or any(char.isspace() for char in value):
        return False
    try:
        url = urlsplit(value)
        return url.scheme == "https" and bool(url.hostname) and url.username is None
    except ValueError:
        return False


def validate(data, today):
    rows = data.get("journals") if isinstance(data, dict) else None
    if not isinstance(rows, list) or not rows:
        return ["journals: expected a non-empty array"], []
    errors, ages = [], []
    counts = Counter(row.get("journal_id") for row in rows
                     if isinstance(row, dict) and isinstance(row.get("journal_id"), str))
    sources = Counter(row.get("source_url") for row in rows
                      if isinstance(row, dict) and isinstance(row.get("source_url"), str))
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            errors.append(f"row {index}: expected an object")
            continue
        jid = row.get("journal_id")
        label = jid if isinstance(jid, str) else str(index)
        def error(reason):
            errors.append(f"{label}: {reason}")
        if not isinstance(jid, str) or not re.fullmatch("[a-z]+(?:-[a-z]+)*", jid):
            error("invalid journal_id")
        elif counts[jid] > 1:
            error("duplicate journal_id")
        for key in ("name", "publisher", "source_url", "checked_at"):
            if not isinstance(row.get(key), str) or not row[key].strip():
                error(f"missing {key}")
        if not https(row.get("source_url")):
            error("source_url must be HTTPS")
        elif sources[row["source_url"]] > 1:
            error("duplicate source_url")
        indexes = row.get("indexing")
        if not isinstance(indexes, list) or not indexes or any(
                not isinstance(x, str) or x not in JournalCatalog.ALLOWED_INDEXES for x in indexes):
            error("invalid indexing")
        if row.get("metrics") != {} or not isinstance(row.get("recent_articles"), list):
            error("expected empty metrics and recent_articles array")
        checked = row.get("checked_at")
        try:
            if not isinstance(checked, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", checked):
                raise ValueError
            age = (today - date.fromisoformat(checked)).days
            ages.append((label, age, MAX_AGE - age))
            if not 0 <= age <= MAX_AGE:
                error("checked_at is expired or future-dated")
        except ValueError:
            error("invalid checked_at")
        constraints = row.get("constraints")
        if not isinstance(constraints, dict):
            error("missing constraints")
            continue
        fields = constraints.get("fields")
        if not isinstance(fields, list) or not fields or any(
                not isinstance(x, str) or x not in FIELDS for x in fields):
            error("invalid fields")
        if "KCI" in (indexes if isinstance(indexes, list) else []):
            if constraints.get("kci_status") not in ("\ub4f1\uc7ac", "\uc6b0\uc218\ub4f1\uc7ac", "\ub4f1\uc7ac\ud6c4\ubcf4", "\ud6c4\ubcf4"):
                error("invalid kci_status")
            if not re.fullmatch(r"\d{4}-[\dX]{4}", str(constraints.get("issn"))):
                error("invalid ISSN")
        for key in ("fields_basis", "source_note"):
            if not isinstance(constraints.get(key), str) or not constraints[key].strip():
                error(f"missing {key}")
        scope = row.get("scope")
        if not isinstance(scope, str):
            error("scope must be a string")
        missing = {key for key in URL_FIELDS if key != "scope_source_url" and not constraints.get(key)}
        has_scope = isinstance(scope, str) and bool(scope.strip())
        if not has_scope:
            missing.add("scope")
        if has_scope != bool(constraints.get("scope_source_url")):
            error("scope and scope_source_url must be supplied together")
        for key in URL_FIELDS:
            if key not in constraints or (constraints[key] is not None and not https(constraints[key])):
                error(f"{key} must be null or an HTTPS URL")
        markers = constraints.get("unverified")
        if not isinstance(markers, list) or any(not isinstance(x, str) for x in markers):
            error("invalid unverified list")
        else:
            # Older entries call out missing journal-specific scope explicitly.
            marked = {"scope" if x == "scope(journal-specific)" else x for x in markers}
            if len(marked) != len(markers) or marked != missing:
                error("unverified differs from empty fields: " + ", ".join(sorted(missing)))
    return errors, ages


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", nargs="?", type=Path, default=ROOT / "journal_catalog.json")
    args = parser.parse_args(argv)
    try:
        data = json.loads(args.catalog.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 1
    errors, ages = validate(data, date.today())
    for name, age, remaining in ages:
        print(f"{name}: age={age}d, expires in {remaining}d")
    for error in errors:
        print(error, file=sys.stderr)
    print(f"{len(ages)} dated entries; {len(errors)} errors")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
