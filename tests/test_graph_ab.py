import json
import sys

from tools.graph_ab import run_ab, score


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_dry_run_never_launches_model_or_creates_output(tmp_path, monkeypatch, capsys):
    manifest, output = tmp_path / "manifest.json", tmp_path / "output"
    write(manifest, {"papers": [
        {"id": "public1", "pdf": "p1.pdf", "expected_issues": []},
        {"id": "public2", "pdf": "p2.pdf", "expected_issues": []},
        {"id": "fault1", "pdf": "f1.pdf", "answer_key": "key.json"},
    ]})
    monkeypatch.setattr(sys, "argv", ["run_ab", str(manifest), "--output", str(output), "--dry-run"])

    def forbidden(*_args, **_kwargs):
        raise AssertionError("dry-run attempted to launch a process")

    monkeypatch.setattr(run_ab.subprocess, "run", forbidden)
    assert run_ab.main() == 0
    plans = json.loads(capsys.readouterr().out)
    assert [(row["id"], row["orchestrator"]) for row in plans] == [
        (case, mode) for case in ("public1", "public2", "fault1") for mode in ("pipeline", "graph")]
    assert len({row["root"] for row in plans}) == 6
    assert not output.exists()


def test_scoring_combines_manual_and_faultbench_metrics(tmp_path):
    result, key = tmp_path / "result.json", tmp_path / "answer_key.json"
    write(result, {
        "observations": [{"id": "obs01", "claim": "RQ999가 답을 얻지 못했다", "pages": [4],
                          "severity": "minor", "confidence": "high", "evidence_quote": "漢字 RQ999"}],
        "revisions": [{"reason": "질문의 분석 근거가 필요하다", "proposed_text": "대상 범위 漢"}],
        "quality": {"observations_valid": 1, "observations_rejected": 1},
    })
    write(key, {"injections": [{"type": "unanswered_rq", "page": 4, "original": "", "changed": "RQ999"}]})
    run = {"orchestrator": "graph", "result": str(result), "llm_calls": 11,
           "seconds": 2.0, "wall_seconds": 3.0, "dialogue": None, "exit_code": 0, "skipped": []}
    summary = {"runs": [{**run, "id": case} for case in ("public1", "fault1")],
               "papers": [{"id": "public1", "expected_issues": [
                   {"id": "P1", "description": "검토 대상", "pages": [4]}]},
                          {"id": "fault1", "answer_key": str(key)}]}
    manual = {"public1": {"graph": {"expected_issues": {"P1": "hit"}, "false_positive_ids": []}}}
    scored = score.score_runs(summary, manual)
    public, fault = scored["runs"]
    assert public["expected"]["recall"] == public["manual_precision"] == 1.0
    assert public["han_characters"] == 1 and not public["han_zero"]
    assert public["validation_pass_ratio"] == 0.5
    assert fault["faultbench"]["overall"]["detection_rate"] == 1.0
    assert "검토 대상" in score.markdown(scored) and "obs01" in score.markdown(scored)
