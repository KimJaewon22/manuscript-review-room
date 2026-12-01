import json

from tools.graph_ab import paired


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_before_and_after_are_read_from_the_same_run_and_scored_with_one_key(tmp_path, monkeypatch):
    run = tmp_path / "out" / "p1" / "graph" / "abc" / "balanced-cross"
    obs = lambda n: [{"claim": "c%d" % i, "pages": [1], "evidence_quote": "q", "severity": "minor"} for i in range(n)]
    _write(run / "cache" / "k" / "balanced" / "reviewers" / "A.json", {"artifacts": [{"observations": obs(2)}]})
    _write(run / "cache" / "k" / "balanced" / "reviewers" / "B.json", {"artifacts": [{"observations": obs(1)}]})
    _write(run / "result.json", {"observations": obs(5)})
    _write(run / "graph_trace.json", {"calls_used": 11, "loops": 1})
    key = tmp_path / "key.json"
    _write(key, {"injections": [{"type": "sample_size", "page": 3}, {"type": "unanswered_rq", "page": 2}]})
    seen = []

    def fake_score(observations, answer_key):
        seen.append((len(observations), answer_key["injections"][0]["type"]))
        hit = len(observations) >= 5          # only the final report contains the fault
        return {"overall": {"injected": 2, "detected": 2 if hit else 1},
                "unmatched_observation_count": len(observations) - 1,
                "per_injection": [{"type": "sample_size", "page": 3, "detected": hit, "type_only": True},
                                  {"type": "unanswered_rq", "page": 2, "detected": True, "type_only": True}]}

    monkeypatch.setattr(paired, "score", fake_score)
    summary = {"papers": [{"id": "p1", "pdf": "p1.pdf", "answer_key": str(key)}],
               "runs": [{"id": "p1", "orchestrator": "graph", "result": str(run / "result.json"),
                         "llm_calls": 20, "seconds": 900.0, "skipped": [], "dialogue": {}}]}
    rows = paired.paired(summary)
    assert seen == [(3, "sample_size"), (5, "sample_size")]          # 2+1 reviewer findings, then the report
    row = rows[0]
    assert (row["detected_before"], row["detected_after"]) == (1, 2)
    assert (row["observations_before"], row["observations_after"]) == (3, 5)
    assert row["graph_calls"] == 11 and row["loops"] == 1
    text = paired.render(rows)
    assert "1 → " not in text and "(+1)" in text and "('p1', 'sample_size', 3)" in text
    assert "그래프 때문에 잃은 주입: 없음" in text
