import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from media_review.journal_fit import concepts, contains
from media_review.journals import JournalCatalog
from tools.journal_catalog_check import validate

ROOT = Path(__file__).resolve().parents[1]


def test_catalog_provenance_and_offline_validation():
    data = json.loads((ROOT / "journal_catalog.json").read_text(encoding="utf-8"))
    errors, ages = validate(data, date(2026, 11, 30))
    assert not errors
    assert len(ages) == 50
    # Pick a journal that still has unverified fields so clearing the list is an error.
    row = next(j for j in reversed(data["journals"]) if j["constraints"]["unverified"])
    row["source_url"] = "http://unverified.example"
    row["constraints"]["unverified"] = []
    row["constraints"]["fields"] = ["invented"]
    row["journal_id"] = data["journals"][0]["journal_id"]
    errors, _ = validate(data, date(2026, 11, 30))
    assert all(any(reason in error for error in errors)
               for reason in ("HTTPS", "unverified", "invalid fields", "duplicate journal_id"))


def test_expiry_warning_and_existing_refusal(tmp_path):
    data = json.loads((ROOT / "journal_catalog.json").read_text(encoding="utf-8"))
    row = data["journals"][0]
    path = tmp_path / "journals.json"
    def dated(age):
        row["checked_at"] = (date.today() - timedelta(days=age)).isoformat()
        path.write_text(json.dumps({"journals": [row]}), encoding="utf-8")
    dated(340)
    with pytest.warns(UserWarning, match="60\uc77c"):
        assert JournalCatalog(path).load()
    dated(401)
    with pytest.raises(ValueError, match="stale"):
        JournalCatalog(path).load()


def test_lexical_equivalences_and_particle_boundaries():
    assert concepts("\uc2e0\ub8b0\ub97c \uc2e0\ub8b0\uc758 \uc54c\uace0\ub9ac\uc998\uc740 \ud5c8\uc704 \uc815\ubcf4\ub97c") == {
        "\uc2e0\ub8b0", "\uc54c\uace0\ub9ac\uc998", "\ud5c8\uc704\uc815\ubcf4"}
    assert concepts("trust algorithms misinformation") == concepts("\uc2e0\ub8b0 \uc54c\uace0\ub9ac\uc998 \ud5c8\uc704\uc815\ubcf4")
    assert not contains("\ube44\uc2e0\ub8b0", "\uc2e0\ub8b0")
    assert not contains("algorithmic", "algorithm")
