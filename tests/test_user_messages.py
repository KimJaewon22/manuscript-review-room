"""Failures must reach a non-technical user as a plain Korean sentence that says
what to do, never as an exception class name or English validator text."""
import http.client
import json
import threading
import time
from urllib.error import HTTPError

import pytest

from media_review.api_client import ReviewAPIClient
from media_review.api_server import ReviewAPIServer
from media_review.config import ReviewConfig
from media_review.security import SecurityError
from media_review.user_messages import (GENERIC_INPUT, GENERIC_RUN, GRAPH_UNAVAILABLE,
                                        INVALID_ORCHESTRATOR,
                                        friendly_input_error, friendly_run_error)

# Names and English fragments that must never be what the user reads.
_LEAKS = ("Error", "Exception", "Traceback", "Invalid request", "Extracted text")


def _clean(text):
    assert text and not any(leak in text for leak in _LEAKS), text
    assert any("가" <= ch <= "힣" for ch in text), "message must be Korean: " + text


def test_scanned_pdf_failure_names_the_cause_and_the_fix():
    exc = ValueError("Extracted text is too short. The PDF may require local OCR.")
    message = friendly_run_error(exc)
    _clean(message)
    assert "스캔" in message and "드래그" in message


@pytest.mark.parametrize("internal", [
    "Missing PDF header.", "Empty upload.", "PDF exceeds the 100MB upload limit.",
    "External backend CLI login is required", "External backends require allow_external=true",
    "PDF part required",
])
def test_every_known_input_problem_has_a_korean_message(internal):
    _clean(friendly_input_error(SecurityError(internal)))


def test_unknown_failures_get_a_generic_sentence_without_the_exception_name():
    for exc in (RuntimeError("boom"), KeyError("x"), ZeroDivisionError()):
        assert friendly_run_error(exc) == GENERIC_RUN
        _clean(friendly_run_error(exc))
    assert friendly_input_error(ValueError("unexpected")) == GENERIC_INPUT
    _clean(GENERIC_INPUT)


@pytest.fixture
def server(tmp_path, monkeypatch):
    class TextlessPipeline:
        """Fails the way a scanned PDF does."""
        def __init__(self, config):
            self.config = config
            self.llm_calls = 0

        def run_bytes(self, data, source_name):
            raise ValueError("Extracted text is too short. The PDF may require local OCR.")

    monkeypatch.setattr("media_review.api_server.ReviewPipeline", TextlessPipeline)
    srv = ReviewAPIServer(0, ReviewConfig(output_root=tmp_path))
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()
    thread.join(timeout=2)


def _status(srv, run_id):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
    conn.request("GET", "/api/runs/%s/status" % run_id,
                 headers={"Authorization": "Bearer " + srv.token})
    body = json.loads(conn.getresponse().read().decode("utf-8"))
    conn.close()
    return body


def test_non_pdf_upload_is_refused_with_a_korean_message(server):
    client = ReviewAPIClient(server.server_port, server.token)
    with pytest.raises(HTTPError) as caught:
        client.create_run(b"this is plain text, not a pdf")
    assert caught.value.code == 400
    body = json.loads(caught.value.read().decode("utf-8"))
    assert body["error"] == "Invalid request"  # machine-readable part is unchanged
    _clean(body["message"])
    assert "PDF" in body["message"]


@pytest.mark.parametrize("orchestrator,message", [
    ("unsupported", INVALID_ORCHESTRATOR), ("graph", GRAPH_UNAVAILABLE),
])
def test_upload_rejects_unavailable_or_invalid_orchestrator(server, monkeypatch, orchestrator, message):
    monkeypatch.setattr("media_review.graph.runtime.available", lambda: False)
    body = ("--boundary\r\nContent-Disposition: form-data; name=\"orchestrator\"\r\n\r\n"
            "%s\r\n--boundary\r\nContent-Disposition: form-data; name=\"pdf\"; filename=\"test.pdf\""
            "\r\nContent-Type: application/pdf\r\n\r\n%%PDF-1.4\r\n--boundary--\r\n") % orchestrator
    conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    try:
        conn.request("POST", "/api/runs", body=body, headers={
            "Authorization": "Bearer " + server.token,
            "Content-Type": "multipart/form-data; boundary=boundary",
        })
        response = conn.getresponse()
        assert response.status == 400
        assert json.loads(response.read())["message"] == message
    finally:
        conn.close()


def test_failed_run_status_carries_the_message_not_just_the_exception_name(server):
    client = ReviewAPIClient(server.server_port, server.token)
    run_id = client.create_run(b"%PDF-1.4\nno text layer")["id"]
    status = {}
    for _ in range(200):
        status = _status(server, run_id)
        if status["state"] == "failed":
            break
        time.sleep(0.02)
    assert status["state"] == "failed"
    assert status["stage"] == "ValueError"  # kept for debugging
    _clean(status["message"])
    assert "스캔" in status["message"]


def test_message_is_empty_while_a_run_has_not_failed(server, monkeypatch):
    class Quiet:
        def __init__(self, config):
            self.config = config
            self.llm_calls = 0

        def run_bytes(self, data, source_name):
            return None

    monkeypatch.setattr("media_review.api_server.ReviewPipeline", Quiet)
    client = ReviewAPIClient(server.server_port, server.token)
    run_id = client.create_run(b"%PDF-1.4\nok")["id"]
    for _ in range(200):
        status = _status(server, run_id)
        if status["state"] in {"done", "failed"}:
            break
        time.sleep(0.02)
    assert status["message"] == ""


def test_screen_uses_the_server_message_and_hides_exception_names():
    js = (__import__("pathlib").Path(__file__).resolve().parents[1]
          / "media_review" / "web" / "app.js").read_text(encoding="utf-8")
    assert "s.message || fallback" in js
    assert "body.message" in js
    assert '" (" + s.stage + ")"' not in js  # raw exception name is no longer appended
