"""Token-protected localhost HTTP API for review runs."""

import argparse
import hashlib
import json
import re
import secrets
import shutil
import threading
import time
from datetime import datetime
from dataclasses import replace
from email.parser import BytesParser
from email.policy import default
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .audit import AuditLog
from .config import ReviewConfig
from .feedback import clear, load_feedback, record, render_feedback_section
from .cli_status import backend_status
from .fields import FIELDS, normalize_fields
from .llm import CLI_REQUEST_TIMEOUT_SECONDS
from .observations import render_revisions
from .pipeline import ReviewInProgressError, ReviewPipeline, lock_is_live, recover_interrupted_state
from .result import refresh_reactions
from .security import MAX_UPLOAD_BYTES, SecurityError, validate_pdf_bytes
from .user_messages import (GRAPH_UNAVAILABLE, INVALID_ORCHESTRATOR,
                            friendly_input_error, friendly_run_error)

WEB_ROOT = Path(__file__).resolve().parent / "web"
# Exact allowlist: nothing else under web/ is ever served.
_STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
           "/index.html": ("index.html", "text/html; charset=utf-8"),
           "/app.css": ("app.css", "text/css; charset=utf-8"),
           "/history.js": ("history.js", "text/javascript; charset=utf-8"),
           "/app.js": ("app.js", "text/javascript; charset=utf-8"),
           "/DejaVuSerif-Latin.woff2": ("DejaVuSerif-Latin.woff2", "font/woff2"),
           "/Pretendard-Regular.subset.woff2": ("Pretendard-Regular.subset.woff2", "font/woff2"),
           "/Pretendard-SemiBold.subset.woff2": ("Pretendard-SemiBold.subset.woff2", "font/woff2")}

_ID = r"[0-9a-f]{16}(?:-(?:fast|balanced|precise)-(?:ollama|codex|claude|cross))?"


class ReviewAPIServer(ThreadingHTTPServer):
    def __init__(self, port=0, config=None):
        self.config = config or ReviewConfig()
        self.token = secrets.token_urlsafe(32)
        self.jobs = {}
        self.jobs_lock = threading.Lock()
        super().__init__(("127.0.0.1", port), ReviewAPIHandler)

    def run_dir(self, run_id):
        root = self.config.output_root.resolve()
        if not re.fullmatch(_ID, run_id):
            raise ValueError("Invalid run id")
        parts = run_id.split("-")
        if len(parts) == 1:
            return (root / run_id).resolve()
        path = (root / parts[0] / (parts[1] + "-" + parts[2])).resolve()
        if path.parent.parent != root:
            raise ValueError("Invalid run id")
        return path


class ReviewAPIHandler(BaseHTTPRequestHandler):
    server: ReviewAPIServer

    def log_message(self, format, *args):
        # Do not log paths, tokens, manuscript names, or request bodies.
        pass

    def _reply(self, status, payload=None, content_type="application/json", extra=None):
        body = b"" if payload is None else (
            json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if content_type == "application/json" else payload)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _host_ok(self):
        expected_host = "127.0.0.1:%d" % self.server.server_port
        if self.headers.get("Host") != expected_host:
            self._reply(400, {"error": "Invalid Host"})
            return False
        return True

    def _serve_static(self, path):
        """Serve the bundled web UI. The session token is embedded in the
        page so it never has to be typed; the Host check above blocks DNS
        rebinding, and only same-origin pages can read it."""
        name, content_type = _STATIC[path]
        target = (WEB_ROOT / name).resolve()
        if target.parent != WEB_ROOT.resolve() or not target.is_file():
            self._reply(404, {"error": "Not found"})
            return
        body = target.read_bytes()
        if name == "index.html":
            body = body.replace(b"__SESSION_TOKEN__", self.server.token.encode("ascii"))
        self._reply(200, body, content_type, {
            "Content-Security-Policy": "default-src 'self'; style-src 'self'; "
                                       "script-src 'self'; img-src 'self' data:; "
                                       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            "Referrer-Policy": "no-referrer"})

    def _authorized(self):
        if not self._host_ok():
            return False
        supplied = self.headers.get("Authorization", "")
        if not secrets.compare_digest(supplied, "Bearer " + self.server.token):
            self._reply(401, {"error": "Unauthorized"})
            return False
        return True

    def _route(self):
        path = urlsplit(self.path).path
        if path == "/api/runs":
            return "runs", None
        match = re.fullmatch(r"/api/runs/(%s)(?:/(status|result|export\.md|journals|reactions/(?:[0-9a-f]{12})))?" % _ID, path)
        if not match:
            return None, None
        return match.group(2) or "run", match.group(1)

    def _job(self, run_id):
        with self.server.jobs_lock:
            return dict(self.server.jobs.get(run_id, {}))

    def _read_json(self, max_bytes=16_384):
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise ValueError("Missing Content-Length")
        if size < 0 or size > max_bytes:
            raise ValueError("Invalid body size")
        value = json.loads(self.rfile.read(size).decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("JSON object required")
        return value

    def _read_multipart(self):
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise ValueError("Missing Content-Length")
        if size > MAX_UPLOAD_BYTES + 1_000_000:
            raise OverflowError("Upload too large")
        if size <= 0 or not self.headers.get("Content-Type", "").startswith("multipart/form-data;"):
            raise ValueError("multipart/form-data required")
        header = ("Content-Type: " + self.headers["Content-Type"] + "\r\n"
                  "MIME-Version: 1.0\r\n\r\n").encode("ascii")
        message = BytesParser(policy=default).parsebytes(header + self.rfile.read(size))
        if not message.is_multipart():
            raise ValueError("Invalid multipart body")
        fields = {}
        pdf = None
        source_name = "upload.pdf"
        for part in message.iter_parts():
            name = part.get_param("name", header="content-disposition")
            value = part.get_payload(decode=True)
            if name == "pdf":
                pdf = value
                raw_name = part.get_filename() or "upload.pdf"
                source_name = re.split(r"[\\/]", raw_name)[-1]
                source_name = "".join(ch for ch in source_name if ch >= " " and ch != "\x7f")[:255]
                if source_name in {"", ".", ".."}:
                    source_name = "upload.pdf"
            elif name in {"mode", "backend", "allow_external", "field", "cross_full", "chief",
                          "model_tier", "pdf_parser", "target_journal", "orchestrator"}:
                fields.setdefault(name, []).append(value.decode("utf-8"))
        if pdf is None:
            raise ValueError("PDF part required")
        if len(pdf) > MAX_UPLOAD_BYTES:
            raise OverflowError("PDF too large")
        validate_pdf_bytes(pdf)
        return pdf, fields, source_name

    def do_POST(self):
        if not self._authorized():
            return
        setup_match = re.fullmatch(r"/api/setup/(claude|codex)", urlsplit(self.path).path)
        if setup_match:
            backend = setup_match.group(1)
            try:
                body = self._read_json(max_bytes=1024)
                if body.get("confirmed") is not True:
                    raise ValueError("Confirmation required")
                if backend_status().get(backend):
                    self._reply(200, {"state": "available", "backend": backend})
                    return
                from .cli_setup import start_setup
                started = start_setup(backend)
            except (ValueError, UnicodeError, json.JSONDecodeError):
                self._reply(400, {"error": "Confirmation required"})
                return
            except OSError:
                self._reply(500, {"error": "CLI setup could not be started"})
                return
            self._reply(202, started)
            return
        route, _ = self._route()
        if route != "runs":
            self._reply(404, {"error": "Not found"})
            return
        try:
            pdf, fields, source_name = self._read_multipart()
            mode = fields.get("mode", ["balanced"])[0]
            pdf_parser = fields.get("pdf_parser", ["pypdf"])[0]
            backend = fields.get("backend", ["ollama"])[0]
            allow_external = fields.get("allow_external", ["false"])[0].lower() == "true"
            cross_full = fields.get("cross_full", ["false"])[0].lower() == "true"
            chief = fields.get("chief", ["false"])[0].lower() == "true"
            orchestrator = fields.get("orchestrator", ["pipeline"])[0]
            if orchestrator not in {"pipeline", "graph"}:
                raise ValueError(INVALID_ORCHESTRATOR)
            if orchestrator == "graph":
                from .graph.runtime import available
                if not available():
                    raise ValueError(GRAPH_UNAVAILABLE)
            model_tier = fields.get("model_tier", ["tiered"])[0]
            if model_tier not in {"tiered", "uniform"}:
                raise ValueError("Invalid model_tier")
            if (mode not in {"fast", "balanced", "precise"}
                    or backend not in {"ollama", "codex", "claude", "cross"}
                    or pdf_parser not in {"pypdf", "odl"}):
                raise ValueError("Invalid mode or backend")
            if cross_full and (backend != "cross" or mode != "precise"):
                raise ValueError("cross_full requires backend cross in precise mode")
            if backend in {"codex", "claude", "cross"} and not allow_external:
                raise ValueError("External backends require allow_external=true")
            if backend in {"codex", "claude", "cross"} and not backend_status().get(backend):
                raise ValueError("External backend CLI login is required")
            field = normalize_fields(fields.get("field", []))
            config = replace(self.server.config, backend=backend,
                             target_journal=fields.get("target_journal", [self.server.config.target_journal])[0],
                             pdf_parser=pdf_parser,
                             allow_external=allow_external, review_mode=mode,
                             media_fields=field, cross_full=cross_full, chief=chief,
                             model_tier=model_tier, orchestrator=orchestrator)
            pipeline = ReviewPipeline(config)
        except OverflowError:
            self._reply(413, {"error": "PDF too large"})
            return
        except (ValueError, SecurityError, UnicodeError, json.JSONDecodeError) as exc:
            self._reply(400, {"error": "Invalid request",
                              "message": friendly_input_error(exc)})
            return
        run_id = hashlib.sha256(pdf).hexdigest()[:16] + "-" + mode + "-" + backend
        document_lock = self.server.config.output_root / run_id[:16] / "review.lock"
        if lock_is_live(document_lock):
            self._reply(409, {"error": "이미 검토 중인 원고입니다."})
            return
        if backend in {"codex", "claude", "cross"}:
            consent_hash = hashlib.sha256(
                (run_id + ":" + backend + ":external-transmission-consent").encode("utf-8")
            ).hexdigest()
            AuditLog(self.server.config.output_root / "audit.jsonl").append(
                "external_transmission_consent", run_id,
                {"backend": backend, "consent_hash": consent_hash,
                 **({"providers": ["anthropic", "openai"], "cross_full": cross_full}
                    if backend == "cross" else {})},
            )
        with self.server.jobs_lock:
            if self.server.jobs.get(run_id, {}).get("state") in {"queued", "running"}:
                self._reply(409, {"error": "이미 검토 중인 원고입니다."})
                return
            self.server.jobs[run_id] = {
                "state": "queued", "stage": "queued", "started": time.monotonic(),
                "pipeline": pipeline,
            }

        def work():
            with self.server.jobs_lock:
                self.server.jobs[run_id]["state"] = "running"
                self.server.jobs[run_id]["stage"] = "extracting"
            try:
                pipeline.run_bytes(pdf, source_name)
            except ReviewInProgressError:
                with self.server.jobs_lock:
                    self.server.jobs[run_id]["state"] = "failed"
                    self.server.jobs[run_id]["stage"] = "이미 검토 중인 원고입니다."
            except Exception as exc:
                with self.server.jobs_lock:
                    self.server.jobs[run_id]["state"] = "failed"
                    self.server.jobs[run_id]["stage"] = type(exc).__name__
                    self.server.jobs[run_id]["message"] = friendly_run_error(exc)
            else:
                with self.server.jobs_lock:
                    self.server.jobs[run_id]["state"] = "done"
                    self.server.jobs[run_id]["stage"] = "completed"

        threading.Thread(target=work, daemon=True).start()
        self._reply(202, {"id": run_id, "status_url": "/api/runs/%s/status" % run_id})

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in _STATIC:
            if self._host_ok():
                self._serve_static(path)
            return
        if not self._authorized():
            return
        if path == "/api/backends":
            self._reply(200, backend_status())
            return
        if path == "/api/fields":
            self._reply(200, FIELDS)
            return
        if path == "/api/submission-journals":
            from .knowledge import load_knowledge
            self._reply(200, [{"id": j["journal_id"], "name": j["name"],
                               "source_url": j["source_url"]}
                              for j in load_knowledge("journal_requirements")])
            return
        if path == "/api/history":
            self._reply(200, self._history())
            return
        route, run_id = self._route()
        if route not in {"status", "result", "export.md", "journals"}:
            self._reply(404, {"error": "Not found"})
            return
        run_dir = self.server.run_dir(run_id)
        job = self._job(run_id)
        if route == "status":
            if not job and not run_dir.exists():
                self._reply(404, {"error": "Not found"})
                return
            state = job.get("state", "done" if (run_dir / "result.json").exists() else "failed")
            elapsed = time.monotonic() - job["started"] if job else 0
            run_timeout_s = self.server.config.run_timeout_seconds
            if state == "running" and elapsed > run_timeout_s:
                state = "timed_out"
            run_state_path = run_dir / "run_state.json"
            if not job or job.get("state") not in {"queued", "running"}:
                run_state = recover_interrupted_state(
                    run_state_path, run_dir.parent / "review.lock")
            else:
                run_state = self._read_disk_json(run_state_path, {})
            if run_state.get("status") == "interrupted":
                state = "interrupted"
            persisted = self._read_disk_json(run_dir / "result.json", {})
            meta = persisted.get("meta", {})
            pipeline = job.get("pipeline")
            active_call = getattr(pipeline, "_active_call", None)
            active_call = active_call if active_call and active_call.get("status") == "running" else None
            stage_timeout_s = getattr(getattr(pipeline, "config", None),
                                      "request_timeout", self.server.config.request_timeout)
            if getattr(getattr(pipeline, "config", None), "backend", "") in {
                "codex", "claude", "cross"
            }:
                stage_timeout_s = min(stage_timeout_s, CLI_REQUEST_TIMEOUT_SECONDS)
            stage_elapsed = max(0, time.time() - run_state.get("updated_at", time.time()))
            call_elapsed = 0
            if active_call:
                try:
                    started = datetime.fromisoformat(active_call["started_at"])
                    call_elapsed = max(0, time.time() - started.timestamp())
                except (KeyError, TypeError, ValueError):
                    pass
            self._reply(200, {"state": state, "stage": run_state.get("status", job.get("stage", "")),
                              "message": job.get("message", "") if state == "failed" else "",
                              "llm_calls": getattr(job.get("pipeline"), "llm_calls",
                                                   meta.get("llm_calls", 0)),
                              "elapsed_s": round(elapsed, 3) if job else meta.get("duration_s", 0),
                              "run_timeout_s": run_timeout_s,
                              "stage_elapsed_s": round(stage_elapsed, 1),
                              "stage_timeout_s": stage_timeout_s,
                              "active_call": ({"stage": active_call.get("stage"),
                                               "elapsed_s": round(call_elapsed, 1),
                                               "timeout_s": active_call.get("timeout_s")}
                                              if active_call else None)})
            return
        if job.get("state") in {"queued", "running"}:
            self._reply(409, {"error": "이미 검토 중인 원고입니다."})
            return
        if route == "result":
            result = run_dir / "result.json"
            if not result.exists():
                self._reply(404, {"error": "Not found"})
                return
            payload = refresh_reactions(run_dir)
            self._reply(200, payload)
            return
        if route == "journals":
            # Journal ranking is a standalone artifact, not part of result.json.
            journals = run_dir / "journal_recommendations.md"
            if not journals.exists():
                self._reply(404, {"error": "Not found"})
                return
            self._reply(200, journals.read_bytes(), "text/markdown; charset=utf-8")
            return
        final = run_dir / "final_review.md"
        if not final.exists():
            self._reply(404, {"error": "Not found"})
            return
        markdown = final.read_text(encoding="utf-8")
        marker = "# 근거 기반 수정안\n\n"
        if marker in markdown:
            before, remainder = markdown.split(marker, 1)
            quality_marker = "\n\n# 검토 품질 자기점검\n\n"
            quality_tail = (quality_marker + remainder.split(quality_marker, 1)[1]
                            if quality_marker in remainder else "")
            revisions = self._read_disk_json(run_dir / "revisions.json", [])
            observations = self._read_disk_json(run_dir / "observations.json", [])
            markdown = (before + marker + render_revisions(revisions, load_feedback(run_dir))
                        + "\n\n# 사람 검토 의견\n\n"
                        + render_feedback_section(run_dir, observations, revisions)
                        + quality_tail + "\n")
        self._reply(200, markdown.encode("utf-8"), "text/markdown; charset=utf-8",
                    {"Content-Disposition": 'attachment; filename="review.md"'})

    def _history(self):
        root = self.server.config.output_root.resolve()
        rows = []
        if not root.is_dir():
            return rows
        for document in root.iterdir():
            if not re.fullmatch(r"[0-9a-f]{16}", document.name) or document.is_symlink() or not document.is_dir():
                continue
            for run in document.iterdir():
                if not re.fullmatch(r"(?:fast|balanced|precise)-(?:ollama|codex|claude|cross)", run.name) or run.is_symlink() or not run.is_dir():
                    continue
                try:
                    def read(name):
                        path = run / name
                        if path.is_symlink():
                            return {}
                        value = self._read_disk_json(path, {})
                        return value if isinstance(value, dict) else {}
                    result, state, manifest = read("result.json"), read("run_state.json"), read("manifest.json")
                    if not result and not state:
                        continue
                    meta = result.get("meta") or {}
                    if not isinstance(meta, dict):
                        continue
                    mode, backend = run.name.split("-", 1)
                    observations = result.get("observations", [])
                    stamp = meta.get("finished_at") or meta.get("started_at")
                    if not stamp:
                        stamp_path = run / "run_state.json"
                        if not stamp_path.exists():
                            stamp_path = run / "manifest.json"
                        stamp = datetime.fromtimestamp(stamp_path.stat().st_mtime).astimezone().isoformat()
                    pre = read("pre.json")
                    title = (pre.get("title") or pre.get("paper_title") or
                             meta.get("title") or meta.get("paper_title") or
                             manifest.get("title"))
                    original_name = manifest.get("source_name")
                    if original_name == "upload.pdf":
                        original_name = None
                    status = ("done" if result else
                              "running" if lock_is_live(document / "review.lock") else "interrupted")
                    if state.get("status") == "interrupted":
                        status = "interrupted"
                    rows.append({"id": document.name + "-" + run.name,
                                 "title": title or original_name or "\uc81c\ubaa9 \ubbf8\ud655\uc778",
                                 "source_name": original_name or "",
                                 "date": stamp, "mode": mode, "backend": backend,
                                 "status": status,
                                 "findings": len(observations) if isinstance(observations, list) else 0,
                                 "available": bool(result and (run / "final_review.md").is_file())})
                except (OSError, ValueError, TypeError):
                    continue
        rows.sort(key=lambda row: str(row["date"]), reverse=True)
        return rows

    @staticmethod
    def _read_disk_json(path, default_value):
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default_value

    def do_PUT(self):
        if not self._authorized():
            return
        route, run_id = self._route()
        if not route or not route.startswith("reactions/"):
            self._reply(404, {"error": "Not found"})
            return
        run_dir = self.server.run_dir(run_id)
        if self._job(run_id).get("state") in {"queued", "running"}:
            self._reply(409, {"error": "이미 검토 중인 원고입니다."})
            return
        result_path = run_dir / "result.json"
        if not result_path.exists():
            self._reply(404, {"error": "Not found"})
            return
        item_id = route.split("/", 1)[1]
        result = self._read_disk_json(result_path, {})
        item_type = ("observation" if any(row["id"] == item_id for row in result["observations"])
                     else "revision" if any(row["id"] == item_id for row in result["revisions"])
                     else None)
        if item_type is None:
            self._reply(404, {"error": "Item not found"})
            return
        try:
            body = self._read_json()
            if (not isinstance(body.get("note", ""), str) or
                    (body.get("status") not in {"accepted", "disputed"} and
                     not (body.get("status") is None and body.get("note", "").strip()))):
                raise ValueError("Invalid reaction")
        except (ValueError, UnicodeError, json.JSONDecodeError):
            self._reply(400, {"error": "Invalid reaction"})
            return
        entries = record(run_dir, item_id, body["status"], body.get("note", ""), item_type)
        refresh_reactions(run_dir)
        self._reply(200, {"status": entries[item_id]["status"], "note": entries[item_id]["note"]})

    def do_DELETE(self):
        if not self._authorized():
            return
        route, run_id = self._route()
        if route not in {"run"} and not (route or "").startswith("reactions/"):
            self._reply(404, {"error": "Not found"})
            return
        run_dir = self.server.run_dir(run_id)
        if self._job(run_id).get("state") in {"queued", "running"}:
            self._reply(409, {"error": "이미 검토 중인 원고입니다."})
            return
        if not run_dir.exists():
            self._reply(404, {"error": "Not found"})
            return
        if route == "run":
            if parse_qs(urlsplit(self.path).query).get("confirm") != [run_id]:
                self._reply(400, {"error": "Confirmation required"})
                return
            shutil.rmtree(run_dir)
            AuditLog(self.server.config.output_root / "audit.jsonl").append("run_deleted", run_id)
            with self.server.jobs_lock:
                self.server.jobs.pop(run_id, None)
            self._reply(204)
            return
        item_id = route.split("/", 1)[1]
        result = self._read_disk_json(run_dir / "result.json", {})
        if item_id not in {row["id"] for row in result.get("observations", []) + result.get("revisions", [])}:
            self._reply(404, {"error": "Item not found"})
            return
        clear(run_dir, item_id)
        refresh_reactions(run_dir)
        self._reply(204)


def main():
    parser = argparse.ArgumentParser(description="Local media review API")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    server = ReviewAPIServer(args.port)
    print("Listening on http://127.0.0.1:%d" % server.server_port)
    print("Session token: %s" % server.token)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
