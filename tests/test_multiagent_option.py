"""The multi-agent mode needs the optional LangGraph package, so the screen offers it only when usable."""
from pathlib import Path

from media_review import cli_status

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "media_review" / "web"


def test_graph_available_follows_runtime_and_swallows_errors(monkeypatch):
    monkeypatch.setattr("media_review.graph.runtime.available", lambda: True)
    assert cli_status.graph_available() is True
    monkeypatch.setattr("media_review.graph.runtime.available", lambda: False)
    assert cli_status.graph_available() is False

    def boom():
        raise RuntimeError("no langgraph")
    monkeypatch.setattr("media_review.graph.runtime.available", boom)
    assert cli_status.graph_available() is False


def test_backend_status_reports_graph_as_boolean(monkeypatch):
    monkeypatch.setattr(cli_status, "find_cli", lambda name: None)
    monkeypatch.setattr(cli_status, "ollama_available", lambda: False)
    monkeypatch.setattr(cli_status, "cli_auth", lambda name: (False, ""))
    assert isinstance(cli_status.backend_status()["graph"], bool)


def test_screen_hides_multiagent_unless_the_server_says_it_works():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    script = (WEB / "app.js").read_text(encoding="utf-8")
    assert '<div id="graph-row" hidden>' in html
    assert 'id="orchestrator-graph"' in html
    assert '$("graph-row").hidden = !status.graph' in script
    assert 'if (!status.graph) $("orchestrator-graph").checked = false' in script
    assert 'fd.append("orchestrator", $("orchestrator-graph").checked ? "graph" : "pipeline")' in script
