import http.client
import json
import re
import socket
import threading
from pathlib import Path

import pytest

from media_review.api_server import ReviewAPIServer, WEB_ROOT
from media_review.config import ReviewConfig


@pytest.fixture
def server(tmp_path):
    server = ReviewAPIServer(0, ReviewConfig(output_root=tmp_path))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def _get(server, path, host=None, auth=False):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
    headers = {"Host": host or "127.0.0.1:%d" % server.server_port}
    if auth:
        headers["Authorization"] = "Bearer " + server.token
    connection.request("GET", path, headers=headers)
    response = connection.getresponse()
    body = response.read()
    connection.close()
    return response, body


def _post_json(server, path, payload, auth=True):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
    body = json.dumps(payload).encode("utf-8")
    headers = {"Host": "127.0.0.1:%d" % server.server_port,
               "Content-Type": "application/json", "Content-Length": str(len(body))}
    if auth:
        headers["Authorization"] = "Bearer " + server.token
    connection.request("POST", path, body=body, headers=headers)
    response = connection.getresponse()
    data = response.read()
    connection.close()
    return response, data


def test_index_serves_page_with_session_token(server):
    response, body = _get(server, "/")
    assert response.status == 200
    assert response.getheader("Content-Type").startswith("text/html")
    assert "default-src 'self'" in response.getheader("Content-Security-Policy")
    text = body.decode("utf-8")
    assert server.token in text and "__SESSION_TOKEN__" not in text
    assert _get(server, "/index.html")[0].status == 200


def test_css_and_js_are_served_without_token_in_source(server):
    for path, kind in (("/app.css", "text/css"), ("/app.js", "text/javascript")):
        response, body = _get(server, path)
        assert response.status == 200
        assert response.getheader("Content-Type").startswith(kind)
        assert server.token.encode() not in body


def test_static_requires_loopback_host(server):
    response, body = _get(server, "/", host="evil.example")
    assert response.status == 400
    assert server.token.encode() not in body


def test_only_allowlisted_static_paths_are_served(server, tmp_path):
    (WEB_ROOT.parent / "secret_probe.txt").write_text("nope", encoding="utf-8")
    try:
        for path in ("/secret_probe.txt", "/../api_server.py", "/..%2fapi_server.py",
                     "/%2e%2e/api_server.py", "/web/../api_server.py", "/app.css/../../api_server.py",
                     "/static/app.js", "//etc/passwd", "/app.js%00.png", "/ui.py"):
            response, body = _get(server, path)
            assert response.status in (400, 401, 404), path
            assert b"class ReviewAPIServer" not in body and b"nope" not in body
    finally:
        (WEB_ROOT.parent / "secret_probe.txt").unlink()


def test_raw_traversal_request_line_is_not_served(server):
    with socket.create_connection(("127.0.0.1", server.server_port), timeout=3) as sock:
        sock.sendall(("GET /../../../../windows/win.ini HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n"
                      "Connection: close\r\n\r\n" % server.server_port).encode("ascii"))
        data = b""
        while chunk := sock.recv(4096):
            data += chunk
    assert data.startswith(b"HTTP/1.0 401") or data.startswith(b"HTTP/1.0 404") or b" 40" in data[:20]
    assert b"[fonts]" not in data.lower()


def test_api_still_requires_token_and_serves_fields(server):
    assert _get(server, "/api/backends")[0].status == 401
    response, body = _get(server, "/api/fields", auth=True)
    assert response.status == 200 and b"platform-algorithm" in body


def test_cli_setup_endpoint_requires_confirmation_and_opens_mocked_console(server, monkeypatch):
    from media_review import api_server
    launched = []
    monkeypatch.setattr(api_server, "backend_status", lambda: {"claude": False})
    monkeypatch.setattr("media_review.cli_setup.start_setup",
                        lambda backend: launched.append(backend) or {"state": "started"})
    missing_confirmation, _ = _post_json(server, "/api/setup/claude", {})
    assert missing_confirmation.status == 400 and not launched
    response, payload = _post_json(server, "/api/setup/claude", {"confirmed": True})
    assert response.status == 202 and json.loads(payload) == {"state": "started"}
    assert launched == ["claude"]


def test_setup_routes_are_loopback_host_and_token_protected(server):
    response, _ = _post_json(server, "/api/setup/codex", {"confirmed": True}, auth=False)
    assert response.status == 401
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
    body = json.dumps({"confirmed": True})
    connection.request("POST", "/api/setup/codex", body=body, headers={
        "Host": "attacker.invalid", "Authorization": "Bearer " + server.token,
        "Content-Type": "application/json"})
    blocked = connection.getresponse()
    blocked.read(); connection.close()
    assert blocked.status == 400


def test_first_screen_has_one_click_setup_and_collapsed_checklist():
    html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
    script = (WEB_ROOT / "app.js").read_text(encoding="utf-8")
    assert 'id="login-claude"' in html and 'id="login-codex"' in html
    assert '<details class="troubleshoot">' in html
    assert 'POST", "/api/setup/"' in script
    assert "setInterval(pollBackendStatus, 3000)" in script
    assert "window.confirm(" in script


def test_web_bundle_has_no_external_references():
    pattern = re.compile(r"(?:src|href)=[\"']?https?://|@import|url\(\s*[\"']?https?://|fetch\(\s*[\"']https?://")
    for name in ("index.html", "app.css", "app.js"):
        text = (WEB_ROOT / name).read_text(encoding="utf-8")
        assert not pattern.search(text), name


def test_journals_route_serves_recommendation_markdown(server):
    run = server.config.output_root / ("a" * 16) / "fast-claude"
    run.mkdir(parents=True)
    (run / "journal_recommendations.md").write_text("# 저널 적합도 후보\n\n## 1. 예시", encoding="utf-8")
    run_id = "a" * 16 + "-fast-claude"
    response, body = _get(server, "/api/runs/%s/journals" % run_id, auth=True)
    assert response.status == 200 and "저널 적합도".encode() in body
    assert response.getheader("Content-Type").startswith("text/markdown")
    assert _get(server, "/api/runs/%s/journals" % run_id)[0].status == 401
    (run / "journal_recommendations.md").unlink()
    assert _get(server, "/api/runs/%s/journals" % run_id, auth=True)[0].status == 404


def test_pdf_parser_is_opt_in_and_sent_with_upload():
    html = (WEB_ROOT / "index.html").read_text(encoding="utf-8")
    script = (WEB_ROOT / "app.js").read_text(encoding="utf-8")
    assert 'id="pdf-parser-odl"' in html
    assert "표가 복잡하거나 2단으로 편집된 논문: 정밀 PDF 읽기 (느림, Java 설치 필요)" in html
    assert '$("pdf-parser-odl").checked ? "odl" : "pypdf"' in script
    assert 'fd.append("pdf_parser"' in script
    assert 'id="progress-timing"' in html
    assert "전체 제한 30분" in script


def test_status_polling_continues_until_both_clis_ready():
    js = (Path(__file__).resolve().parents[1] / "media_review" / "web" / "app.js").read_text(encoding="utf-8")
    assert "status.claude && status.codex && state.setupPoll" in js
    assert "setInterval(pollBackendStatus, 3000)" in js
