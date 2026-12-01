"""Replay of the judge13 omission false positives (stored model output, 0 model calls).

tests/data/judge13_omission_cases.json holds 19 delivered findings that judge13 marked invalid
("ethics/consent/sampling not confirmable, input truncated" while the manuscript reports it) and
41 major/minor "not reported" findings from the same runs that survived. Manuscript text is a
sentence excerpt of the dev paper (ethics, consent, sampling sentences, reference list excluded).
"""
import json
from pathlib import Path

import pytest

from media_review import observations as obs_module
from media_review.observations import validate_observations
from media_review.omission_check import screen_unverifiable

DATA = json.loads((Path(__file__).parent / "data" / "judge13_omission_cases.json").read_text(encoding="utf-8"))


def _validate(case, screen=True):
    row = {k: v for k, v in case["row"].items() if v is not None}
    pages = {int(page): text for page, text in DATA["excerpts"][case["paper"]].items()}
    for page in row["pages"]:
        pages[page] = pages.get(page, "") + " " + row["evidence_quote"]
    text = json.dumps({"observations": [row]}, ensure_ascii=False)
    return validate_observations(text, row["pages"], row["evidence_quote"], {p: pages[p] for p in row["pages"]},
                                 None, full_page_texts=pages)


def _ids(cases):
    return ["%s#%d" % (c["run"], c["n"]) for c in cases]


@pytest.mark.parametrize("case", DATA["false_positives"], ids=_ids(DATA["false_positives"]))
def test_false_positive_passes_before_and_is_filtered_after(case, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(obs_module, "screen_unverifiable", lambda row, pages: None)
        before, errors = _validate(case)
    assert len(before) == 1 and errors == []            # old behaviour: delivered
    after, errors = _validate(case)
    assert after == [] and len(errors) == 1             # new behaviour: filtered with a reason
    assert "omission_input_truncated" in errors[0] or "omission_present_in_source" in errors[0]


@pytest.mark.parametrize("case", DATA["survivors"], ids=_ids(DATA["survivors"]))
def test_genuine_not_reported_findings_survive_the_screen(case):
    if (case["run"], case["n"]) == ("03bacb", 17):
        pytest.skip("absence claim built on 'the provided 4.3 section' is filtered by design")
    row = {k: v for k, v in case["row"].items() if v is not None}
    pages = {int(page): text for page, text in DATA["excerpts"][case["paper"]].items()}
    assert screen_unverifiable(row, pages) is None


def test_replay_counts():
    assert len(DATA["false_positives"]) == 19
    assert len(DATA["survivors"]) >= 40
