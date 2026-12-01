import json
import sys
from dataclasses import replace

from media_review.cli import _config_from_args, build_parser
from media_review.config import ReviewConfig
from media_review.pipeline import _cache_key, _effective_prompt_version
from test_arbiter_replay import make_run
from test_graph_pipeline import PipelineStub, _require_langgraph, _run
from tools.graph_ab import arbiter_replay, run_ab


def test_graph_cache_identity_is_shared_until_arbitration():
    enabled = ReviewConfig(orchestrator="graph")
    disabled = replace(enabled, arbiter=False)
    assert _cache_key(enabled, "fixed") == _cache_key(disabled, "fixed") == "5c31632844048b3e"
    key = _effective_prompt_version(enabled)
    assert "-graph-arbiter-v1" in key
    assert _effective_prompt_version(disabled) == key.replace("-graph-arbiter-v1", "-graph-arbiter-off")
    pipeline = ReviewConfig()
    assert _effective_prompt_version(pipeline) == _effective_prompt_version(replace(pipeline, arbiter=False))


def test_no_arbiter_ab_flag_reaches_graph_config_only(tmp_path, monkeypatch, capsys):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "papers": [{"id": "p1", "pdf": "paper.pdf", "expected_issues": []}],
    }), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", [
        "run_ab", str(manifest), "--output", str(tmp_path / "output"), "--no-arbiter", "--dry-run",
    ])
    assert run_ab.main() == 0
    pipeline, graph = json.loads(capsys.readouterr().out)
    parser = build_parser()
    assert "--no-arbiter" not in pipeline["command"]
    assert _config_from_args(parser.parse_args(pipeline["command"][3:])).arbiter is True
    assert _config_from_args(parser.parse_args(graph["command"][3:])).arbiter is False
    assert parser.parse_args(["paper.pdf", "--orchestrator", "graph"]).arbiter is True


def test_replay_accepts_empty_record_from_explicitly_disabled_run(tmp_path):
    run = make_run(tmp_path, arbiter=True)
    dialogue = {"challenges": [], "final": {},
                "arbiter": {"findings": 2, "merges": [], "rulings": [], "rejected": []}}
    (run / "dialogue.json").write_text(json.dumps(dialogue), encoding="utf-8")
    (run / "run_state.json").write_text('{"arbiter": false}', encoding="utf-8")
    calls = []

    def chat(system, prompt):
        calls.append(prompt)
        return '{"merges": [], "rulings": []}'

    result = arbiter_replay.replay(run, None, chat)
    assert len(calls) == 1
    assert result["findings"] == 2


def test_arbiter_off_skips_only_its_model_call(tmp_path, monkeypatch):
    _require_langgraph()
    runs = {}
    for label, options in (("default", {}), ("enabled", {"arbiter": True}),
                           ("disabled", {"arbiter": False})):
        _, directory, _ = _run(tmp_path / label, monkeypatch, orchestrator="graph",
                              llm=PipelineStub(), **options)
        dialogue, trace, state, log = (
            json.loads((directory / name).read_text(encoding="utf-8"))
            for name in ("dialogue.json", "graph_trace.json", "run_state.json", "call_log.json")
        )
        calls = [entry["stage"] for entry in log if entry["stage"].startswith("graph_")]
        runs[label] = (dialogue, trace, state, calls)

    default, default_trace, _, default_calls = runs["default"]
    enabled, enabled_trace, _, enabled_calls = runs["enabled"]
    disabled, disabled_trace, disabled_state, disabled_calls = runs["disabled"]
    assert default == enabled
    assert default_trace["calls_used"] == enabled_trace["calls_used"] == 7
    assert default_calls == enabled_calls
    stage = "graph_chief_arbiter"
    assert default_calls.count(stage) == 1
    assert disabled_calls == [call for call in default_calls if call != stage]
    assert disabled_trace["calls_used"] == 6
    assert [node["node"] for node in disabled_trace["nodes"]] == [
        node["node"] for node in default_trace["nodes"]]
    assert disabled_state["arbiter"] is False
    assert disabled.pop("arbiter") == {"findings": 2, "merges": [], "rulings": [], "rejected": []}
    default.pop("arbiter")
    assert disabled == default


def test_run_ab_passes_model_tier_only_when_given(tmp_path, monkeypatch, capsys):
    manifest = tmp_path / "manifest.json"
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(b"%PDF")
    manifest.write_text(json.dumps({"papers": [{"id": "p1", "pdf": "p.pdf", "expected_issues": []}]}),
                        encoding="utf-8")
    for extra, expected in (([], False), (["--model-tier", "uniform"], True)):
        monkeypatch.setattr(sys, "argv", ["run_ab", str(manifest), "--output", str(tmp_path / "o"),
                                          "--only", "graph", "--dry-run"] + extra)
        assert run_ab.main() == 0
        plan = json.loads(capsys.readouterr().out)
        command = plan[0]["command"]
        assert ("--model-tier" in command) is expected
        if expected:
            assert command[command.index("--model-tier") + 1] == "uniform"
