"""CLI login detection using only the supported status command exit codes."""

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener


CHECK_TIMEOUT = 15  # seconds; 5 s failed under load and showed "unavailable"
CHECK_ATTEMPTS = 2  # one retry
OLLAMA_STATUS_URL = "http://127.0.0.1:11434/api/tags"
OLLAMA_STATUS_TIMEOUT = 0.75

KEY_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                "OPENAI_API_KEY", "CODEX_API_KEY", "AZURE_OPENAI_API_KEY")


def subscription_env():
    """Return a copy of the environment that cannot select a paid API key."""
    env = os.environ.copy()
    for name in KEY_ENV_VARS:
        env.pop(name, None)
    return env


def _fallback_dirs(name):
    """Where the official installers put the CLIs. A fresh install is not on
    this process's PATH yet (PATH is read once at start), so look here too."""
    home = Path.home()
    if name == "claude":
        return [home / ".local" / "bin"]
    # Codex install dir is documented; the exact exe path is not (assumption).
    local = os.environ.get("LOCALAPPDATA")
    return [Path(local) / "Programs" / "OpenAI" / "Codex" / "bin"] if local else []


def find_cli(name, which=None):
    """Executable path of an installed CLI, or None. With the default lookup
    also checks the installers' folders and puts a hit on this process's PATH
    so later subprocess/shutil.which calls find it."""
    if which is not None:
        return which(name)
    found = shutil.which(name)
    if found:
        return found
    suffixes = (".exe", ".cmd") if sys.platform == "win32" else ("",)
    for folder in _fallback_dirs(name):
        for suffix in suffixes:
            candidate = folder / (name + suffix)
            if candidate.is_file():
                os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "")
                return str(candidate)
    return None


API_KEY_MESSAGE = "API 키 로그인은 추가 과금 위험이 있어 사용할 수 없습니다. 구독 계정으로 다시 로그인하세요."


def _classify(backend, stdout):
    """(ok, reason) from a status command's output. Only a clear subscription
    login is ok; anything else is refused (fail-closed)."""
    text = (stdout or "").strip()
    if backend == "claude":
        try:
            data = json.loads(text)
        except ValueError:
            return False, "unknown_auth"
        if not isinstance(data, dict) or data.get("loggedIn") is not True:
            return False, "unknown_auth"
        if data.get("authMethod") == "claude.ai" and data.get("apiProvider") == "firstParty":
            return True, ""
        return False, "api_key_login"
    lowered = text.lower()
    if "api key" in lowered or "api-key" in lowered:
        return False, "api_key_login"
    if lowered.startswith("logged in using chatgpt"):
        return True, ""
    return False, "unknown_auth"


def cli_auth(backend: str, run=None, which=None):
    """(ok, reason): ok only for a subscription login. reason is '' when ok,
    'not_logged_in' when the CLI is absent/logged out/unreachable,
    'api_key_login' or 'unknown_auth' when the login is not a subscription."""
    commands = {
        "claude": ["claude", "auth", "status"],
        "codex": ["codex", "login", "status"],
    }
    if backend not in commands:
        return False, "not_logged_in"
    run = run or subprocess.run
    executable = find_cli(commands[backend][0], which)
    if not executable:
        return False, "not_logged_in"
    for _ in range(CHECK_ATTEMPTS):
        try:
            result = run([executable, *commands[backend][1:]], capture_output=True,
                         text=True, timeout=CHECK_TIMEOUT, check=False,
                         env=subscription_env())
        except (OSError, subprocess.SubprocessError):
            continue
        if result.returncode != 0:  # a clean non-zero exit is "not logged in"
            return False, "not_logged_in"
        # Codex prints its status to stdout or stderr depending on version.
        out = (result.stdout or "") if isinstance(getattr(result, "stdout", ""), str) else ""
        err = getattr(result, "stderr", "")
        if backend == "codex" and not out.strip() and isinstance(err, str):
            out = err
        return _classify(backend, out)
    return False, "not_logged_in"


def cli_logged_in(backend: str, run=None, which=None) -> bool:
    return cli_auth(backend, run, which)[0]


def ollama_available(open_url=None) -> bool:
    """Check the local Ollama tags endpoint with a short bounded timeout."""
    open_url = open_url or build_opener(ProxyHandler({})).open
    try:
        with open_url(OLLAMA_STATUS_URL, timeout=OLLAMA_STATUS_TIMEOUT) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return isinstance(payload, dict) and isinstance(payload.get("models"), list)
    except (OSError, TimeoutError, URLError, ValueError, AttributeError):
        return False


def odl_available():
    """The optional precise PDF reader needs both the package and a Java runtime."""
    import importlib.util
    return importlib.util.find_spec("opendataloader_pdf") is not None and shutil.which("java") is not None


def graph_available():
    """The optional multi-agent mode needs LangGraph; any import trouble means unavailable."""
    try:
        from media_review.graph.runtime import available
        return bool(available())
    except Exception:
        return False


def backend_status():
    installed = {name: find_cli(name) is not None for name in ("claude", "codex")}
    with ThreadPoolExecutor(max_workers=3) as pool:
        ollama_f = pool.submit(ollama_available)
        claude_f, codex_f = pool.submit(cli_auth, "claude"), pool.submit(cli_auth, "codex")
        (claude, claude_why), (codex, codex_why) = claude_f.result(), codex_f.result()
    # Cross needs both logins; one missing makes it unavailable.
    return {"ollama": ollama_f.result(), "claude": claude, "codex": codex,
            "cross": claude and codex,
            "reasons": {"claude": claude_why, "codex": codex_why}, "installed": installed,
            "odl": odl_available(),
            "graph": graph_available(),
            "python_usable": (3, 9) <= sys.version_info[:2] <= (3, 14),
            "python_version": ".".join(map(str, sys.version_info[:3]))}


def cross_unavailable_reason(status):
    """Korean reason a cross run cannot start, or '' when both CLIs are
    logged in."""
    missing = [label for name, label in (("claude", "Claude Code"), ("codex", "Codex"))
               if not status.get(name)]
    if not missing:
        return ""
    if any(r in {"api_key_login", "unknown_auth"} for r in (status.get("reasons") or {}).values()):
        return API_KEY_MESSAGE
    return "교차 실행에는 Claude Code와 Codex CLI 로그인이 모두 필요합니다. 로그인 확인 안 됨: %s" % ", ".join(missing)


def preferred_backend(status):
    if status.get("claude") and status.get("codex"):
        return "cross"
    for backend in ("claude", "codex"):
        if status.get(backend):
            return backend
    return "ollama"
