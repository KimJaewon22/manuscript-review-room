import json
from datetime import date
from pathlib import Path

import pytest

from tools.journal_catalog_add import main
from tools.journal_catalog_check import validate


@pytest.fixture
def inputs(tmp_path):
    original = json.loads(Path("journal_catalog.json").read_bytes())["journals"][0]
    original["checked_at"] = date.today().isoformat()
    compact = json.dumps(original, ensure_ascii=False, separators=(",", ":"))
    before = ('{"journals": [\r\n    ' + compact + '\r\n  ], "other": true}').encode()
    catalog = tmp_path / "catalog.json"
    catalog.write_bytes(before)
    row = {
        "journal_id": "verified-test", "name": "시험 학술지", "publisher": "시험 학회",
        "issn": "1234-567X", "kci_status": "등재", "kci_page": "https://www.kci.go.kr/fixture",
        "fields": ["communication-theory"], "fields_basis": "확인한 분야",
    }

    def run(rows, *flags):
        path = tmp_path / "candidates.json"
        path.write_text(json.dumps(rows), encoding="utf-8")
        return main([str(path), "--catalog", str(catalog), *flags])

    return run, catalog, before, row, original


def test_dry_run_and_write_preserve_original(inputs, capsys):
    run, catalog, before, row, original = inputs
    assert run([row]) == 0
    assert "추가될 1건" in capsys.readouterr().out
    assert catalog.read_bytes() == before
    assert run([row], "--write") == 0
    after = catalog.read_bytes()
    prefix, suffix = before.split(b"\r\n  ]")
    assert after.startswith(prefix + b",\r\n")
    assert after.endswith(b"\r\n  ]" + suffix)
    data = json.loads(after)
    assert data["journals"][0] == original
    assert not validate(data, date.today())[0]
    assert data["journals"][1]["constraints"]["unverified"] == [
        "homepage_url", "submission_url", "rules_url", "scope",
    ]


def test_complete_candidate(inputs):
    run, catalog, _, row, _ = inputs
    row.update(scope="연구 범위", **{key: "https://example.org/info" for key in
               ("homepage_url", "submission_url", "rules_url", "scope_source_url")})
    assert run([row], "--write") == 0
    assert json.loads(catalog.read_bytes())["journals"][1]["constraints"]["unverified"] == []


@pytest.mark.parametrize(("changes", "message"), [
    ({"scope": "범위"}, "함께 입력"),
    ({"homepage_url": "http://example.org"}, "HTTPS"),
    ({"kci_page": "http://example.org"}, "HTTPS"),
    ({"fields": ["unknown"]}, "fields"),
    ({"journal_id": "example-item", "name": "EXAMPLE - DELETE"}, "EXAMPLE"),
])
def test_errors_are_reported_without_writing_partial_batch(inputs, capsys, changes, message):
    run, catalog, before, row, _ = inputs
    assert run([row, dict(row, **changes)], "--write") == 1
    error = capsys.readouterr().err
    assert "후보 2행" in error and message in error
    assert catalog.read_bytes() == before


@pytest.mark.parametrize(("field", "label"), [
    ("journal_id", "journal_id"), ("issn", "ISSN"), ("kci_page", "kci_page"),
])
def test_duplicate_against_catalog_and_between_candidates(inputs, capsys, field, label):
    run, catalog, before, row, original = inputs
    existing = {"journal_id": original["journal_id"], "issn": original["constraints"]["issn"],
                "kci_page": original["source_url"]}
    assert run([dict(row, **{field: existing[field]})], "--write") == 1
    assert label + " 중복" in capsys.readouterr().err
    second = dict(row, journal_id="other-test", issn="8765-4321", kci_page="https://www.kci.go.kr/other")
    second[field] = row[field]
    assert run([row, second], "--write") == 1
    assert f"후보 2행: {label} 중복 (후보 1행)" in capsys.readouterr().err
    assert catalog.read_bytes() == before


def test_can_seed_an_empty_catalog(inputs):
    run, catalog, _, row, _ = inputs
    catalog.write_bytes(b'{"journals": []}\n')
    assert run([row], "--write") == 0
    after = catalog.read_bytes()
    assert after.startswith(b'{"journals": [\n')
    assert after.endswith(b']}\n')
    assert not validate(json.loads(after), date.today())[0]
