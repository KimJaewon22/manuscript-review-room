"""Replay of the chief arbiter on a finished run: model-free, fake chat."""
import json

import pytest

from tools.graph_ab import arbiter_replay as replay

ROW = {"agent_id": "theory", "severity": "major", "confidence": "high", "impact": "영향", "action": "조치",
       "pages": [2], "evidence_quote": "표본 제외 기준이", "claim": "표본 제외 흐름이 보고되지 않았다"}


def make_run(tmp_path, arbiter=False):
    run = tmp_path / "run"
    (run / "chunks").mkdir(parents=True)
    (run / "chunks" / "C001.txt").write_text(
        "--- PAGE 2 ---\n표본 제외 기준이 조건별로 보고되지 않았다.\n--- PAGE 3 ---\n응답률", encoding="utf-8")
    dup = dict(ROW, severity="minor", confidence="medium", claim="표본 제외 흐름이 조건별로 보고되지 않았다")
    (run / "result.json").write_text(json.dumps({"observations": [ROW, dup]}), encoding="utf-8")
    dialogue = {"challenges": [], "final": {}}
    if arbiter:
        dialogue["arbiter"] = {}
    (run / "dialogue.json").write_text(json.dumps(dialogue), encoding="utf-8")
    return run


def test_page_texts_are_read_from_chunk_markers(tmp_path):
    assert replay.load_page_texts(make_run(tmp_path)) == {
        2: "표본 제외 기준이 조건별로 보고되지 않았다.", 3: "응답률"}


def test_a_valid_merge_removes_the_duplicate_only(tmp_path):
    answer = json.dumps({"merges": [{"keep": "F1", "merged": ["F2"], "reason": "같은 문제를 두 번 지적했다"}]},
                        ensure_ascii=False)
    out = replay.replay(make_run(tmp_path), None, lambda system, prompt: answer)
    assert (out["observations_before"], out["observations_after"]) == (2, 1)
    assert len(out["removed"]) == 1 and not out["rejected"]


def test_bad_output_changes_nothing(tmp_path):
    out = replay.replay(make_run(tmp_path), None, lambda system, prompt: "not json")
    assert out["observations_after"] == 2 and out["rejected"][0]["reason"] == "invalid_json"


def test_a_run_that_already_had_the_arbiter_is_refused(tmp_path):
    with pytest.raises(ValueError):
        replay.replay(make_run(tmp_path, arbiter=True), None, lambda system, prompt: "{}")
