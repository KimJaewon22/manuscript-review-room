import subprocess
from types import SimpleNamespace

import pytest

from media_review.cli import main
from media_review.config import ReviewConfig
from media_review.llm import ClaudeCliBackend, CodexCliBackend, OllamaBackend, create_backend
from media_review.cli_status import cli_logged_in, preferred_backend
from media_review.models import Observation, ReviewArtifact
from media_review.observations import render_evidence_trace
from media_review.pipeline import ReviewPipeline
from media_review.security import SecurityError


def test_default_remains_ollama():
    assert isinstance(create_backend(ReviewConfig()), OllamaBackend)


def test_codex_requires_consent():
    with pytest.raises(SecurityError, match="allow-external"):
        create_backend(ReviewConfig(backend="codex"))


def test_codex_rejects_api_key_presence(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "placeholder")
    with pytest.raises(SecurityError, match="subscription login"):
        create_backend(ReviewConfig(backend="codex", allow_external=True))


def test_codex_subprocess_receives_prompt_on_stdin(monkeypatch):
    calls = []
    monkeypatch.setattr("media_review.llm.shutil.which", lambda name: r"C:\npm\codex.cmd")

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout='{"ok":true}\n', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    backend = create_backend(ReviewConfig(backend="codex", allow_external=True))
    assert backend.chat("system", "manuscript", json_mode=True) == '{"ok":true}'
    command, kwargs = calls[0]
    assert command[:2] == [r"C:\npm\codex.cmd", "exec"] and command[-1] == "-"
    assert "--sandbox" in command and "read-only" in command
    assert "manuscript" in kwargs["input"]
    assert kwargs["timeout"] == 420
    assert kwargs["capture_output"] is True


def test_codex_timeout_is_reported_without_retry(monkeypatch):
    calls = []
    monkeypatch.setattr("media_review.llm.shutil.which", lambda name: r"C:\npm\codex.cmd")

    def fake_run(*args, **kwargs):
        calls.append(1)
        raise subprocess.TimeoutExpired("codex", 1, stderr=b"deadline")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr("media_review.llm.time.sleep", lambda _: None)
    backend = CodexCliBackend(ReviewConfig(backend="codex", allow_external=True, request_retries=1))
    from media_review.llm import CliCallError
    with pytest.raises(CliCallError) as error:
        backend.chat("s", "u")
    assert error.value.reason == "timeout" and error.value.stderr == "deadline"
    assert len(calls) == 1


def test_cli_error_extracts_only_structured_error_summary(monkeypatch):
    import json
    from media_review.llm import CliCallError
    monkeypatch.setattr("media_review.llm.shutil.which", lambda _name: "claude.exe")
    calls = []
    def fake_run(*args, **kwargs):
        calls.append(1)
        return SimpleNamespace(returncode=1, stdout=json.dumps({
                            "type": "result", "is_error": True,
                            "subtype": "error_during_execution",
                            "result": "login expired",
                        }), stderr="")
    monkeypatch.setattr("media_review.llm.subprocess.run", fake_run)
    backend = ClaudeCliBackend(ReviewConfig(backend="claude", allow_external=True,
                                            request_retries=1))
    with pytest.raises(CliCallError) as error:
        backend.chat("system", "private prompt")
    assert error.value.exit_code == 1
    assert error.value.stdout_summary == "error_during_execution login expired"
    assert "private prompt" not in error.value.stdout_summary
    assert len(calls) == 2


def test_pipeline_rejects_codex_before_extraction(tmp_path):
    with pytest.raises(SecurityError):
        ReviewPipeline(ReviewConfig(backend="codex", output_root=tmp_path))
    assert not list(tmp_path.iterdir())


def test_cli_rejects_codex_without_opt_in(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["review", "paper.pdf", "--backend", "codex"])
    with pytest.raises(SystemExit, match="allow-external"):
        main()
    assert "OpenAI via Codex CLI" in capsys.readouterr().err


def test_cli_rejects_claude_without_opt_in(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["review", "paper.pdf", "--backend", "claude"])
    with pytest.raises(SystemExit, match="allow-external"):
        main()
    assert "sent externally" in capsys.readouterr().err


def test_claude_requires_upload_consent():
    with pytest.raises(SecurityError, match="consent"):
        create_backend(ReviewConfig(backend="claude"))


@pytest.mark.parametrize("name", ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"])
def test_claude_rejects_anthropic_key_environment(monkeypatch, name):
    monkeypatch.setenv(name, "")
    with pytest.raises(SecurityError, match="Anthropic API key"):
        create_backend(ReviewConfig(backend="claude", allow_external=True))


def test_claude_uses_json_cli_without_tools_or_files(monkeypatch):
    calls = []
    monkeypatch.setattr("media_review.llm.shutil.which", lambda name: r"C:\npm\claude.cmd")

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout='{"result":"{\\"ok\\":true}"}')

    monkeypatch.setattr(subprocess, "run", fake_run)
    backend = create_backend(ReviewConfig(backend="claude", allow_external=True))
    assert backend.chat("system", "manuscript", json_mode=True) == '{"ok":true}'
    command, kwargs = calls[0]
    assert command[:4] == [r"C:\npm\claude.cmd", "-p", "--output-format", "json"]
    assert command[command.index("--tools") + 1] == ""
    assert "--no-session-persistence" in command
    assert "manuscript" in kwargs["input"]
    assert kwargs["cwd"] != str(__import__("pathlib").Path.cwd())
    assert kwargs["capture_output"] is True


def test_login_detection_uses_only_cli_exit_code(monkeypatch):
    calls = []
    monkeypatch.setattr("media_review.cli_status.shutil.which",
                        lambda name: r"C:\npm\%s.cmd" % name)

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout='{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"firstParty"}', stderr="")

    monkeypatch.setattr("media_review.cli_status.subprocess.run", fake_run)
    assert cli_logged_in("claude") is True
    assert calls == [[r"C:\npm\claude.cmd", "auth", "status"]]
    assert preferred_backend({"claude": True, "codex": True}) == "cross"
    assert preferred_backend({"claude": False, "codex": True}) == "codex"
    assert preferred_backend({"claude": True, "codex": False}) == "claude"
    assert preferred_backend({"claude": False, "codex": False}) == "ollama"


def test_login_detection_does_not_read_token_files(monkeypatch):
    calls = []
    monkeypatch.setattr("media_review.cli_status.shutil.which",
                        lambda name: r"C:\npm\%s.cmd" % name)

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr("media_review.cli_status.subprocess.run", fake_run)
    assert cli_logged_in("claude") is False
    assert calls == [[r"C:\npm\claude.cmd", "auth", "status"]]


def test_login_detection_resolves_windows_cmd_and_missing_cli(monkeypatch):
    calls = []
    paths = {"codex": r"C:\Users\tester\AppData\Roaming\npm\codex.cmd",
             "claude": r"C:\Users\tester\AppData\Roaming\npm\claude.cmd"}
    which_calls = []

    def which(name):
        which_calls.append(name)
        return paths.get(name)

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="Logged in using ChatGPT", stderr="")

    assert cli_logged_in("codex", run=fake_run, which=which) is True
    assert calls == [[paths["codex"], "login", "status"]]
    paths.clear()
    assert cli_logged_in("claude", run=fake_run, which=which) is False
    assert calls == [[r"C:\Users\tester\AppData\Roaming\npm\codex.cmd",
                      "login", "status"]]
    assert which_calls == ["codex", "claude"]


def test_cli_backends_resolve_windows_cmd_paths(monkeypatch):
    calls = []
    paths = {"codex": r"C:\npm\codex.cmd", "claude": r"C:\npm\claude.cmd"}
    monkeypatch.setattr("media_review.llm.shutil.which", lambda name: paths[name])
    monkeypatch.setattr("media_review.llm.subprocess.run",
                        lambda command, **kwargs: calls.append(command) or
                        SimpleNamespace(returncode=0, stdout='{"result":"ok"}'))
    config = ReviewConfig(backend="codex", allow_external=True)
    CodexCliBackend(config).chat("s", "u")
    ClaudeCliBackend(config).chat("s", "u")
    assert calls[0][0] == paths["codex"]
    assert calls[1][0] == paths["claude"]


@pytest.mark.parametrize("backend,cls", [
    ("codex", CodexCliBackend), ("claude", ClaudeCliBackend),
])
def test_cli_backend_reports_missing_executable(monkeypatch, backend, cls):
    monkeypatch.setattr("media_review.cli_status.shutil.which", lambda _name: None)
    # Installer folders may hold a real CLI on a dev PC; hide them too.
    monkeypatch.setattr("media_review.cli_status._fallback_dirs", lambda _name: [])
    instance = cls(ReviewConfig(backend=backend, allow_external=True))
    with pytest.raises(RuntimeError, match="CLI not found on PATH"):
        instance.chat("system", "user")


def test_public_reviewer_name_does_not_change_internal_id():
    review = ReviewArtifact(
        "industry", "기존 내부 제목", "",
        observations=[Observation("major", "claim", [2], "quote", "impact", "action", "high")],
    )
    markdown = render_evidence_trace([review])
    assert review.agent_id == "industry"
    assert "미디어 분야 심사위원" in markdown


@pytest.mark.parametrize("agent_id, label", [
    ("argument", "원고 분석가"),
    ("novelty", "이론·신규성 심사위원"),
    ("methods", "방법론·통계 심사위원"),
    ("industry", "미디어 분야 심사위원"),
    ("editor", "편집 감수자"),
    ("adversarial_audit", "편집 감수자"),
    ("revision_suggestion", "편집 감수자"),
    ("revision_check", "편집 감수자"),
])
def test_approved_display_name_mapping(agent_id, label):
    from media_review.display_names import display_name

    assert display_name(agent_id) == label


def test_cli_backends_decode_stdout_as_utf8(monkeypatch):
    # Windows defaults text=True to cp949, which breaks on UTF-8 CLI output.
    calls = []

    def fake_run(command, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(returncode=0, stdout='{"result":"ok"}')

    monkeypatch.setattr(subprocess, "run", fake_run)
    create_backend(ReviewConfig(backend="claude", allow_external=True)).chat("s", "u")
    create_backend(ReviewConfig(backend="codex", allow_external=True)).chat("s", "u")
    assert len(calls) == 2
    assert all(k["encoding"] == "utf-8" and k["errors"] == "replace" for k in calls)
