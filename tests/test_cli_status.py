import subprocess
from types import SimpleNamespace

from media_review import cli_status

OK_CLAUDE = '{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"firstParty"}'
from media_review.cli_status import backend_status, cli_logged_in


def which(name):
    return "/bin/" + name


def test_timeout_is_15_seconds():
    seen = []

    def run(cmd, **kw):
        seen.append(kw["timeout"])
        assert all(key not in kw["env"] for key in cli_status.KEY_ENV_VARS)
        return SimpleNamespace(returncode=0, stdout=OK_CLAUDE, stderr="")

    assert cli_logged_in("claude", run=run, which=which) is True
    assert seen == [15]


def test_retries_once_after_timeout():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if len(calls) == 1:
            raise subprocess.TimeoutExpired(cmd, 15)
        return SimpleNamespace(returncode=0, stdout="Logged in using ChatGPT", stderr="")

    assert cli_logged_in("codex", run=run, which=which) is True
    assert len(calls) == 2


def test_fails_after_second_failure_and_not_a_third_time():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        raise subprocess.TimeoutExpired(cmd, 15)

    assert cli_logged_in("claude", run=run, which=which) is False
    assert len(calls) == 2


def test_nonzero_exit_is_not_retried():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=1)

    assert cli_logged_in("claude", run=run, which=which) is False
    assert len(calls) == 1


def test_backend_status_checks_both_in_parallel(monkeypatch):
    import threading
    barrier = threading.Barrier(2, timeout=5)

    def fake(backend, run=None, which=None):
        barrier.wait()  # only passes if both checks run at the same time
        return True, ""

    monkeypatch.setattr(cli_status, "cli_auth", fake)
    monkeypatch.setattr(cli_status, "find_cli", lambda name, which=None: "/bin/" + name)
    monkeypatch.setattr(cli_status, "ollama_available", lambda: True)
    status = backend_status()
    assert status["claude"] and status["codex"] and status["cross"]
    assert status["installed"] == {"claude": True, "codex": True}
    assert "python_usable" in status and "python_version" in status


def test_ollama_connection_status_uses_short_timeout():
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"models": []}'

    seen = []

    def open_url(url, timeout):
        seen.append((url, timeout))
        return Response()

    assert cli_status.ollama_available(open_url) is True
    assert seen == [(cli_status.OLLAMA_STATUS_URL, cli_status.OLLAMA_STATUS_TIMEOUT)]


def test_ollama_connection_status_is_false_on_unreachable_or_invalid_response():
    assert cli_status.ollama_available(lambda *_a, **_kw: (_ for _ in ()).throw(OSError())) is False

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"unexpected": true}'

    assert cli_status.ollama_available(lambda *_a, **_kw: Response()) is False


# -- subscription-only gate (fail-closed) -------------------------------------------
def _auth(backend, stdout, returncode=0, stderr=""):
    def run(cmd, **kw):
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)
    return cli_status.cli_auth(backend, run=run, which=which)


def test_claude_subscription_login_is_ok():
    assert _auth("claude", OK_CLAUDE) == (True, "")


def test_claude_console_or_api_login_is_refused():
    console = '{"loggedIn":true,"authMethod":"console","apiProvider":"firstParty"}'
    api_key = '{"loggedIn":true,"authMethod":"api_key","apiProvider":"firstParty"}'
    bedrock = '{"loggedIn":true,"authMethod":"claude.ai","apiProvider":"bedrock"}'
    for out in (console, api_key, bedrock):
        assert _auth("claude", out) == (False, "api_key_login")
    assert _auth("claude", '{"loggedIn":true}') == (False, "api_key_login")


def test_claude_unknown_output_is_refused():
    assert _auth("claude", "not json") == (False, "unknown_auth")
    assert _auth("claude", "") == (False, "unknown_auth")
    assert _auth("claude", '{"loggedIn":false}') == (False, "unknown_auth")
    assert _auth("claude", "[1]") == (False, "unknown_auth")


def test_codex_chatgpt_login_is_ok_on_stdout_or_stderr():
    assert _auth("codex", "Logged in using ChatGPT") == (True, "")
    assert _auth("codex", "", stderr="Logged in using ChatGPT") == (True, "")


def test_codex_api_key_login_is_refused():
    assert _auth("codex", "Logged in using an API key - sk-***abcd") == (False, "api_key_login")


def test_codex_unknown_output_is_refused():
    assert _auth("codex", "Logged in somehow") == (False, "unknown_auth")
    assert _auth("codex", "") == (False, "unknown_auth")


def test_nonzero_exit_is_not_logged_in():
    assert _auth("codex", "Logged in using ChatGPT", returncode=1) == (False, "not_logged_in")


def test_backend_status_reports_reasons_and_cross_message(monkeypatch):
    monkeypatch.setattr(cli_status, "find_cli", lambda name, which=None: "/bin/" + name)
    monkeypatch.setattr(cli_status, "cli_auth", lambda b, run=None, which=None:
                        (True, "") if b == "claude" else (False, "api_key_login"))
    monkeypatch.setattr(cli_status, "ollama_available", lambda: False)
    status = backend_status()
    assert status["ollama"] is False
    assert status["codex"] is False and status["cross"] is False
    assert status["reasons"]["codex"] == "api_key_login"
    assert cli_status.cross_unavailable_reason(status) == cli_status.API_KEY_MESSAGE


def test_create_backend_refuses_api_key_login(monkeypatch):
    import pytest
    from media_review import llm
    from media_review.config import ReviewConfig
    from media_review.security import SecurityError
    monkeypatch.setattr(llm, "cli_auth", lambda b: (False, "api_key_login"))
    for backend in ("claude", "codex", "cross"):
        with pytest.raises(SecurityError, match="API 키 로그인"):
            llm.create_backend(ReviewConfig(backend=backend, allow_external=True))


def test_cli_reports_review_in_progress_without_traceback(monkeypatch, capsys):
    import sys
    from media_review.pipeline import ReviewInProgressError
    from media_review import cli
    class BusyPipeline:
        def __init__(self, config):
            pass
        def run(self, _path):
            raise ReviewInProgressError("busy")
    monkeypatch.setattr(cli, "ReviewPipeline", BusyPipeline)
    monkeypatch.setattr(sys, "argv", ["media-review", "paper.pdf"])
    assert cli.main() == 2
    message = "".join(map(chr, [0xC774,0xBBF8,0x20,0xAC80,0xD1A0,0x20,0xC911,0xC778,0x20,0xC6D0,0xACE0,0xC785,0xB2C8,0xB2E4,0x2E]))
    assert capsys.readouterr().err.strip() == message
