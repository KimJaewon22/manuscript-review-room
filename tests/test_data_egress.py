"""A manuscript must never leave this computer except for Anthropic or OpenAI
(and only when the user chose Claude/ChatGPT and consented). These tests pin
every control that guarantees it, so a later change cannot quietly open a path.
"""
import ast
import importlib.util
import ipaddress
import re
import socket
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import v2_stub
from media_review import codex_isolation
from media_review.config import ReviewConfig
from media_review.llm import create_backend

PKG = Path(__file__).resolve().parents[1] / "media_review"

# Real `codex features list` shape (codex-cli 0.172): name, stage (may contain a
# space), enabled flag.
LISTING = """\
agent_message_board                      under development  false
apps                                     stable             true
browser_use                              stable             true
browser_use_external                     stable             true
browser_use_full_cdp_access              stable             true
computer_use                             stable             true
hooks                                    stable             true
image_generation                         stable             true
multi_agent                              deprecated         true
plugins                                  stable             true
remote_plugin                            stable             true
shell_tool                               stable             true
skill_search                             stable             true
browser_annotation_api                   stable             true
web_search_experiment                    experimental       false
fast_mode                                stable             true
enable_request_compression               stable             true
reasoning_effort_override                stable             true
shell_snapshot                           stable             true
sqlite                                   removed            true
"""


# ---------- Codex: tools are removed, not just sandboxed ----------

def test_tool_features_that_are_enabled_get_disabled_and_core_ones_stay():
    off = codex_isolation.features_to_disable(LISTING)
    for name in ("apps", "browser_use", "browser_use_external", "browser_use_full_cdp_access",
                 "computer_use", "hooks", "image_generation", "multi_agent", "plugins",
                 "remote_plugin", "shell_tool", "skill_search", "browser_annotation_api"):
        assert name in off, name
    for name in ("fast_mode", "enable_request_compression", "reasoning_effort_override",
                 "shell_snapshot", "sqlite"):
        assert name not in off, name                  # not tools: leave the CLI working
    assert "agent_message_board" not in off            # already off
    assert "web_search_experiment" not in off          # already off: an unknown flag would error


def test_unlisted_or_unreadable_features_are_never_passed_to_codex():
    # An unknown name makes `codex exec` exit with "Unknown feature flag".
    assert codex_isolation.features_to_disable("") == []
    assert codex_isolation.features_to_disable("garbage line") == []
    codex_isolation.reset_cache()
    args = codex_isolation.isolation_args("codex", lister=lambda exe: "")
    assert args == codex_isolation.BASE_ARGS and "--disable" not in args


def test_web_search_is_always_disabled():
    codex_isolation.reset_cache()
    assert '-c' in codex_isolation.BASE_ARGS and 'web_search="disabled"' in codex_isolation.BASE_ARGS


def test_codex_command_carries_every_isolation_flag(monkeypatch):
    calls = []
    monkeypatch.setattr("media_review.llm.shutil.which", lambda name: r"C:\npm\codex.cmd")
    monkeypatch.setattr(codex_isolation, "features_list", lambda executable, run=None: LISTING)
    codex_isolation.reset_cache()

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    create_backend(ReviewConfig(backend="codex", allow_external=True)).chat("s", "manuscript text")
    command, kwargs = calls[0]
    for flag in ("--ephemeral", "--ignore-user-config", "--skip-git-repo-check"):
        assert flag in command, flag
    assert command[command.index("--sandbox") + 1] == "read-only"
    assert 'web_search="disabled"' in command
    disabled = [command[i + 1] for i, part in enumerate(command) if part == "--disable"]
    assert {"shell_tool", "browser_use", "apps", "plugins", "computer_use"} <= set(disabled)
    assert command[-1] == "-" and "manuscript text" in kwargs["input"]   # prompt via stdin only
    assert "manuscript text" not in " ".join(command)                    # never on the command line
    assert kwargs["cwd"] and Path(kwargs["cwd"]).name.startswith("media-review-codex-")


def test_claude_command_loads_no_tools_mcp_settings_or_session(monkeypatch):
    calls = []
    monkeypatch.setattr("media_review.llm.shutil.which", lambda name: r"C:\bin\claude.cmd")

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout='{"result": "ok"}', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    create_backend(ReviewConfig(backend="claude", allow_external=True)).chat("s", "manuscript text")
    command, kwargs = calls[0]
    assert command[command.index("--tools") + 1] == ""                  # no built-in tools at all
    assert command[command.index("--setting-sources") + 1] == ""        # no user/project settings, hooks
    assert "--strict-mcp-config" in command and "--no-session-persistence" in command
    assert "manuscript text" in kwargs["input"] and "manuscript text" not in " ".join(command)
    assert Path(kwargs["cwd"]).name.startswith("media-review-claude-")  # empty temp folder


def test_external_backends_refuse_to_start_without_consent_or_with_api_keys(monkeypatch):
    for backend in ("codex", "claude"):
        with pytest.raises(Exception, match="allow-external|allow_external|consent|Consent"):
            create_backend(ReviewConfig(backend=backend))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    with pytest.raises(Exception, match="API key|subscription"):
        create_backend(ReviewConfig(backend="claude", allow_external=True)).chat("s", "u")


# ---------- local mode: prove no packet leaves the machine ----------

def _is_loopback(address):
    host = address[0] if isinstance(address, tuple) else address
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host in ("localhost",)


def test_local_review_never_connects_to_a_non_loopback_address(tmp_path, monkeypatch):
    attempts = []
    real_connect = socket.socket.connect

    def guarded_connect(self, address):
        attempts.append(address)
        if not _is_loopback(address):
            raise AssertionError("outbound connection attempted to %r" % (address,))
        return real_connect(self, address)

    def guarded_connect_ex(self, address):
        attempts.append(address)
        if not _is_loopback(address):
            raise AssertionError("outbound connection attempted to %r" % (address,))
        return 111  # refused: nothing listens locally

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    for mode in ("fast", "balanced", "precise"):
        workdir = tmp_path / mode
        workdir.mkdir()
        v2_stub.run(
            workdir, mode,
            lambda factory: monkeypatch.setattr("media_review.pipeline.create_backend", factory),
            lambda fake: monkeypatch.setattr(
                "media_review.literature.database.load_pdf", lambda *a, **k: fake))
    assert all(_is_loopback(a) for a in attempts), attempts


def test_the_socket_guard_really_catches_an_outbound_connection(monkeypatch):
    """Without this the test above could pass while watching nothing."""
    seen = []

    def guarded_connect(self, address):
        seen.append(address)
        if not _is_loopback(address):
            raise AssertionError("outbound connection attempted to %r" % (address,))

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    probe = socket.socket()
    try:
        with pytest.raises(AssertionError, match="outbound"):
            probe.connect(("8.8.8.8", 53))
        probe.connect(("127.0.0.1", 9))  # loopback is allowed through the guard
    finally:
        probe.close()
    assert seen == [("8.8.8.8", 53), ("127.0.0.1", 9)]


def test_graph_import_and_review_do_not_connect_outside_loopback(tmp_path):
    if sys.version_info < (3, 10) or importlib.util.find_spec("langgraph") is None:
        pytest.skip("LangGraph runtime unavailable")
    # Fresh interpreter so the guard covers the dependency's first import,
    # regardless of which optional graph tests pytest collected first.
    program = r"""
import builtins
import os
import socket
import sys
from pathlib import Path
from unittest.mock import patch

root = Path(sys.argv[1])
sys.path.insert(0, str(Path.cwd() / "tests"))
from test_data_egress import _is_loopback
from test_graph_pipeline import PipelineStub
import v2_stub
from media_review.graph.runtime import TRACING_VARS

assert "langgraph.graph" not in sys.modules
for var in TRACING_VARS:
    os.environ[var] = "true"
os.environ["LANGSMITH_ENDPOINT"] = "https://192.0.2.1"
os.environ["LANGSMITH_API_KEY"] = "test-key"

real_import = builtins.__import__
imports = []
outbound = []

def guarded_import(name, *args, **kwargs):
    if name == "langgraph.graph":
        assert all(os.environ[var] == "false" for var in TRACING_VARS)
        imports.append(name)
    return real_import(name, *args, **kwargs)

def guard(self, address):
    if not _is_loopback(address):
        outbound.append(address)
        raise AssertionError("outbound connection: %r" % (address,))
    return 111

with patch("builtins.__import__", guarded_import), \
     patch.object(socket.socket, "connect", guard), \
     patch.object(socket.socket, "connect_ex", guard):
    with socket.socket() as probe:
        for connect in (probe.connect, probe.connect_ex):
            try:
                connect(("192.0.2.1", 443))
            except AssertionError:
                pass
            else:
                raise AssertionError("network guard did not reject the probe")
            assert connect(("127.0.0.1", 9)) == 111
    assert len(outbound) == 2
    outbound.clear()
    patches = []
    def replace(path, value):
        handle = patch(path, value)
        handle.start()
        patches.append(handle)

    try:
        _, directory, _ = v2_stub.run(
            root, "fast",
            lambda factory: replace("media_review.pipeline.create_backend", factory),
            lambda paper: replace("media_review.literature.database.load_pdf", lambda *a, **k: paper),
            orchestrator="graph", llm=PipelineStub())
        import json
        trace = json.loads((directory / "graph_trace.json").read_text(encoding="utf-8"))
        assert trace["calls_used"] > 0
        assert {entry["node"] for entry in trace["nodes"]} == {
            "cross_exam", "chief_gate", "followup", "finish"}
    finally:
        for handle in reversed(patches):
            handle.stop()
assert imports
assert not outbound, outbound
"""
    result = subprocess.run([sys.executable, "-c", program, str(tmp_path)],
                            cwd=PKG.parent, capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")


def test_no_direct_network_or_model_wrapper_imports():
    blocked = {"httpx", "requests", "langsmith", "websockets", "urllib3", "langchain"}
    for path in PKG.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module]
            else:
                continue
            for name in names:
                root = name.split(".")[0]
                assert root not in blocked and not root.startswith("langchain_"), (path, name)


# ---------- inventory: any new code that can reach the network must be reviewed ----------

NETWORK_PATTERN = re.compile(
    r"\b(urlopen|urlretrieve|HTTPConnection|HTTPSConnection|create_connection|socket\.socket|"
    r"import requests|import httpx|import aiohttp|smtplib|ftplib|webbrowser|subprocess\.(run|Popen|call)|"
    r"os\.system|os\.popen)\b")

# file -> why it is allowed to touch the network or start a program
ALLOWED_NETWORK_FILES = {
    "api_client.py": "talks to this app's own 127.0.0.1 API",
    "api_server.py": "binds 127.0.0.1 only; Host + token checked",
    "app.py": "opens the local page in the browser; probes 127.0.0.1 Ollama",
    "cli_setup.py": "user-confirmed install/login of the Claude/Codex CLIs",
    "cli_status.py": "asks the CLIs whether they are logged in; probes 127.0.0.1 Ollama",
    "codex_isolation.py": "reads the installed Codex's feature list",
    "embeddings.py": "Ollama on loopback (host validated)",
    "llm.py": "Ollama on loopback; Claude/Codex CLIs with tools disabled",
    "research_search.py": "opt-in literature search: only user-confirmed query, allowlisted hosts, external-backend mode only",
    "security.py": "resolves the Ollama host to check it is loopback",
}


def test_only_reviewed_files_can_reach_the_network_or_start_programs():
    found = {}
    for path in PKG.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if NETWORK_PATTERN.search(text):
            found[path.relative_to(PKG).as_posix()] = True
    unexpected = sorted(set(found) - set(ALLOWED_NETWORK_FILES))
    assert not unexpected, (
        "New code can reach the network or run programs: %s. Review it against the rule "
        "'a manuscript never leaves this computer except to Anthropic/OpenAI', then add it "
        "to ALLOWED_NETWORK_FILES with the reason." % unexpected)


def test_local_model_host_must_be_loopback():
    from media_review.security import SecurityError, validate_local_host
    for bad in ("https://api.openai.com", "http://example.com:11434", "http://10.0.0.5:11434",
                "http://192.168.1.2:11434", "ftp://127.0.0.1"):
        with pytest.raises(SecurityError):
            validate_local_host(bad)
    assert validate_local_host("http://127.0.0.1:11434") == "http://127.0.0.1:11434"


def test_cli_install_scripts_only_fetch_from_the_two_vendor_domains():
    from media_review.cli_setup import _command_script
    urls = set()
    for backend in ("claude", "codex"):
        urls |= set(re.findall(r"https?://[^\s'\"|)]+", _command_script(backend)))
    assert urls == {"https://claude.ai/install.ps1", "https://chatgpt.com/codex/install.ps1"}


# ---------- the web page cannot be used to carry text out ----------

def test_web_assets_reference_nothing_outside_this_server():
    web = PKG / "web"
    for name in ("index.html", "app.css", "app.js", "history.js"):
        text = (web / name).read_text(encoding="utf-8")
        for url in re.findall(r"https?://[^\s\"'<>)]+", text):
            assert url.startswith(("http://127.0.0.1", "http://www.w3.org/2000/svg")), (name, url)
        assert not re.search(r"@import|sendBeacon|WebSocket\(|EventSource\(|window\.open\(", text), name
    assert "createElement(\"img\")" not in (web / "app.js").read_text(encoding="utf-8")


def test_server_policy_blocks_external_requests_and_dns_rebinding():
    source = (PKG / "api_server.py").read_text(encoding="utf-8")
    assert '("127.0.0.1", port)' in source                       # loopback bind only
    assert 'self.headers.get("Host") != expected_host' in source  # DNS rebinding
    for directive in ("default-src 'self'", "script-src 'self'", "img-src 'self' data:",
                      "form-action 'none'", "frame-ancestors 'none'", "base-uri 'none'"):
        assert directive in source, directive
    assert "Access-Control-Allow-Origin" not in source           # no cross-origin reads
