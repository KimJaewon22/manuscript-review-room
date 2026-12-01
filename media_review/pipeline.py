import hashlib
import json
import logging
import os
import shutil
import time
import threading
import contextvars
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .audit import AuditLog
from .budget import SKIPPED, CallBudgetExceeded, ModelCallFailed, call_limit, skipped_stage
from .agents import (
    EditorAgent, JournalRecommendationAgent, LiteratureSearchAgent, RevisionAgent,
)
from .agents.minor_agent import MinorAgent
from .agents.editorial_agent import EditorialAgent, resolution_content
from .agents import chief_agent
from .agents.chief_agent import ChiefOrchestrator
from .agents.reader_agent import (FULL_READER_CACHE_NAME, MAP_KEYS, ReaderAgent,
                                  render_dossier)
from .agents.reviewer_agents import (
    ReviewerAgent, input_coverage, literature_artifact, novelty_artifact, reviewer_keys,
)
from .agents.reader_agent import evidence_cards as reader_evidence_cards
from .claims import evidence_card_digest
from .config import ReviewConfig
from .user_messages import GRAPH_UNAVAILABLE, INVALID_ORCHESTRATOR
from .dedup import similar
from .documents import load_pdf, load_pdf_bytes
from .display_names import display_name
from .embeddings import LocalEmbedder
from .evaluation import (
    evaluate_review, quality_flags, render_quality_section,
)
from .feedback import (
    dismissed_ids, feedback_digest, load_feedback, render_feedback_section,
)
from .fields import FIELDS, classify_fields, normalize_fields
from .journals import JournalCatalog
from .literature import LiteratureStore
from .llm import (CliCallError, ClaudeCliBackend, CodexCliBackend, CrossBackend,
                  create_backend, current_cli_attempts, current_response_metadata)
from .model_tiers import (TIER_MODES, current_stage, current_reasoning_effort,
                          model_id as model_id_for)
from . import cross, rebuttal
from .models import Observation, Paper, ReviewArtifact
from .limitations import extract_limitations, render_limitations
from .element_checks import check_elements
from .observations import render_evidence_trace, render_revisions
from .preprocess import PRE_VERSION, build_pre, hits_as_rows
from .concern_checklist import detect_designs, select_concerns
from .prompts import BASE_SYSTEM, PROMPT_VERSION, SOURCE_RECHECK_PROMPT
from .trace import build_trace
from .knowledge.prompt_context import injected_snapshot, reset_injected
from .result import effective_model, write_result
from .rerevision import (
    load_original_issues, render_traceability_matrix, rerevision_summary,
)
from .rules import (
    collect_verification_targets, deterministic_decision, detect_disagreements,
    unresolved_disagreement_count,
)
from .sections import annotate_paper
from .security import safe_run_dir, validate_input, validate_pdf_bytes


def _write(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")


def _artifact_content(value, stage: str) -> str:
    """Accept current ReviewArtifact and legacy plain-string agent outputs."""
    content = value.content if isinstance(value, ReviewArtifact) else value
    if not isinstance(content, str) or not content.strip():
        raise ValueError("%s returned an empty or non-text output" % stage)
    return content


def _effective_prompt_version(config: ReviewConfig) -> str:
    # Limitation checks and dedup changes invalidate completed reports as well as reviewer payloads.
    version = PROMPT_VERSION + "-limitations-v1-dedup2-article-type-v2-minor-v2-journal-fit-v1"
    version += "-local-revisions-v1" if config.backend == "ollama" else ""
    version += "-align-v1" if config.align_check else ""
    version += "-scope-v1" if config.scope_guard else ""
    version += "-elem-v1" if config.element_checks else ""
    if config.orchestrator == "graph":
        version += "-graph-arbiter-v1" if config.arbiter else "-graph-arbiter-off"
    return (version + ("-splita-v1" if config.split_a else "")
            + ("-p3" if config.prompt_v3 else "")
            + ("-ccl-v1" if config.concern_checklist else "")
            + (("-full-v1" + ("-lens" if config.full_input_lens_split else ""))
               if config.full_input else "")
            + ("-ref-v1" if config.referee_mode else "")
            + ("-edd-v1" if config.editorial_dedup else ""))


def _cache_key(config: ReviewConfig, prompt_version: str = PROMPT_VERSION) -> str:
    raw = "%s|%s|%s|%s" % (prompt_version, config.backend, config.model,
                           ",".join(normalize_fields(config.media_fields)))
    raw += "|speed:%d:%s:%s" % (
        config.reviewer_b_max_chars, int(config.compact_editorial_prompt),
        config.editorial_reasoning_effort or "default")
    if config.cross_full:
        raw += "|cross-full"  # different reviewer set, so a different cache
    if config.stability_pass:
        raw += "|stability-pass-v1"
    if config.target_journal:
        raw += "|target-journal=" + config.target_journal
    if config.knowledge_v2:
        raw += "|knowledge-v2-1"
    if config.align_check:
        raw += "|align-check-v1"
    if config.scope_guard:
        raw += "|scope-guard-v1"
    if config.element_checks:
        raw += "|element-checks-v1"
    raw += "|reviewer-max-tokens:%d" % config.reviewer_max_tokens
    if config.split_a:
        raw += "|split-a-v1"
    if config.prompt_v3:
        raw += "|prompt-v3"
    if config.editorial_dedup:
        raw += "|editorial-dedup-v1"
    if config.concern_checklist:
        raw += "|concern-checklist-v1:%d" % config.concern_checklist_max
    if config.full_input:
        raw += "|full-input-v1:%d:%d:%d" % (
            config.full_input_b_max_chunks, config.full_input_editorial_chars,
            int(config.full_input_lens_split))
    if config.referee_mode:
        raw += "|referee-mode-v1"
    if config.minor_pass:
        raw += "|minor-pass-2"
    if config.minor_pass_llm:
        raw += "|minor-pass-llm-1"
    if config.orchestrator == "graph":
        # Keep the upstream cache shared across arbiter settings and compatible with existing runs.
        raw += "|orchestrator:graph:%d:%d:arbiter-1" % (config.graph_rounds, config.graph_max_loops)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


# Concurrent subscription-CLI calls; capped to stay inside plan rate limits.
MAX_CLI_REVIEWER_WORKERS = 4


def _reviewer_worker_count(config: ReviewConfig, reviewers) -> int:
    """Pool size for reviewer calls; split A runs every A lens at once."""
    workers = config.specialist_workers
    if workers <= 0:  # auto
        workers = 2 if config.backend == "ollama" else min(len(reviewers), MAX_CLI_REVIEWER_WORKERS)
    if config.split_a:
        workers = max(workers, sum(1 for agent in reviewers if agent.key == "A"))
    return max(1, min(workers, len(reviewers)))


def _split_a_extra_calls(reviewers) -> int:
    """Additional nominal calls required when reviewer A is lens-split."""
    groups = {}
    for agent in reviewers:
        if agent.key != "A":
            continue
        group = (agent.model, agent.secondary)
        groups[group] = groups.get(group, 0) + 1
    return sum(max(0, count - 1) for count in groups.values())


class ReviewInProgressError(RuntimeError):
    pass


def _process_started_at(pid: int):
    """Return a stable OS process creation timestamp when available."""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, ctypes.POINTER(FILETIME),
                ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME)]
            kernel32.GetProcessTimes.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
            if not handle:
                return None
            try:
                created, exited, kernel, user = FILETIME(), FILETIME(), FILETIME(), FILETIME()
                if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                                ctypes.byref(kernel), ctypes.byref(user)):
                    return None
                ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
                return ticks / 10_000_000 - 11_644_473_600
            finally:
                kernel32.CloseHandle(handle)
        except (AttributeError, OSError, ValueError):
            return None
    try:
        with open("/proc/%d/stat" % int(pid), encoding="ascii") as stream:
            fields = stream.read().rsplit(")", 1)[1].split()
        start_ticks = int(fields[19])
        boot_time = next(float(line.split()[1]) for line in open("/proc/stat", encoding="ascii")
                         if line.startswith("btime "))
        return boot_time + start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, StopIteration, IndexError):
        return None


def lock_is_live(path: Path, stale_after: float = 300.0) -> bool:
    """Check lock heartbeat, PID existence, and PID identity; stale locks are dead."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pid = int(data.get("pid", 0))
        heartbeat = float(data.get("heartbeat_at", data.get("started_at", 0)))
        if pid <= 0 or time.time() - heartbeat > stale_after:
            return False
        recorded_start = data.get("process_started_at")
        actual_start = _process_started_at(pid)
        if os.name == "nt":
            # Windows os.kill(pid, 0) is not a harmless POSIX liveness probe.
            if actual_start is None:
                return False
        else:
            os.kill(pid, 0)
        if recorded_start is not None and actual_start is not None:
            if abs(float(recorded_start) - actual_start) > 1.0:
                return False
        return True
    except (OSError, ValueError, TypeError, OverflowError, json.JSONDecodeError):
        return False


def recover_interrupted_state(state_path: Path, lock_path: Path) -> dict:
    """Mark abandoned nonterminal state once its document lock is no longer live."""
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}
    if state.get("status") not in {"completed", "failed", "interrupted"} and not lock_is_live(lock_path):
        state["status"] = "interrupted"
        state["error"] = "Run ended before completion; lock owner is no longer active."
        state["updated_at"] = time.time()
        _write(state_path, json.dumps(state, ensure_ascii=False, indent=2))
    return state


class _RunLock:
    HEARTBEAT_SECONDS = 20.0
    STALE_AFTER_SECONDS = 300.0

    def __init__(self, path: Path):
        self.path = path
        self.token = uuid.uuid4().hex
        self._stop = threading.Event()
        self._thread = None

    def _payload(self):
        now = time.time()
        return {"pid": os.getpid(), "token": self.token,
                "process_started_at": _process_started_at(os.getpid()),
                "started_at": getattr(self, "started_at", now), "heartbeat_at": now}

    def _write_heartbeat(self):
        try:
            current = json.loads(self.path.read_text(encoding="utf-8"))
            if current.get("token") != self.token:
                return
            temp = self.path.with_name(self.path.name + "." + self.token + ".tmp")
            temp.write_text(json.dumps(self._payload()), encoding="utf-8")
            os.replace(str(temp), str(self.path))
        except (OSError, ValueError, json.JSONDecodeError):
            return

    def _heartbeat(self):
        while not self._stop.wait(self.HEARTBEAT_SECONDS):
            self._write_heartbeat()

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.started_at = time.time()
        if self.path.exists():
            if lock_is_live(self.path, self.STALE_AFTER_SECONDS):
                raise ReviewInProgressError("This document is already being reviewed.")
            try:
                self.path.unlink()
            except FileNotFoundError:
                pass
        try:
            descriptor = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            # Another process may have acquired the lock after our stale-lock
            # check. Keep this race on the same handled error path as a live lock.
            raise ReviewInProgressError("This document is already being reviewed.") from exc
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(self._payload(), stream)
        self._thread = threading.Thread(target=self._heartbeat, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1)
        try:
            current = json.loads(self.path.read_text(encoding="utf-8"))
            if current.get("token") == self.token:
                self.path.unlink(missing_ok=True)
        except (OSError, ValueError, json.JSONDecodeError):
            pass


class ReviewPipeline:
    def __init__(self, config: ReviewConfig):
        normalize_fields(config.media_fields)
        if config.pdf_parser not in {"pypdf", "odl"}:
            raise ValueError("pdf_parser must be pypdf or odl")
        if config.backend not in {"ollama", "codex", "claude", "cross"}:
            raise ValueError("backend must be ollama, codex, claude or cross")
        if config.model_tier not in TIER_MODES:
            raise ValueError("model_tier must be tiered or uniform")
        if config.reviewer_b_max_chars < 1000:
            raise ValueError("reviewer_b_max_chars must be at least 1000")
        if config.editorial_reasoning_effort not in {None, "low", "medium", "high"}:
            raise ValueError("editorial_reasoning_effort must be low, medium, high or None")
        if config.cross_full and (config.backend != "cross" or config.review_mode != "precise"):
            raise ValueError("cross_full requires backend cross in precise mode")
        if config.orchestrator not in {"pipeline", "graph"}:
            raise ValueError(INVALID_ORCHESTRATOR)
        if config.orchestrator == "graph":
            from .graph.runtime import available
            if not available():
                raise ValueError(GRAPH_UNAVAILABLE)
            if type(config.graph_rounds) is not int or config.graph_rounds not in (1, 2):
                raise ValueError("그래프 교차 심사 라운드는 1 또는 2여야 합니다.")
            if type(config.graph_max_loops) is not int or config.graph_max_loops < 0:
                raise ValueError("그래프 추가 검토 횟수는 0 이상의 정수여야 합니다.")
        if config.backend in {"codex", "cross"}:
            create_backend(config)  # reject absent consent or API-key auth before extraction
        self.config = config
        self.cross_stage_models = {}
        self.cross_failures = {}
        self.audit = AuditLog(config.output_root / "audit.jsonl")
        self.llm_calls = 0
        self._call_lock = threading.RLock()
        self.call_log = []
        self._concern_count = 0
        self._call_log_path = None
        self._active_call = None
        self._call_stage = contextvars.ContextVar("call_stage", default="unassigned")

    def _counted_backend(self, backend, limit: int = 0, model_tier=None):
        """Count calls and enforce the cap: a call past `limit` (0 = no cap)
        raises CallBudgetExceeded before reaching the backend, and the
        calling stage records itself as '미수행'. The cap can be raised
        later through `self._call_cap` (the chief's plan may add the
        rebuttal calls)."""
        pipeline = self
        pipeline._call_cap = limit
        tier_mode = model_tier or pipeline.config.model_tier
        class CountedBackend:
            @contextmanager
            def stage(self, name, tier_stage=None):
                token = pipeline._call_stage.set(name)
                tier_token = current_stage.set(tier_stage or name)
                effort_token = current_reasoning_effort.set(
                    pipeline.config.editorial_reasoning_effort if name == "editorial" else None)
                try:
                    yield
                finally:
                    current_reasoning_effort.reset(effort_token)
                    current_stage.reset(tier_token)
                    pipeline._call_stage.reset(token)

            def chat(self, *args, **kwargs):
                with pipeline._call_lock:
                    cap = pipeline._call_cap
                    if cap and pipeline.llm_calls >= cap:
                        raise CallBudgetExceeded("LLM call cap %d reached" % cap)
                    pipeline.llm_calls += 1
                    call_index = pipeline.llm_calls
                started = time.time()
                monotonic_started = time.monotonic()
                stage_name = pipeline._call_stage.get()
                model = None
                model_id = ""
                user_prompt = args[1] if len(args) > 1 else kwargs.get("user", "")
                system_prompt = args[0] if args else kwargs.get("system", "")
                entry = {
                    "call": call_index,
                    "stage": stage_name,
                    "started_at": datetime.fromtimestamp(started, timezone.utc).isoformat(),
                    "ended_at": None,
                    "duration_s": None,
                    "status": "running",
                    "input_chars": len(str(system_prompt)) + len(str(user_prompt)),
                    "output_chars": None,
                    "timeout_s": pipeline._backend_timeout(backend, stage_name),
                    "cli_attempts": 1,
                    "json_repair": "이전 출력은 다음 검증에 실패했다" in str(user_prompt),
                    "repair": "이전 출력은 다음 검증에 실패했다" in str(user_prompt),
                    "max_tokens_requested": kwargs.get("max_tokens", args[2] if len(args) > 2 else None),
                    "finish_reason": None,
                    "truncated": None,
                    "output_tokens": None,
                }
                if pipeline._concern_count and str(stage_name).startswith(("reviewer_A", "reviewer_B")):
                    entry["concern_checklist_items"] = pipeline._concern_count
                if isinstance(backend, CrossBackend):
                    model = pipeline.cross_stage_models.get(stage_name)
                    if model:
                        entry["model"] = model
                        entry["model_id"] = model_id_for(
                            model, tier_mode, current_stage.get())
                elif isinstance(backend, (ClaudeCliBackend, CodexCliBackend)):
                    model = "claude" if isinstance(backend, ClaudeCliBackend) else "codex"
                    entry["model"] = model
                    entry["model_id"] = model_id_for(
                        model, tier_mode, current_stage.get())
                with pipeline._call_lock:
                    pipeline.call_log.append(entry)
                    pipeline._active_call = entry
                    pipeline._persist_call_log_locked()
                try:
                    current_cli_attempts.set(0)
                    current_response_metadata.set({})
                    if isinstance(backend, CrossBackend):
                        model = pipeline.cross_stage_models.get(stage_name)
                        if model is None:
                            raise RuntimeError(
                                "cross stage '%s' has no assigned model" % stage_name)
                        model_id = model_id_for(model, tier_mode, current_stage.get())
                        response = backend.chat_with(model, *args, **kwargs)
                        entry["output_chars"] = len(str(response))
                        response_metadata = current_response_metadata.get() or {}
                        entry["response_metadata"] = response_metadata
                        entry.update(response_metadata)
                        entry["status"] = "completed"
                        entry["cli_attempts"] = current_cli_attempts.get() or 1
                        if model in {"claude", "codex"}:
                            entry["exit_code"] = 0
                        return response
                    if isinstance(backend, (ClaudeCliBackend, CodexCliBackend)):
                        model_id = model_id_for(
                            "claude" if isinstance(backend, ClaudeCliBackend) else "codex",
                            tier_mode, current_stage.get())
                    response = backend.chat(*args, **kwargs)
                    entry["output_chars"] = len(str(response))
                    response_metadata = current_response_metadata.get() or {}
                    entry["response_metadata"] = response_metadata
                    entry.update(response_metadata)
                    entry["status"] = "completed"
                    entry["cli_attempts"] = current_cli_attempts.get() or 1
                    if isinstance(backend, (ClaudeCliBackend, CodexCliBackend)):
                        entry["exit_code"] = 0
                    return response
                except ModelCallFailed as exc:
                    # No fallback to the other CLI: the stage becomes '미수행'.
                    pipeline.cross_failures.setdefault(
                        stage_name, {"model": exc.model, "detail": exc.detail,
                                     "reason": exc.reason, "exit_code": exc.exit_code,
                                     "stderr": exc.stderr})
                    entry.update({"status": exc.reason, "error": exc.detail,
                                  "exit_code": exc.exit_code,
                                  "stderr_summary": exc.stderr,
                                  "stdout_error_summary": exc.stdout_summary,
                                  "cli_attempts": getattr(exc, "attempts", 1)})
                    raise
                except CliCallError as exc:
                    cli_model = model or (
                        pipeline.config.backend if pipeline.config.backend in {"claude", "codex"}
                        else ("claude" if isinstance(backend, ClaudeCliBackend) else "codex"))
                    pipeline.cross_failures.setdefault(
                        stage_name, {"model": cli_model, "detail": str(exc),
                                     "reason": exc.reason, "exit_code": exc.exit_code,
                                     "stderr": exc.stderr})
                    entry.update({"status": exc.reason, "error": str(exc),
                                  "exit_code": exc.exit_code,
                                  "stderr_summary": exc.stderr,
                                  "stdout_error_summary": exc.stdout_summary,
                                  "cli_attempts": exc.attempts})
                    raise ModelCallFailed(cli_model, str(exc), exc.reason,
                                          exc.exit_code, exc.stderr, exc.attempts,
                                          exc.stdout_summary) from exc
                except Exception as exc:
                    entry.update({
                        "status": getattr(exc, "reason", "model_error"),
                        "error_type": type(exc).__name__,
                        "error": str(exc)[:500],
                        "exit_code": getattr(exc, "exit_code", None),
                        "stderr_summary": getattr(exc, "stderr", ""),
                        "stdout_error_summary": getattr(exc, "stdout_summary", ""),
                        "cli_attempts": getattr(
                            exc, "attempts", current_cli_attempts.get()),
                    })
                    raise
                else:
                    entry["status"] = "completed"
                    entry["cli_attempts"] = current_cli_attempts.get() or 1
                    if isinstance(backend, (CrossBackend, ClaudeCliBackend, CodexCliBackend)):
                        entry["exit_code"] = 0
                finally:
                    with pipeline._call_lock:
                        entry["duration_s"] = round(time.monotonic() - monotonic_started, 3)
                        entry["ended_at"] = datetime.now(timezone.utc).isoformat()
                        if pipeline._active_call is entry:
                            pipeline._active_call = next(
                                (item for item in reversed(pipeline.call_log)
                                 if item.get("status") == "running"), None)
                        pipeline._persist_call_log_locked()
        return CountedBackend()

    def _persist_call_log_locked(self):
        """Atomically save the in-memory log; caller holds _call_lock."""
        if not self._call_log_path:
            return
        temporary = self._call_log_path.with_name(self._call_log_path.name + ".tmp")
        payload = json.dumps(self.call_log, ensure_ascii=False, indent=2)
        for attempt in range(8):
            try:
                temporary.write_text(payload, encoding="utf-8")
                os.replace(temporary, self._call_log_path)
                return
            except PermissionError:
                # Windows refuses to replace a file another program has open for a
                # moment (antivirus, indexer, a reader). That used to abort the whole
                # review. Wait and retry; the in-memory log is complete and every
                # later update rewrites the file, so a skipped snapshot loses nothing.
                time.sleep(0.05 * (attempt + 1))
        logging.getLogger(__name__).warning(
            "call_log.json is locked by another program; will retry on the next update")

    def _backend_timeout(self, backend, stage_name):
        if isinstance(backend, CrossBackend):
            target = getattr(backend, "backends", {}).get(
                self.cross_stage_models.get(stage_name))
            if target is None:
                return self.config.request_timeout
        else:
            target = backend
        return getattr(target, "timeout", self.config.request_timeout)

    def extract(self, source: str):
        path = validate_input(source)
        paper = load_pdf(path, self.config.chunk_chars, self.config.overlap_chars,
                         pdf_parser=self.config.pdf_parser)
        return self._persist_extraction(paper)

    def extract_bytes(self, data: bytes, source_name: str):
        """Extract a PDF straight from memory; never written to disk as a file."""
        validate_pdf_bytes(data)
        paper = load_pdf_bytes(
            data, source_name, self.config.chunk_chars, self.config.overlap_chars,
            pdf_parser=self.config.pdf_parser,
        )
        return self._persist_extraction(paper)

    def _persist_extraction(self, paper: Paper):
        run_dir = safe_run_dir(self.config.output_root, paper.document_id)
        manifest = {
            "document_id": paper.document_id,
            "source_sha256": paper.source_sha256 or paper.document_id,
            "source_name": paper.source_name,
            "page_count": paper.page_count,
            "chunk_count": len(paper.chunks),
            "parser": paper.parser,
        }
        _write(run_dir / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        # Deterministic, local, no-LLM section/marker detection - mutates
        # paper.sections and each chunk.section in place.
        structure_map = annotate_paper(paper)
        _write(
            run_dir / "structure_map.json",
            json.dumps(structure_map, ensure_ascii=False, indent=2),
        )
        chunks_dir = run_dir / "chunks"
        chunks_dir.mkdir(exist_ok=True)
        for chunk in paper.chunks:
            _write(chunks_dir / (chunk.chunk_id + ".txt"), chunk.text)
        self.audit.append(
            "document_extracted", paper.document_id,
            {"page_count": paper.page_count, "chunk_count": len(paper.chunks), "backend": self.config.backend},
        )
        return paper, run_dir

    def run(self, source: str) -> Path:
        self.started_at = time.time()
        paper, run_dir = self.extract(source)
        return self._review(paper, run_dir)

    def run_bytes(self, data: bytes, source_name: str) -> Path:
        """Run the full review straight from uploaded bytes; no PDF ever touches disk."""
        self.started_at = time.time()
        paper, run_dir = self.extract_bytes(data, source_name)
        return self._review(paper, run_dir)

    def review_revision(self, source: str, original_run_dir: Path) -> Path:
        """Run the normal full review on a resubmitted PDF, then additionally
        check whether the prior run's major/minor issues were addressed - a
        lightweight local stand-in for AgentReview's author-rebuttal round.
        Judges resolution against the new paper's dossier rather than by
        page number, since a revision commonly repaginates the manuscript.
        """
        original_run_dir = Path(original_run_dir).resolve()
        if not original_run_dir.is_dir():
            raise ValueError("Original run directory not found: %s" % original_run_dir)
        final_path = self.run(source)
        new_run_dir = final_path.parent
        issues = load_original_issues(original_run_dir)
        if issues:
            new_dossier = (new_run_dir / "global_dossier.md").read_text(encoding="utf-8")
            llm = create_backend(self.config)
            resolutions = RevisionAgent(llm).review(new_dossier, issues)
            trace = (
                render_traceability_matrix(resolutions) + "\n\n"
                + rerevision_summary(resolutions)
            )
            _write(new_run_dir / "revision_trace.md", trace)
            self.audit.append(
                "revision_traced", new_run_dir.name,
                {"original_run": str(original_run_dir), "issue_count": len(issues), "backend": self.config.backend},
            )
        return final_path

    def _review(self, paper: Paper, run_dir: Path) -> Path:
        started_at = getattr(self, "started_at", time.time())
        self.llm_calls = 0
        self.call_log = []
        self.cross_failures = {}
        self._active_call = None
        mode = self.config.review_mode
        if mode not in {"fast", "balanced", "precise"}:
            raise ValueError("review_mode must be fast, balanced, or precise")
        document_dir = run_dir
        run_dir = document_dir / (mode + "-" + self.config.backend)
        run_dir.mkdir(parents=True, exist_ok=True)
        if (document_dir / "manifest.json").exists():
            shutil.copy2(document_dir / "manifest.json", run_dir / "manifest.json")
        if (document_dir / "structure_map.json").exists():
            shutil.copy2(document_dir / "structure_map.json", run_dir / "structure_map.json")
        if (document_dir / "chunks").exists() and not (run_dir / "chunks").exists():
            shutil.copytree(document_dir / "chunks", run_dir / "chunks")
        final_path = run_dir / "final_review.md"
        state_path = run_dir / "run_state.json"
        use_graph = self.config.orchestrator == "graph"

        with _RunLock(document_dir / "review.lock"):
            self._call_log_path = run_dir / "call_log.json"
            digest = feedback_digest(run_dir)
            if state_path.exists() and final_path.exists():
                state = json.loads(state_path.read_text(encoding="utf-8"))
                # Recorded human verdicts change the verdict, so a run whose
                # feedback was edited since it completed must be synthesized
                # again. Every upstream stage is cached and the final report is a
                # template (v2), so this costs no LLM call at all.
                if (
                    state.get("status") == "completed"
                    and state.get("mode") == mode
                    and state.get("backend", "ollama") == self.config.backend
                    and state.get("model") == self.config.model
                    and bool(state.get("cross_full", False)) == bool(self.config.cross_full)
                    and bool(state.get("chief", False)) == bool(self.config.chief)
                    and state.get("rebuttal") == self.config.rebuttal
                    and state.get("orchestrator", "pipeline") == self.config.orchestrator
                    and (not use_graph or (
                        state.get("graph_rounds") == self.config.graph_rounds
                        and state.get("graph_max_loops") == self.config.graph_max_loops))
                    and bool(state.get("stability_pass", False)) == self.config.stability_pass
                    and bool(state.get("minor_pass", False)) == self.config.minor_pass
                    and bool(state.get("minor_pass_llm", False)) == self.config.minor_pass_llm
                    and state.get("prompt_version") == _effective_prompt_version(self.config)
                    and tuple(state.get("field_override", ())) == normalize_fields(self.config.media_fields)
                    and state.get("feedback_digest", "none") == digest
                    # A partial run (call cap) is never reused as final.
                    and not state.get("skipped_stages")
                ):
                    return final_path
            self._state(state_path, "starting", mode, 0, 10, backend=self.config.backend,
                        model=effective_model(self.config))
            self.audit.append("review_started", paper.document_id, {"mode": mode, "backend": self.config.backend})
            try:
                if not use_graph:
                    for name in ("dialogue.json", "graph_trace.json"):
                        (run_dir / name).unlink(missing_ok=True)
                profile = "local" if self.config.backend == "ollama" else "full"
                limit_profile = "cross_full" if self.config.cross_full else profile
                graph_budget = {"graph": use_graph, "graph_rounds": self.config.graph_rounds,
                                "graph_max_loops": self.config.graph_max_loops}
                limit = call_limit(mode, limit_profile, self.config.max_llm_calls,
                                   rebuttal=rebuttal.enabled(self.config),
                                   chief=self.config.chief,
                                   minor=self.config.minor_pass_llm, **graph_budget)
                skipped = []
                llm = self._counted_backend(create_backend(self.config), limit)
                cross_plan = []
                if self.config.backend == "cross":
                    cross_plan = cross.reviewer_plan(
                        reviewer_keys(mode), self.config.cross_full)
                    self.cross_stage_models = cross.stage_models(
                        reviewer_keys(mode), self.config.cross_full)
                editor = EditorAgent(llm)  # final report template only
                cache_key = _cache_key(self.config)
                cache_dir = run_dir / "cache" / cache_key
                cache_dir.mkdir(parents=True, exist_ok=True)
                store = LiteratureStore(self.config.library_root)
                embedder = LocalEmbedder(
                    self.config.embedding_model, self.config.ollama_host
                )
                catalog = JournalCatalog(self.config.journal_catalog)
                journal_profiles = catalog.load()
                # v2 deterministic pre-processing (no LLM): stats, hypotheses,
                # claim candidates, citations, report checks, rule-based
                # literature queries/hits and the catalog ranking. Keyed by
                # library version + catalog digest like the stages it feeds.
                pre_cache = cache_dir / ("pre.v%d.lib%d.%s.json" % (
                    PRE_VERSION, store.version(),
                    self._catalog_digest(self.config.journal_catalog)))
                if pre_cache.exists():
                    pre = json.loads(pre_cache.read_text(encoding="utf-8"))
                else:
                    pre = build_pre(paper, journal_profiles=journal_profiles,
                                    use_profiles=self.config.knowledge_v2,
                                    align_check=self.config.align_check)
                    with llm.stage("literature_search"):
                        pre["lit_hits"] = hits_as_rows(LiteratureSearchAgent(
                            llm, store, embedder).search(pre["lit_queries"]))
                # Refresh this deterministic field even when upgrading an old
                # pre cache, without repeating the literature-search stage.
                pre["limitations"] = extract_limitations(paper.page_texts)
                _write(pre_cache, json.dumps(pre, ensure_ascii=False, indent=2))
                pre["target_journal"] = self.config.target_journal
                pre["knowledge_v2"] = self.config.knowledge_v2
                if self.config.align_check:
                    pre["align_check"] = True
                if self.config.scope_guard:
                    pre["scope_guard"] = True
                if self.config.prompt_v3:
                    pre["prompt_v3"] = True
                if self.config.referee_mode:
                    pre["referee_mode"] = True
                self._concern_count = 0
                if self.config.concern_checklist:
                    concerns = select_concerns(detect_designs(pre), self.config.concern_checklist_max)
                    pre["concern_checklist"] = concerns
                    self._concern_count = len(concerns)
                reset_injected()
                _write(run_dir / "pre.json", json.dumps(pre, ensure_ascii=False, indent=2))
                manuscript = "\n".join(
                    paper.page_texts[page] for page in sorted(paper.page_texts))

                # v2 stage 2: one reader call (+1 JSON repair) replaces the
                # fact cards, the dossier and per-chunk claim extraction.
                # All profiles get page-marked section excerpts; CLI gets
                # an 18k-char distributed view and Ollama remains at <=6k.
                reader = ReaderAgent(llm, profile=profile)
                reader_cache = cache_dir / (
                    FULL_READER_CACHE_NAME if profile == "full" else "reader.json")
                try:
                    self._state(state_path, "reader", mode, 1, 10)
                    with llm.stage("reader"):
                        reading = reader.read(paper, pre, reader_cache)
                except ModelCallFailed as exc:
                    skipped.append(skipped_stage("reader", "원고 분석가: %s" % exc,
                                                 reason=exc.reason))
                    reading = {"map": {key: "" for key in MAP_KEYS}, "claims": [],
                               "field_hint": [], "summary": "", "llm_calls": 0,
                               "errors": ["독해자 CLI 실패: %s" % exc.reason],
                               "failure": exc.reason}
                except CallBudgetExceeded:
                    skipped.append(skipped_stage("reader", "원고 분석가: 호출 상한"))
                    reading = {"map": {key: "" for key in MAP_KEYS}, "claims": [],
                               "field_hint": [], "summary": "", "llm_calls": 0,
                               "errors": ["독해자 미수행: 호출 상한"],
                               "failure": "call_limit"}
                if reading.get("failure") and not any(
                    row["stage"] == "reader" for row in skipped
                ):
                    skipped.append(skipped_stage(
                        "reader", "; ".join(reading.get("errors", [])),
                        reason=reading["failure"],
                    ))
                _write(run_dir / "reader.json",
                       json.dumps(reading, ensure_ascii=False, indent=2))
                dossier = render_dossier(reading, paper.chunks)
                evidence_cards = reader_evidence_cards(reading, pre, paper)
                # v2: manuscript keyword scores first; the reader's
                # field_hint ('연구 분야:' line) only breaks ties or zeros.
                auto_fields = classify_fields(dossier, manuscript)
                user_fields = normalize_fields(self.config.media_fields)
                fields = user_fields or auto_fields
                field_source = "cli" if user_fields else "keywords"
                # '총괄 편집장' review plan: one call after the reader and
                # before the reviewers; every value whitelisted by the code.
                chief = None
                chief_plan = None
                chief_suffix = ""
                if self.config.chief:
                    self._state(state_path, "chief_plan", mode, 1, 10)
                    chief = ChiefOrchestrator(
                        llm, mode, profile,
                        self.cross_stage_models if self.config.backend == "cross" else None)
                    chief.assign("chief_plan", cross.CHIEF_PLAN_MODEL)
                    (cache_dir / mode).mkdir(parents=True, exist_ok=True)
                    plan_record = chief.plan(pre, reading, fields, paper,
                                             cache_dir / mode / "chief_plan.json")
                    plan_record["user_fields"] = list(user_fields) if user_fields else None
                    _write(run_dir / "plan.json",
                           json.dumps(plan_record, ensure_ascii=False, indent=2))
                    chief_plan = plan_record["adopted"]
                    chief_suffix = ".chief-" + plan_record["digest"]
                    if not user_fields and tuple(chief_plan["fields"]) != tuple(fields):
                        fields = tuple(chief_plan["fields"])  # user fields always win
                        field_source = "chief"
                # config.rebuttal decides when set; otherwise the chief's plan.
                use_rebuttal = rebuttal.enabled(self.config, chief_plan)
                if use_rebuttal and not rebuttal.enabled(self.config):
                    limit = call_limit(mode, limit_profile, self.config.max_llm_calls,
                                       rebuttal=True, chief=self.config.chief,
                                       minor=self.config.minor_pass_llm, **graph_budget)
                    self._call_cap = limit
                _write(run_dir / "field_selection.json", json.dumps({
                    "fields": list(fields),
                    "labels": [FIELDS[key] for key in fields],
                    "auto": list(auto_fields),
                    "user": list(user_fields) if user_fields else None,
                    "source": field_source,
                    "hint": list(reading.get("field_hint", [])),
                }, ensure_ascii=False, indent=2))
                _write(run_dir / "global_dossier.md", dossier)
                _write(
                    run_dir / "evidence_cards.json",
                    json.dumps(
                        [card.as_dict() for card in evidence_cards],
                        ensure_ascii=False, indent=2,
                    ),
                )
                self._state(state_path, "specialists", mode, 2, 10)

                # Keyed by catalog digest (not just mode) so a stale cache can
                # never mask an edited journal_catalog.json.
                journal_cache = cache_dir / mode / (
                    "journal_recommendation.fit-v1.%s%s.md"
                    % (self._catalog_digest(self.config.journal_catalog),
                       "-kbv2" if self.config.knowledge_v2 else "")
                )
                journal_cache.parent.mkdir(parents=True, exist_ok=True)
                if journal_cache.exists() and not catalog.expiry_notice(journal_profiles):
                    journal_review = ReviewArtifact(
                        "journal_recommendation", "저널 적합도 추천 에이전트",
                        journal_cache.read_text(encoding="utf-8"),
                    )
                else:
                    # Template only (no LLM): ranked on the manuscript text
                    # so it matches pre.json's journal_rank.
                    journal_review = JournalRecommendationAgent(
                        llm, catalog
                    ).review(dossier, basis_text=manuscript,
                             use_profiles=self.config.knowledge_v2,
                             designs=pre.get("designs", ()),
                             page_texts=paper.page_texts)
                    _write(journal_cache, journal_review.content)

                # v2 stage 3: reviewers A (argument/theory/novelty), B
                # (methods/evidence) and C (field rubric; folded into A in
                # fast) replace the five specialists plus the literature and
                # novelty calls. Each lens becomes a legacy-id artifact.
                keys = reviewer_keys(mode)
                if chief_plan:
                    keys = tuple(key for key in keys if key in chief_plan["reviewers"])
                    if cross_plan:
                        cross_plan = cross.reviewer_plan(keys, self.config.cross_full)
                        for stage_name in [name for name in self.cross_stage_models
                                           if name.startswith("reviewer_")]:
                            self.cross_stage_models.pop(stage_name)
                        self.cross_stage_models.update(
                            cross.stage_models(keys, self.config.cross_full))

                def chief_directive(key):
                    return chief_agent.directive(chief_plan, key, mode) if chief_plan else ""
                def reviewer_instances(key, model=None, secondary=False, question=None):
                    directive = chief_directive(key)
                    if question:
                        directive += "\n<총괄 편집장 재검토 질문>\n%s\n</총괄 편집장 재검토 질문>" % question
                    common = dict(
                        mode=mode, profile=profile, fields=fields, model=model,
                        secondary=secondary, directive=directive,
                        max_input_chars=self.config.reviewer_b_max_chars,
                        max_tokens=self.config.reviewer_max_tokens)
                    if self.config.full_input:
                        common.update(
                            full_input=True,
                            full_input_b_max_chunks=self.config.full_input_b_max_chunks,
                            full_input_lens_split=self.config.full_input_lens_split)
                    base = ReviewerAgent(llm, key, **common)
                    if key == "A" and self.config.split_a and not question:
                        return [ReviewerAgent(llm, key, lens_only=lens, **common)
                                for lens in base.lenses]
                    return [base]
                if cross_plan:
                    reviewers = [agent for key, model, secondary in cross_plan
                                 for agent in reviewer_instances(key, model, secondary)]
                else:
                    reviewers = [agent for key in keys for agent in reviewer_instances(key)]
                if self.config.split_a and not self.config.max_llm_calls:
                    limit += _split_a_extra_calls(reviewers)
                    self._call_cap = limit
                if self.config.full_input and not self.config.max_llm_calls:
                    extra_b = sum(max(0, len(agent.inputs(paper, pre)[0]) - 1)
                                  for agent in reviewers if agent.key == "B")
                    limit += extra_b
                    self._call_cap = limit
                reviewer_cache = cache_dir / mode / "reviewers"
                reviewer_cache.mkdir(parents=True, exist_ok=True)
                if self.config.stability_pass and not self.config.max_llm_calls:
                    limit += sum(agent.key == "B" for agent in reviewers)
                    self._call_cap = limit

                def run_reviewer(agent, pages=None):
                    if pages is not None:
                        outcome = agent.review(paper, pre, reading, pages=pages,
                                               allow_repair=False, strict_pages=True)
                        return agent.artifacts(outcome), [], outcome["dedup"]
                    # A chief plan changes the prompt: its digest keys the cache.
                    cached = reviewer_cache / (agent.cache_id + chief_suffix + ".dedup2" +
                                               (".stable" if self.config.stability_pass else "") + ".json")
                    if cached.exists():
                        payload = json.loads(cached.read_text(encoding="utf-8"))
                    else:
                        with llm.stage("reviewer_" + agent.stage_id):
                            outcome = agent.review(paper, pre, reading)
                        if self.config.stability_pass and agent.key == "B":
                            outcome = self._stability_review(agent, outcome, paper, pre, reading)
                        payload = {
                            "novelty": outcome["novelty"],
                            "dedup": outcome["dedup"],
                            "llm_calls": outcome["llm_calls"],
                            "artifacts": [{
                                "agent_id": item.agent_id, "title": item.title,
                                "content": item.content, "metadata": item.metadata,
                                "observations": [row.as_dict() for row in item.observations],
                            } for item in agent.artifacts(outcome)],
                        }
                        if outcome["skipped_chunks"]:
                            # Partial (call cap): never cache, rerun completes it.
                            skipped.append(skipped_stage(
                                "reviewer_" + agent.cache_id, "%s: 입력 %d개 중 %d개 미수행" % (
                                    agent.title, outcome["input"]["chunks"],
                                    outcome["skipped_chunks"])))
                        if outcome.get("failed_chunks"):
                            skipped.append(skipped_stage(
                                "reviewer_" + agent.stage_id,
                                "%s: %d CLI call(s) failed" % (
                                    agent.title, outcome["failed_chunks"]),
                                reason="cli_error"))
                        if not outcome["skipped_chunks"] and not outcome.get("failed_chunks"):
                            _write(cached, json.dumps(payload, ensure_ascii=False, indent=2))
                    artifacts = [ReviewArtifact(
                        item["agent_id"], item["title"], item["content"],
                        metadata=item["metadata"],
                        observations=[Observation(**row) for row in item["observations"]],
                    ) for item in payload["artifacts"]]
                    return artifacts, payload["novelty"], [
                        {"reviewer": agent.cache_id, **record}
                        for record in payload.get("dedup", [])]

                worker_count = _reviewer_worker_count(self.config, reviewers)
                with ThreadPoolExecutor(max_workers=worker_count) as executor:
                    outcomes = list(executor.map(run_reviewer, reviewers))
                reviews = [item for artifacts, _, _ in outcomes for item in artifacts]
                input_rows = []
                for review in reviews:
                    input_info = review.metadata.get("input") or {}
                    if "reduction_rate" not in input_info:
                        continue
                    input_rows.append({
                        "reviewer": review.metadata.get("reviewer", ""),
                        "lens": review.metadata.get("lens", review.agent_id),
                        "model": review.metadata.get("model", ""),
                        **input_info,
                    })
                input_metrics = {
                    "full_text_chars": sum(
                        len("[p.%d]\n%s" % (page, paper.page_texts[page].strip()))
                        for page in sorted(paper.page_texts)),
                    "reviewers": input_rows,
                }
                if self.config.full_input:
                    input_metrics["coverage"] = input_coverage(paper, pre, input_rows)
                _write(run_dir / "reviewer_input_metrics.json", json.dumps(
                    input_metrics, ensure_ascii=False, indent=2))
                novelty_rows = [row for _, rows, _ in outcomes for row in rows]
                if self.config.cross_full:
                    # Reviewer A ran on both models: keep one row per
                    # (hit, relation) so the same comparison is not listed twice.
                    seen_novelty, unique_novelty = set(), []
                    for row in novelty_rows:
                        key_ = (row["hit_id"], row["relation"])
                        if key_ not in seen_novelty:
                            seen_novelty.add(key_)
                            unique_novelty.append(row)
                    novelty_rows = unique_novelty
                _write(run_dir / "dedup.json", json.dumps(
                    {"merges": [row for _, _, merged in outcomes for row in merged]},
                    ensure_ascii=False, indent=2))
                literature = literature_artifact(
                    pre, store.version(), empty=store.count() == 0)
                novelty = novelty_artifact(pre, novelty_rows)
                _write(run_dir / "literature_search.md", literature.content)
                _write(run_dir / "novelty_review.md", novelty.content)
                _write(run_dir / "journal_recommendations.md", journal_review.content)

                graph_suffix = ""
                if use_graph:
                    from .graph.build import run_graph

                    def followup_review(key, pages, question):
                        model = cross.BASE_REVIEWER_MODELS[key] if cross_plan else None
                        agent, = reviewer_instances(key, model, question=question)
                        artifacts, _, _ = run_reviewer(agent, pages)
                        return artifacts

                    active = {key: tuple(model for k, model, _ in cross_plan if k == key)
                              if cross_plan else ("",) for key in keys}
                    self._state(state_path, "graph", mode, 6, 10)
                    graph = run_graph(
                        reviews, paper, pre, active, llm, followup_review,
                        lambda: self.llm_calls, lambda: self.llm_calls < self._call_cap,
                        self.cross_stage_models, cross=bool(cross_plan),
                        rounds=self.config.graph_rounds, max_loops=self.config.graph_max_loops,
                        arbiter=self.config.arbiter)
                    reviews = graph["reviews"]
                    skipped.extend(graph["skipped"])
                    dialogue_json = json.dumps(graph["dialogue"], ensure_ascii=False, indent=2)
                    _write(run_dir / "dialogue.json", dialogue_json)
                    _write(run_dir / "graph_trace.json", json.dumps({
                        "nodes": graph["trace"], "calls_used": graph["calls_used"],
                        "skipped": graph["skipped"], "loops": graph["loop"],
                    }, ensure_ascii=False, indent=2))
                    graph_suffix = ".graph-" + hashlib.sha256(
                        dialogue_json.encode("utf-8")).hexdigest()[:16]
                    chief_suffix += graph_suffix

                specialist_dir = run_dir / "specialists"
                specialist_dir.mkdir(exist_ok=True)
                for index, review in enumerate(reviews, start=1):
                    suffix = ("." + review.metadata["model"]
                              if review.metadata.get("secondary") else "")
                    _write(specialist_dir / (review.agent_id + suffix + ".md"),
                           review.content)
                    self._state(
                        state_path, review.agent_id, mode, 2 + index, 10
                    )
                reviews.extend([literature, novelty, journal_review])

                # Minor-point pass: deterministic detectors + one LOW-tier
                # call. Rows similar to a reviewer finding are dropped here;
                # the artifact joins `reviews` after the editorial stage, so
                # minor rows never trigger the (HIGH-tier) editorial call.
                minor_artifact = None
                if self.config.minor_pass:
                    minor_cache = cache_dir / mode / ("minor_pass%s.json" % graph_suffix)
                    if minor_cache.exists():
                        minor_rows = [Observation(**row) for row in json.loads(
                            minor_cache.read_text(encoding="utf-8"))]
                        minor_agent = MinorAgent(None, use_llm=False)
                    else:
                        minor_agent = MinorAgent(llm, use_llm=self.config.minor_pass_llm)
                        if cross_plan:
                            self.cross_stage_models["minor_pass"] = cross.READER_MODEL
                        with llm.stage("minor_pass"):
                            minor_outcome = minor_agent.review(
                                paper, [obs for item in reviews for obs in item.observations])
                        minor_rows = minor_outcome["rows"]
                        if minor_outcome["llm_calls"] or not minor_agent.use_llm:
                            _write(minor_cache, json.dumps(
                                [row.as_dict() for row in minor_rows],
                                ensure_ascii=False, indent=2))
                    if minor_rows:
                        minor_artifact = minor_agent.artifact(
                            {"rows": minor_rows, "deterministic": len(minor_rows), "llm": 0})

                # v2 stage 4: one '편집 감수자' call (+1 repair) replaces the
                # verification round, disagreement resolution, adversarial
                # audit and revision suggestions. Targets and disagreements
                # stay deterministic; the call only judges them, and every
                # part of its output is applied or rejected mechanically.
                targets = collect_verification_targets(reviews)
                disagreements = detect_disagreements(reviews)
                reviewer_reviews = list(reviews)
                cross_counts = {}
                if cross_plan:
                    # Editorial auditor: the opposite of the model that
                    # produced more observations (tie -> Codex). The same
                    # model re-checks source pages in precise mode.
                    cross_counts = cross.observation_counts(reviewer_reviews)
                    auditor = cross.auditor_for(cross_counts)
                    self.cross_stage_models["editorial"] = auditor
                    self.cross_stage_models["source_recheck"] = auditor
                editorial_cache = cache_dir / mode / (
                    ("editorial.limitations-v1.local-revisions-v1%s.json" if profile == "local"
                     else "editorial.limitations-v1%s.json") % chief_suffix)
                if editorial_cache.exists():
                    edited = json.loads(editorial_cache.read_text(encoding="utf-8"))
                else:
                    agent = EditorialAgent(
                        llm, profile=profile,
                        compact_prompt=self.config.compact_editorial_prompt,
                        dedup=self.config.editorial_dedup,
                        full_input=self.config.full_input,
                        full_input_chars=self.config.full_input_editorial_chars)
                    with llm.stage("editorial"):
                        outcome = agent.review(paper, pre, reading, reviews, targets,
                                               disagreements)
                    edited = {
                        "status": outcome["status"], "input": outcome["input"],
                        "llm_calls": outcome["llm_calls"],
                        "audit": outcome["audit"], "verdicts": outcome["verdicts"],
                        "resolved": outcome["resolved"],
                        "revisions": outcome["revisions"],
                        "rejection_categories": outcome["rejections"],
                        "limitation_assessments": outcome["limitation_assessments"],
                        "failures": outcome["failures"],
                        "context_fit": outcome["context_fit"],
                        "context_profile": outcome["context_profile"],
                        "audit_content": agent.audit_content(outcome),
                        "verification": [row.as_dict() for row in
                                         outcome["verification"] or []],
                    }
                    if outcome["status"] != "skipped":
                        _write(editorial_cache, json.dumps(
                            edited, ensure_ascii=False, indent=2))
                if edited["status"] == "skipped":
                    skipped.append(skipped_stage("editorial", EditorialAgent.title))
                rebuttal_result = None
                if use_rebuttal and edited["status"] == "completed":
                    rebuttal_result = self._rebuttal(
                        cache_dir / mode, paper, edited, reviewer_reviews, profile, llm,
                        cross_plan)
                    if rebuttal_result["status"] == "partial":
                        skipped.append(skipped_stage("rebuttal", "반론(소명)"))
                    edited = {**edited, "audit": rebuttal.restore(
                        edited["audit"], rebuttal_result)}
                    edited["audit_content"] = EditorialAgent.audit_content({
                        "status": edited["status"], "input": edited["input"],
                        "audit": edited["audit"], "verdicts": edited["verdicts"],
                        "revisions": edited["revisions"],
                        "rejections": edited["rejection_categories"]})
                    _write(run_dir / "rebuttal.json", json.dumps(
                        rebuttal_result, ensure_ascii=False, indent=2))
                _write(run_dir / "editorial.json",
                       json.dumps(edited, ensure_ascii=False, indent=2))
                _write(run_dir / "limitations.json", json.dumps({
                    "items": pre.get("limitations", []),
                    "assessments": edited.get("limitation_assessments", []),
                }, ensure_ascii=False, indent=2))
                reviews = EditorialAgent.reapply(reviews, edited)
                if minor_artifact is not None:
                    reviews.append(minor_artifact)
                if targets:
                    verification = EditorialAgent.verification_from(edited)
                    _write(run_dir / "verification_round.md", verification.content)
                    reviews.append(verification)
                # One additional source-page adjudication for editorial major
                # findings in precise mode; the counted wrapper enforces cap 8.
                recheck = {"status": "not_run", "items": []}
                if mode == "precise" and profile == "full" and edited.get("status") != "skipped":
                    pending_target_ids = {row.get("target_id") for row in edited.get("verdicts", [])
                                          if row.get("verdict") == "major"}
                    target_rows = {"V%d" % index: row
                                   for index, row in enumerate(targets, start=1)}
                    pending_targets = [target_rows[target_id] for target_id in pending_target_ids
                                       if target_id in target_rows]
                    major_rows = [Observation(**row) for row in edited.get("verification", [])
                                  if row.get("severity") == "major" and any(
                                      row.get("claim") == target.get("claim") and
                                      row.get("pages") == target.get("pages")
                                      for target in pending_targets)]
                    if major_rows:
                        recheck = {"status": "skipped", "items": []}
                        try:
                            pages = sorted({page for row in major_rows for page in row.pages})
                            source = "\n\n".join(
                                "[p.%d]\n%s" % (page, paper.page_texts.get(page, ""))
                                for page in pages)
                            prompt = SOURCE_RECHECK_PROMPT.format(
                                items=json.dumps([{"id": row.observation_id, "claim": row.claim,
                                                   "pages": row.pages} for row in major_rows], ensure_ascii=False),
                                source=source)
                            with llm.stage("source_recheck"):
                                raw = llm.chat(BASE_SYSTEM + "\n원문 근거 재확인자", prompt,
                                               max_tokens=900, json_mode=True)
                            payload = json.loads(raw)
                            allowed = {row.observation_id for row in major_rows}
                            items = [item for item in payload.get("items", [])
                                     if item.get("id") in allowed and
                                     item.get("verdict") in {"major", "minor", "resolved"}]
                            recheck = {"status": "completed", "items": items}
                            decisions = {item["id"]: item["verdict"] for item in items}
                            for review in reviews:
                                kept = []
                                for row in review.observations:
                                    verdict = decisions.get(row.observation_id)
                                    if verdict == "resolved":
                                        continue
                                    if verdict == "minor":
                                        row.severity = "minor"
                                    kept.append(row)
                                review.observations = kept
                        except (CallBudgetExceeded, ValueError, TypeError, AttributeError):
                            pass
                        _write(run_dir / "source_recheck.json",
                               json.dumps(recheck, ensure_ascii=False, indent=2))
                if chief:
                    # Targeted re-review: the code picks at most one weak but
                    # important finding (or an unraised design check); one
                    # reviewer re-reads those pages once, validated as usual.
                    reviews, rereview_record = chief.rereview(
                        reviews, paper, pre, reading, chief_plan, fields,
                        cache_dir / mode / ("chief_rereview%s.json" % chief_suffix),
                        model_for=(lambda key: cross.BASE_REVIEWER_MODELS[key])
                        if cross_plan else None)
                    _write(run_dir / "chief_rereview.json",
                           json.dumps(rereview_record, ensure_ascii=False, indent=2))
                unresolved = 0
                if disagreements:
                    content = resolution_content(disagreements, edited["resolved"])
                    _write(run_dir / "disagreement_resolution.md", content)
                    reviews.append(ReviewArtifact(
                        "disagreement_resolution", EditorialAgent.title, content))
                    unresolved = unresolved_disagreement_count(content)
                audit_content = edited["audit_content"]
                audit_artifact = ReviewArtifact(
                    "adversarial_audit", EditorialAgent.title, audit_content,
                    metadata={"validation_failures": [
                        row for row in edited["failures"]
                        if row["agent_id"] == "adversarial_audit"]})
                # Same cache path as before so eval stage_audit keeps working.
                if edited["status"] != "skipped":
                    _write(cache_dir / mode / "adversarial_audit.md", audit_content)
                _write(run_dir / "adversarial_audit.md", audit_content)
                self._state(state_path, "editor", mode, 9, 10)
                revisions = edited["revisions"]
                revision_rejections = edited["rejection_categories"]
                _write(run_dir / "revisions.json", json.dumps(revisions,
                       ensure_ascii=False, indent=2))
                _write(run_dir / "revision_quality.json", json.dumps({
                    "revisions_valid": len(revisions),
                    "revisions_rejected": sum(revision_rejections.values()),
                    "rejection_categories": revision_rejections,
                }, ensure_ascii=False, indent=2))
                dismissed = dismissed_ids(run_dir)
                final = editor.synthesize(
                    dossier, reviews, audit_artifact,
                    evidence_cards=evidence_card_digest(evidence_cards),
                    unresolved_disagreements=unresolved,
                    dismissed_ids=dismissed,
                    pre=pre,
                )
                final_content = _artifact_content(final, "final review")
                if chief:
                    self._state(state_path, "chief_letter", mode, 9, 10)
                    majors, decision = deterministic_decision(reviews, unresolved, dismissed)
                    if cross_plan:
                        chief.assign("chief_letter", cross.chief_model(
                            self.cross_stage_models.get("editorial", cross.CODEX)))
                    letter_record = chief.letter(
                        reviews, decision, majors, disagreements, paper, dismissed,
                        cache_dir / mode / ("chief_letter%s.%s.json" % (chief_suffix, digest)))
                    _write(run_dir / "chief_letter.json",
                           json.dumps(letter_record, ensure_ascii=False, indent=2))
                    # The letter goes first; the verdict sections below are
                    # untouched (enforce_decision_section already ran).
                    final_content = chief_agent.render_letter(letter_record) + "\n" + final_content
                    skipped.extend(chief.skipped)
                element_result = None
                if self.config.element_checks:
                    # Run after all model calls and editorial synthesis: these
                    # deterministic findings cannot alter LLM input or count.
                    element_result = check_elements(paper.page_texts, pre)
                    reviews.append(element_result["artifact"])
                    _write(run_dir / "element_checks.json", json.dumps({
                        "checked": element_result["checked"],
                        "findings": [{key: (value.as_dict() if key == "observation" else value)
                                      for key, value in finding.items()}
                                     for finding in element_result["findings"]],
                        "section_pages": element_result["section_pages"],
                    }, ensure_ascii=False, indent=2))
                for row in skipped:
                    failure = self.cross_failures.get(row["stage"])
                    if failure:
                        # A CLI failure, not the cap; never retried on the
                        # other model.
                        row["reason"] = failure.get("reason", "cli_error")
                        row["model"] = failure["model"]
                        row["detail"] = ("%s (%s CLI 호출 실패, 다른 모델로 대체하지 않음)" % (
                            row["detail"] or row["stage"], failure["model"])).strip()
                    elif cross_plan:
                        row["model"] = self.cross_stage_models.get(row["stage"], "")
                if cross_plan:
                    _write(run_dir / "cross_models.json", json.dumps(cross.cross_summary(
                        reviewer_reviews, disagreements, self.cross_stage_models,
                        cross_counts, self.config.cross_full, skipped),
                        ensure_ascii=False, indent=2))
                _write(run_dir / "call_budget.json", json.dumps({
                    "limit": limit, "used": self.llm_calls, "skipped_stages": skipped,
                }, ensure_ascii=False, indent=2))
                with self._call_lock:
                    self._persist_call_log_locked()
                if skipped:
                    # Partial result: say which LLM stages did not run so a
                    # thin report is never mistaken for a clean one.
                    cap_hit = any(row["reason"] == "call_limit" for row in skipped)
                    final_content = final_content.rstrip() + (
                        "\n\n# %s 단계 (%s)\n\n%s\n" % (
                            SKIPPED,
                            "호출 상한 %d회" % limit if cap_hit else "모델 호출 실패",
                            "\n".join(
                                "- %s: %s" % (row["stage"], row["detail"] or SKIPPED)
                                for row in skipped)))
                trace_doc = build_trace(
                    reviewer_reviews, reviews, edited, revisions, dismissed, recheck)
                trace_doc["editorial_context_fit"] = {
                    "profile": edited.get("context_profile", {}),
                    "decisions": edited.get("context_fit", [])}
                if element_result is not None:
                    trace_doc["element_checks"] = {
                        "checked": element_result["checked"],
                        "finding_count": len(element_result["findings"]),
                    }
                trace_doc["knowledge_v2"] = {
                    "enabled": bool(self.config.knowledge_v2),
                    "injected": injected_snapshot() if self.config.knowledge_v2 else {}}
                trace_doc["knowledge_v2"]["article_type"] = pre.get("article_type")
                _write(run_dir / "trace.json", json.dumps(trace_doc, ensure_ascii=False, indent=2))
                observation_index = self._write_observation_index(run_dir, reviews)
                self._write_validation_report(run_dir, reviews)
                # Assembled from validated Observations with plain string
                # formatting, not another LLM call, so it can never cite an
                # agent/page/quote a specialist review didn't already prove.
                final_content = (
                    final_content.rstrip() + "\n\n"
                    + render_limitations(pre.get("limitations", []),
                                        edited.get("limitation_assessments", []))
                    + "\n\n# Evidence Trace 표\n\n"
                    + render_evidence_trace(reviews) + "\n\n"
                    + "# 근거 기반 수정안\n\n"
                    + render_revisions(revisions, load_feedback(run_dir)) + "\n\n"
                    + (rebuttal.render_section(rebuttal_result) + "\n\n"
                       if rebuttal_result else "")
                    + "# 사람 검토 의견\n\n"
                    + render_feedback_section(run_dir, observation_index, revisions) + "\n"
                )
                if element_result is not None:
                    final_content += "\n\n" + element_result["artifact"].content + "\n"
                _write(final_path, final_content)
                # Score the report only after it is on disk, since the
                # metrics are computed from the written file and the saved
                # source chunks. The quality section is appended afterwards
                # so it can never inflate its own citation metrics.
                flags = self._evaluate(run_dir, final_path)
                self._state(
                    state_path, "completed", mode, 10, 10,
                    feedback=digest, quality_flags=flags, backend=self.config.backend,
                    model=effective_model(self.config),
                    prompt_version=_effective_prompt_version(self.config),
                    field_override=normalize_fields(self.config.media_fields),
                    skipped_stages=skipped, cross_full=self.config.cross_full,
                    chief=self.config.chief, rebuttal=self.config.rebuttal,
                )
                write_result(run_dir, paper, self.config, started_at,
                             time.time(), self.llm_calls)
                # `reviews` holds the 5 lens artifacts of reviewers A/B(/C) +
                # literature/novelty/journal = 8 (+1 per conditional pass);
                # +2 accounts for the editorial reviewer and EditorAgent.
                self.audit.append(
                    "review_completed", paper.document_id,
                    {
                        "agent_count": len(reviews) + 2, "mode": mode,
                        "backend": self.config.backend,
                        "quality_flags": [flag["metric"] for flag in flags],
                        "dismissed_observations": len(dismissed),
                    },
                )
                return final_path
            except Exception as exc:
                with self._call_lock:
                    self._persist_call_log_locked()
                self._state(
                    state_path, "failed", mode, 0, 10,
                    error=type(exc).__name__, backend=self.config.backend,
                    model=effective_model(self.config),
                )
                self.audit.append(
                    "review_failed", paper.document_id,
                    {"mode": mode, "backend": self.config.backend, "error": type(exc).__name__},
                )
                raise

    def _stability_review(self, agent, outcome, paper, pre, reading):
        """One validated repeat, never a repair loop or an unvalidated vote.

        Singles from either run survive only at high confidence. LOW is
        forced for the extra CLI call even when the main run is uniform.
        Ollama keeps its configured local model (it has no tier routing).
        """
        backend = self._counted_backend(
            create_backend(replace(self.config, model_tier="tiered")),
            self._call_cap, model_tier="tiered")
        stage = "stability_" + agent.cache_id
        if agent.model:
            self.cross_stage_models[stage] = agent.model
        class OneCall:
            used = False

            def chat(self, *args, **kwargs):
                if self.used:
                    raise CallBudgetExceeded("stability pass is limited to one call")
                self.used = True
                return backend.chat(*args, **kwargs)

        repeat = ReviewerAgent(OneCall(), agent.key, mode=agent.mode,
                               profile=agent.profile, fields=agent.fields,
                               model=agent.model, secondary=agent.secondary,
                               directive=agent.directive)
        pages = outcome["input"]["pages"]
        if not pages or outcome["skipped_chunks"]:
            return outcome  # no complete first run to compare
        with backend.stage(stage, tier_stage="literature_search"):
            second = repeat.review(paper, pre, reading, pages=pages, allow_repair=False)
        if second.get("failed_chunks"):
            # A CLI error is not evidence that the original finding is unstable.
            outcome["failed_chunks"] = outcome.get("failed_chunks", 0) + second["failed_chunks"]
            return outcome
        if second["skipped_chunks"]:
            # Budget/failure is not evidence that a finding is unstable.
            outcome["skipped_chunks"] += second["skipped_chunks"]
            return outcome
        first_rows, second_rows = outcome["rows"], second["rows"]
        kept = [row for row in first_rows if row[1].confidence == "high" or any(
            similar(row[1], other[1]) for other in second_rows)]
        kept.extend(row for row in second_rows if row[1].confidence == "high" and not any(
            similar(row[1], other[1]) for other in first_rows))
        retained = {row[1].observation_id for row in kept}
        matches = {row[1].observation_id: other[1].observation_id
                   for row in second_rows for other in kept if similar(row[1], other[1])}
        trace = outcome.setdefault("trace", {"reviewer": agent.cache_id, "inputs": [], "candidates": []})
        for entry in second.get("trace", {}).get("candidates", []):
            entry["candidate_id"] = entry["candidate_id"].replace(":", ":stability:", 1)
            ids = entry.get("merge", {}).get("representative_ids", entry["validation"]["observation_ids"])
            entry.setdefault("merge", {})["representative_ids"] = [matches.get(i, i) for i in ids]
            trace["candidates"].append(entry)
        for entry in trace["candidates"]:
            ids = entry.get("merge", {}).get("representative_ids", entry["validation"]["observation_ids"])
            entry["stability"] = {"status": "retained" if retained & set(ids) else "not_repeated",
                                  "reason": "reported_in_both_runs_or_high_confidence_single"}
        for source in second.get("trace", {}).get("inputs", []):
            source["chunk"] = "stability:" + str(source["chunk"])
            trace["inputs"].append(source)
        outcome["rows"] = kept
        outcome["llm_calls"] += second["llm_calls"]
        outcome["dedup"].extend(second["dedup"])
        # Preserve source-comparison evidence for high-confidence repeat singles.
        agent.comparisons.update(repeat.comparisons)
        agent.routing.extend(repeat.routing)
        return outcome

    def _rebuttal(self, stage_dir: Path, paper, edited, reviewer_reviews, profile, llm,
                  cross_plan) -> dict:
        """One rebuttal round after the editor. Cached per set of editor
        audit decisions; a partial or failed round is never cached."""
        digest = hashlib.sha256(json.dumps(
            edited["audit"], ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:12]
        cached = stage_dir / ("rebuttal.%s.json" % digest)
        if cached.exists():
            return json.loads(cached.read_text(encoding="utf-8"))
        numbered = EditorialAgent.number(reviewer_reviews)

        def assign(stage, model):
            if cross_plan and model:
                self.cross_stage_models[stage] = model

        result = rebuttal.run(llm, EditorialAgent(llm, profile=profile), paper,
                              edited["audit"], numbered, assign)
        if result["status"] != "partial" and not result["failures"]:
            _write(cached, json.dumps(result, ensure_ascii=False, indent=2))
        return result

    @staticmethod
    def _write_observation_index(run_dir: Path, reviews):
        """Persist every validated observation with its stable id.

        This is what feedback_cli lists and what a human verdict is keyed
        against, so it must be written from the same objects the editor
        just consumed rather than parsed back out of the markdown.
        """
        index = [
            dict(
                observation_id=row.observation_id,
                agent_id=review.agent_id,
                agent=display_name(review.agent_id, review.title),
                **row.as_dict(),
            )
            for review in reviews
            for row in review.observations
        ]
        _write(
            run_dir / "observations.json",
            json.dumps(index, ensure_ascii=False, indent=2),
        )
        return index

    @staticmethod
    def _write_validation_report(run_dir: Path, reviews) -> None:
        """Aggregate rejected observations so repeated model faults are
        diagnosable after the run instead of vanishing into a bare
        '검증 제외 항목: N개' line inside one agent's markdown."""
        failures = [
            failure
            for review in reviews
            for failure in review.metadata.get("validation_failures", [])
        ]
        by_category, by_agent = {}, {}
        for failure in failures:
            category = failure.get("category", "other")
            agent = failure.get("agent_id", "unknown")
            by_category[category] = by_category.get(category, 0) + 1
            by_agent[agent] = by_agent.get(agent, 0) + 1
        _write(run_dir / "validation_report.json", json.dumps({
            "total": len(failures),
            "unrecovered": sum(
                1 for failure in failures if not failure.get("recovered")
            ),
            "by_category": by_category,
            "by_agent": by_agent,
            "failures": failures,
        }, ensure_ascii=False, indent=2))

    def _evaluate(self, run_dir: Path, final_path: Path):
        """Close the evaluation loop: score the finished report, persist the
        metrics, and append the result to the report itself. Previously
        these numbers existed only if someone ran evaluate_cli by hand, so
        nothing reacted to a review citing pages the paper does not have."""
        try:
            result = evaluate_review(final_path, run_dir / "manifest.json")
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            # Never fail a completed review over its own self-assessment.
            return []
        flags = quality_flags(result, self.config.quality_thresholds)
        result["quality_flags"] = flags
        result["needs_human_review"] = bool(flags)
        _write(
            run_dir / "evaluation.json",
            json.dumps(result, ensure_ascii=False, indent=2),
        )
        final_path.write_text(
            final_path.read_text(encoding="utf-8").rstrip()
            + "\n\n# 검토 품질 자기점검\n\n"
            + render_quality_section(result, flags) + "\n",
            encoding="utf-8",
        )
        return flags

    @staticmethod
    def _catalog_digest(path: Path) -> str:
        from .knowledge import KNOWLEDGE_DIR
        from .journal_fit import FIT_VERSION

        if not path.exists():
            return "empty"
        digest = hashlib.sha256(FIT_VERSION.encode("ascii"))
        for source in (path, KNOWLEDGE_DIR / "journal_profiles.json",
                       KNOWLEDGE_DIR / "journal_requirements.json"):
            digest.update(source.read_bytes() if source.exists() else b"empty")
        return digest.hexdigest()[:16]

    def _state(
        self, path: Path, stage: str, mode: str, completed: int, total: int,
        error: str = "", feedback: str = "none", quality_flags=None,
        backend: str = "", model: str = "", prompt_version: str = "",
        field_override=(), skipped_stages=(), cross_full=False, chief=False,
        rebuttal=None,
    ) -> None:
        backend = backend or self.config.backend
        model = model or effective_model(self.config)
        _write(path, json.dumps({
            "status": stage,
            "mode": mode,
            "backend": backend,
            "model": model,
            "prompt_version": prompt_version,
            "field_override": list(field_override),
            "skipped_stages": list(skipped_stages),
            "cross_full": bool(cross_full),
            "chief": bool(chief),
            # The setting (None = the chief's plan decides), not the outcome.
            "rebuttal": rebuttal,
            "orchestrator": self.config.orchestrator,
            **({"graph_rounds": self.config.graph_rounds,
                "graph_max_loops": self.config.graph_max_loops}
               if self.config.orchestrator == "graph" else {}),
            **({"arbiter": False} if self.config.orchestrator == "graph" and not self.config.arbiter else {}),
            "stability_pass": self.config.stability_pass,
            "minor_pass": self.config.minor_pass,
            "minor_pass_llm": self.config.minor_pass_llm,
            "completed_steps": completed,
            "total_steps": total,
            "error": error,
            "feedback_digest": feedback,
            "quality_flags": quality_flags or [],
            "needs_human_review": bool(quality_flags),
            "updated_at": time.time(),
        }, ensure_ascii=False, indent=2))
