import json
import logging
import os
import shutil
import socket
import subprocess
import tempfile
import time
import contextvars
from typing import Protocol
from urllib.error import URLError
from urllib.request import Request, urlopen

from .config import ReviewConfig
from .security import validate_local_host, validate_model
from .security import SecurityError
from .budget import ModelCallFailed
from .cli_status import API_KEY_MESSAGE, KEY_ENV_VARS, cli_auth, find_cli, subscription_env
from .codex_isolation import isolation_args
from .model_tiers import claude_args, codex_args, current_stage, model_id

logger = logging.getLogger(__name__)
CLI_REQUEST_TIMEOUT_SECONDS = 420
current_cli_attempts = contextvars.ContextVar("current_cli_attempts", default=0)
current_response_metadata = contextvars.ContextVar("current_response_metadata", default=None)


class CliCallError(RuntimeError):
    def __init__(self, message, reason="cli_error", exit_code=None, stderr="",
                 attempts=1, stdout_summary=""):
        super().__init__(message)
        self.reason = reason
        self.exit_code = exit_code
        self.stderr = str(stderr or "")[-1600:]
        self.attempts = attempts
        self.stdout_summary = str(stdout_summary or "")[-1600:]


def _process_stderr(value):
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    return " ".join(str(value or "").split())[-1600:]


def _structured_cli_error(value):
    """Keep only explicit error fields from JSON output, never model prose."""
    if not value:
        return ""
    try:
        payload = json.loads(value)
    except (ValueError, TypeError):
        return ""
    if not isinstance(payload, dict) or not payload.get("is_error"):
        return ""
    parts = [payload.get(key) for key in ("subtype", "error", "result")]
    return _process_stderr(" ".join(str(part) for part in parts if part))


class ChatBackend(Protocol):
    def chat(self, system: str, user: str, max_tokens: int = None,
             json_mode: bool = False) -> str: ...


class OllamaBackend:
    def __init__(self, config: ReviewConfig):
        self.host = validate_local_host(config.ollama_host)
        self.model = validate_model(config.model)
        self.options = {
            "temperature": config.temperature,
            "num_predict": config.max_output_tokens,
            "num_ctx": config.context_tokens,
        }
        self.timeout = config.request_timeout
        self.retries = config.request_retries
        self.keep_alive = config.keep_alive

    def chat(
        self, system: str, user: str, max_tokens: int = None,
        json_mode: bool = False,
    ) -> str:
        options = dict(self.options)
        if max_tokens is not None:
            options["num_predict"] = max(1, min(max_tokens, self.options["num_predict"]))
        request_body = {
            "model": self.model,
            "stream": False,
            "keep_alive": self.keep_alive,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "options": options,
        }
        if json_mode:
            # Ollama enforces syntactically valid JSON output, which removes
            # the most common cause of the validate-then-repair round trip
            # in SpecialistAgent (stray prose/markdown around the object).
            request_body["format"] = "json"
        payload = json.dumps(request_body, ensure_ascii=False).encode("utf-8")
        request = Request(
            self.host + "/api/chat",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        started = time.monotonic()
        result = None
        for attempt in range(self.retries + 1):
            try:
                with urlopen(request, timeout=self.timeout) as response:
                    result = json.loads(response.read().decode("utf-8"))
                break
            except (URLError, TimeoutError, socket.timeout) as exc:
                # On Python <3.10, socket.timeout is not a TimeoutError
                # subclass, and a timeout that happens mid-read (after the
                # connection is already open) reaches here as a bare
                # socket.timeout instead of URLError - without this it skips
                # the retry below entirely and crashes the whole run.
                if attempt >= self.retries:
                    raise RuntimeError(
                        "Local Ollama request failed after %d attempt(s): %s"
                        % (attempt + 1, exc)
                    ) from exc
                logger.warning(
                    "Ollama call failed; retrying (%d/%d): %s",
                    attempt + 1, self.retries, type(exc).__name__,
                )
                # Exponential backoff (1s, 2s, 4s, ... capped at 10s): a
                # fixed 1s delay hammers a server that's still loading the
                # model into memory, which is the most common cause of a
                # retried timeout on first use.
                time.sleep(min(2 ** attempt, 10))
        elapsed = time.monotonic() - started
        logger.info(
            "Ollama call completed in %.1fs (input_chars=%d, max_tokens=%d)",
            elapsed, len(system) + len(user), options["num_predict"],
        )
        if result is None:
            raise RuntimeError("Ollama returned no response.")
        message = result.get("message", {})
        if not isinstance(message, dict) or not message.get("content"):
            raise RuntimeError("Ollama returned an invalid response.")
        finish_reason = result.get("done_reason")
        current_response_metadata.set({
            "max_tokens_requested": max_tokens,
            "max_tokens_applied": max_tokens is not None,
            "finish_reason": finish_reason,
            "truncated": finish_reason in {"length", "max_tokens"} if finish_reason else None,
            "output_tokens": result.get("eval_count"),
        })
        return str(message["content"]).strip()


class CodexCliBackend:
    def __init__(self, config: ReviewConfig):
        if not config.allow_external:
            raise SecurityError("Codex requires explicit --allow-external consent: manuscript text is sent to OpenAI.")
        if any(name in os.environ for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "AZURE_OPENAI_API_KEY")):
            raise SecurityError("API key environment variables are forbidden for Codex; use subscription login.")
        self.timeout = min(config.request_timeout, CLI_REQUEST_TIMEOUT_SECONDS)
        self.retries = config.request_retries
        self.model_tier = config.model_tier
        self.executable = find_cli("codex")

    def model_id(self) -> str:
        return model_id("codex", self.model_tier, current_stage.get())

    def chat(self, system: str, user: str, max_tokens: int = None,
             json_mode: bool = False) -> str:
        if not self.executable:
            raise CliCallError("Codex CLI not found on PATH (including Windows .cmd executables).")
        if any(name in os.environ for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "AZURE_OPENAI_API_KEY")):
            raise SecurityError("API key environment variables are forbidden for Codex; use subscription login.")
        instruction = "Return only valid JSON.\n" if json_mode else ""
        prompt = instruction + "System instructions:\n" + system + "\n\nUser request:\n" + user
        # Use an empty working directory and read-only sandbox so repository
        # files cannot become context or be modified by model tool calls.
        with tempfile.TemporaryDirectory(prefix="media-review-codex-") as cwd:
            for attempt in range(self.retries + 1):
                current_cli_attempts.set(attempt + 1)
                try:
                    result = subprocess.run(
                        [self.executable, "exec", "--skip-git-repo-check", "--ephemeral",
                         "--ignore-user-config", "--sandbox", "read-only"]
                        # no shell/browser/web-search/plugin tools: see codex_isolation.py
                        + isolation_args(self.executable)
                        + codex_args(self.model_tier, current_stage.get())
                        + (["-c", "model_max_output_tokens=%d" % max(1, int(max_tokens))]
                           if max_tokens is not None else []) + ["-"],
                        input=prompt, text=True, encoding="utf-8", errors="replace",
                        capture_output=True,
                        timeout=self.timeout, cwd=cwd, check=False,
                        env=subscription_env(),
                    )
                except subprocess.TimeoutExpired as exc:
                    raise CliCallError(
                        "Codex CLI timed out after %d attempt(s)." % (attempt + 1),
                        reason="timeout", stderr=_process_stderr(exc.stderr),
                        attempts=attempt + 1,
                    ) from exc
                except OSError as exc:
                    if attempt >= self.retries:
                        raise CliCallError(
                            "Codex CLI could not start (%s)." % type(exc).__name__
                        ) from exc
                else:
                    if result.returncode == 0 and result.stdout.strip():
                        current_response_metadata.set({
                            "max_tokens_requested": max_tokens,
                            "max_tokens_applied": max_tokens is not None,
                            "finish_reason": None,
                            "truncated": None,
                            "output_tokens": None,
                        })
                        return result.stdout.strip()
                    if result.returncode != 0 or attempt >= self.retries:
                        raise CliCallError(
                            "Codex CLI failed after %d attempt(s) (exit %d)." %
                            (attempt + 1, result.returncode), exit_code=result.returncode,
                            stderr=_process_stderr(result.stderr),
                            stdout_summary=_structured_cli_error(result.stdout),
                        )
                time.sleep(min(2 ** attempt, 10))
        raise RuntimeError("Codex CLI returned no response.")


class ClaudeCliBackend:
    """Claude Code subscription backend with all file and command tools disabled."""

    def __init__(self, config: ReviewConfig):
        if not config.allow_external:
            raise SecurityError("Claude requires explicit external transmission consent.")
        self._reject_api_keys()
        self.timeout = min(config.request_timeout, CLI_REQUEST_TIMEOUT_SECONDS)
        self.retries = config.request_retries
        self.model_tier = config.model_tier
        self.executable = find_cli("claude")

    def model_id(self) -> str:
        return model_id("claude", self.model_tier, current_stage.get())

    @staticmethod
    def _reject_api_keys():
        if any(name in os.environ for name in KEY_ENV_VARS):
            raise SecurityError("Anthropic API key environment variables are forbidden; use Claude subscription login.")

    def chat(self, system: str, user: str, max_tokens: int = None,
             json_mode: bool = False) -> str:
        self._reject_api_keys()
        if not self.executable:
            raise CliCallError("Claude CLI not found on PATH (including Windows .cmd executables).")
        prompt = "System instructions:\n" + system + "\n\nUser request:\n" + user
        if json_mode:
            prompt += "\n\nReturn only valid JSON."
        with tempfile.TemporaryDirectory(prefix="media-review-claude-") as cwd:
            for attempt in range(self.retries + 1):
                current_cli_attempts.set(attempt + 1)
                try:
                    env = subscription_env()
                    if max_tokens is not None:
                        # Claude Code counts thinking tokens against this CLI-wide
                        # limit, so a reviewer JSON budget (often 2,000) can make
                        # the CLI exit 1 before it emits a complete result.
                        env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(max(32_000, int(max_tokens)))
                    command = [self.executable, "-p", "--output-format", "json",
                               "--tools", "", "--setting-sources", "",
                               "--strict-mcp-config", "--no-session-persistence"]
                    result = subprocess.run(
                        command + claude_args(self.model_tier, current_stage.get()),
                        input=prompt, text=True, encoding="utf-8", errors="replace",
                        capture_output=True,
                        timeout=self.timeout, cwd=cwd, check=False,
                        env=env,
                    )
                except subprocess.TimeoutExpired as exc:
                    if attempt < self.retries:
                        logger.warning(
                            "Claude CLI timed out; retrying (%d/%d)",
                            attempt + 1, self.retries,
                        )
                        time.sleep(min(2 ** attempt, 10))
                        continue
                    raise CliCallError(
                        "Claude CLI timed out after %d attempt(s)." % (attempt + 1),
                        reason="timeout", stderr=_process_stderr(exc.stderr),
                        attempts=attempt + 1,
                    ) from exc
                except OSError as exc:
                    if attempt >= self.retries:
                        raise CliCallError(
                            "Claude CLI could not start (%s)." % type(exc).__name__,
                            attempts=attempt + 1,
                        ) from exc
                else:
                    if result.returncode == 0:
                        try:
                            payload = json.loads(result.stdout)
                        except (ValueError, TypeError):
                            payload = None
                        if isinstance(payload, dict) and isinstance(payload.get("result"), str):
                            finish_reason = payload.get("stop_reason") or payload.get("finish_reason")
                            current_response_metadata.set({
                                "max_tokens_requested": max_tokens,
                                "max_tokens_applied": max_tokens is not None,
                                "finish_reason": finish_reason,
                                "truncated": finish_reason in {"length", "max_tokens"}
                                if finish_reason else None,
                                "output_tokens": (payload.get("usage") or {}).get("output_tokens")
                                if isinstance(payload.get("usage"), dict) else None,
                            })
                            return payload["result"].strip()
                    if result.returncode != 0 and attempt < self.retries:
                        logger.warning(
                            "Claude CLI exited %d; retrying (%d/%d): %s",
                            result.returncode, attempt + 1, self.retries,
                            _process_stderr(result.stderr),
                        )
                        time.sleep(min(2 ** attempt, 10))
                        continue
                    if result.returncode != 0 or attempt >= self.retries:
                        raise CliCallError(
                            "Claude CLI failed after %d attempt(s) (exit %d)." %
                            (attempt + 1, result.returncode), exit_code=result.returncode,
                            stderr=_process_stderr(result.stderr),
                            stdout_summary=_structured_cli_error(result.stdout),
                            attempts=attempt + 1,
                        )
                time.sleep(min(2 ** attempt, 10))
        raise RuntimeError("Claude CLI returned no response.")


class CrossBackend:
    """Claude Code CLI + Codex CLI behind one object. Each call names its
    model (`chat_with`); there is deliberately no fallback to the other CLI
    when one fails, so a failed call stays a not-run stage inside the
    consent scope (both providers named) and the bias control is not
    silently undone."""

    models = ("claude", "codex")

    def __init__(self, config: ReviewConfig):
        if not config.allow_external:
            raise SecurityError(
                "Cross review requires explicit --allow-external consent: manuscript text "
                "is sent to both Anthropic and OpenAI servers.")
        # Each sub-backend also rejects its provider's API-key variables.
        self.backends = {"claude": ClaudeCliBackend(config), "codex": CodexCliBackend(config)}

    def chat_with(self, model: str, system: str, user: str, max_tokens: int = None,
                  json_mode: bool = False) -> str:
        if model not in self.backends:
            raise ValueError("cross model must be claude or codex")
        try:
            return self.backends[model].chat(system, user, max_tokens, json_mode)
        except SecurityError:
            raise
        except CliCallError as exc:
            raise ModelCallFailed(model, str(exc), exc.reason, exc.exit_code,
                                  exc.stderr, exc.attempts,
                                  exc.stdout_summary) from exc

    def chat(self, system: str, user: str, max_tokens: int = None,
             json_mode: bool = False) -> str:
        raise RuntimeError("cross backend needs a per-stage model; use chat_with")


LocalOllama = OllamaBackend  # compatibility with existing imports and tests


def _require_subscription(*names):
    """Refuse to start when a CLI is not a verified subscription login."""
    for name in names:
        ok, reason = cli_auth(name)
        if not ok:
            if reason in {"api_key_login", "unknown_auth"}:
                raise SecurityError("%s (%s: %s)" % (API_KEY_MESSAGE, name, reason))
            raise SecurityError("%s CLI subscription login is required." % name)


def create_backend(config: ReviewConfig) -> ChatBackend:
    if config.backend in {"codex", "claude"}:
        _require_subscription(config.backend)
    elif config.backend == "cross":
        _require_subscription("claude", "codex")
    if config.backend == "ollama":
        return OllamaBackend(config)
    if config.backend == "codex":
        return CodexCliBackend(config)
    if config.backend == "claude":
        return ClaudeCliBackend(config)
    if config.backend == "cross":
        return CrossBackend(config)
    raise ValueError("backend must be ollama, codex, claude or cross")
