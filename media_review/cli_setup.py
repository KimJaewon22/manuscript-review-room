"""Start a user-confirmed subscription CLI install/login in a visible console.

This module never reads CLI credential files. Availability continues to be
determined only by the vendor CLI status command's exit code.
"""

import os
import subprocess
import sys

from .cli_status import cli_logged_in, subscription_env


def _command_script(backend):
    if backend == "claude":
        return r"""
$ErrorActionPreference = 'Stop'
$exe = (Get-Command claude -ErrorAction SilentlyContinue).Source
if (-not $exe) {
  irm https://claude.ai/install.ps1 | iex
  $exe = Join-Path $HOME '.local\bin\claude.exe'
}
if (-not (Test-Path $exe)) { throw 'Claude Code CLI was not found after installation.' }
& $exe auth status
if ($LASTEXITCODE -ne 0) { & $exe auth login }
""".strip()
    if backend == "codex":
        return r"""
$ErrorActionPreference = 'Stop'
$exe = (Get-Command codex -ErrorAction SilentlyContinue).Source
if (-not $exe) {
  irm https://chatgpt.com/codex/install.ps1 | iex
  $exe = Join-Path $env:LOCALAPPDATA 'Programs\OpenAI\Codex\bin\codex.exe'
}
if (-not (Test-Path $exe)) { throw 'Codex CLI was not found after installation.' }
& $exe login status
if ($LASTEXITCODE -ne 0) { & $exe login }
""".strip()
    raise ValueError("Unknown subscription CLI")


def start_setup(backend, popen=None, logged_in=None, env=None,
                platform=None):
    """Open PowerShell to install only when absent, then start browser login.

    `popen`, `which`, `logged_in`, and `platform` are injectable for offline
    tests. Real setup is Windows-only and is invoked only after UI confirmation.
    """
    if backend not in {"claude", "codex"}:
        raise ValueError("Unknown subscription CLI")
    logged_in = logged_in or cli_logged_in
    if logged_in(backend):
        return {"state": "available", "backend": backend}
    if platform is None:
        platform = sys.platform
    if platform != "win32":
        raise OSError("Automatic CLI setup is supported on Windows only")
    popen = popen or subprocess.Popen
    command = ["powershell.exe", "-NoLogo", "-NoExit", "-ExecutionPolicy", "Bypass",
               "-Command", _command_script(backend)]
    popen(command, cwd=os.getcwd(), env=subscription_env() if env is None else _without_keys(env),
          creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10),
          close_fds=True)
    return {"state": "started", "backend": backend}


def _without_keys(env):
    clean = dict(env)
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                "OPENAI_API_KEY", "CODEX_API_KEY", "AZURE_OPENAI_API_KEY"):
        clean.pop(key, None)
    return clean
