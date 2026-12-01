import hashlib
import http.client
import json
import threading
import time
from pathlib import Path
from urllib.error import HTTPError

import pytest

from media_review.api_client import ReviewAPIClient
from media_review.api_server import ReviewAPIServer
from media_review.config import ReviewConfig
from media_review.models import Paper
from media_review.result import write_result


def test_schema_result_contains_full_hash_quality_and_reactions(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    source = "a" * 64
    paper = Paper(source[:16], "hidden.pdf", 2, source_sha256=source)
    (run / "observations.json").write_text(json.dumps([{
        "observation_id": "b" * 12, "agent_id": "industry",
        "severity": "major", "claim": "claim", "pages": [1],
        "evidence_quote": "quote", "impact": "impact", "action": "action",
        "confidence": "high",
    }]), encoding="utf-8")
    (run / "revisions.json").write_text("[]", encoding="utf-8")
    (run / "validation_report.json").write_text(
        '{"total":1,"by_category":{"quote_page_mismatch":1}}', encoding="utf-8")
    (run / "revision_quality.json").write_text(
        '{"revisions_rejected":2,"rejection_categories":{"revision_no_evidence":2}}',
        encoding="utf-8")
    (run / "field_selection.json").write_text(
        '{"fields":["platform-algorithm"],"source":"dossier"}', encoding="utf-8")
    result = write_result(run, paper, ReviewConfig(library_root=tmp_path / "lib"), 10, 13, 5)
    assert result["schema_version"] == "0.1"
    assert result["meta"]["document_id"] == source
    assert result["meta"]["llm_calls"] == 5
    assert result["meta"]["domains"]["auto"] == ["platform-algorithm"]
    assert result["quality"]["cited_page_ratio"] == 0.5
    assert result["quality"]["revisions_rejected"] == 2
    assert result["quality"]["rejection_categories"]["revision_no_evidence"] == 2
    assert "hidden.pdf" not in (run / "result.json").read_text(encoding="utf-8")


@pytest.fixture
def api(tmp_path, monkeypatch):
    class FakePipeline:
        def __init__(self, config):
            self.config = config
            self.llm_calls = 0

        def run_bytes(self, data, source_name):
            run_id = hashlib.sha256(data).hexdigest()[:16] + "-balanced-ollama"
            run = self.config.output_root / run_id[:16] / "balanced-ollama"
            run.mkdir(parents=True)
            (run / "manifest.json").write_text(
                json.dumps({"source_name": source_name}), encoding="utf-8")
            item_id = "b" * 12
            revision_id = "c" * 12
            result = {
                "schema_version": "0.1",
                "observations": [{"id": item_id, "claim": "claim", "user_reaction": {"status": None, "note": ""}}],
                "revisions": [{"id": revision_id, "target": {"page": 1, "quote": "quote"},
                               "evidence": [{"page": 1, "quote": "quote", "citation": "[p.1]"}],
                               "revision_type": "rewrite", "priority": "important", "reason": "reason",
                               "proposed_text": "proposal", "needs_verification": False,
                               "user_reaction": {"status": None, "note": ""}}],
                "quality": {}, "meta": {},
            }
            (run / "result.json").write_text(json.dumps(result), encoding="utf-8")
            (run / "revisions.json").write_text(json.dumps(result["revisions"]), encoding="utf-8")
            (run / "observations.json").write_text(json.dumps([
                {"observation_id": item_id, "claim": "claim"}]), encoding="utf-8")
            (run / "final_review.md").write_text(
                "# Review\n\n# 근거 기반 수정안\n\nold\n\n# 사람 검토 의견\n\nold"
                "\n\n# 검토 품질 자기점검\n\nquality kept",
                encoding="utf-8")
            return run / "final_review.md"

    monkeypatch.setattr("media_review.api_server.ReviewPipeline", FakePipeline)
    server = ReviewAPIServer(0, ReviewConfig(output_root=tmp_path))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def _error_code(call):
    with pytest.raises(HTTPError) as error:
        call()
    return error.value.code


def test_pdf_parser_form_field_defaults_and_can_select_odl(api):
    client = ReviewAPIClient(api.server_port, api.token)
    default_id = client.create_run(b"%PDF-1.4\ndefault")["id"]
    assert api.jobs[default_id]["pipeline"].config.pdf_parser == "pypdf"
    odl_id = client.create_run(b"%PDF-1.4\nodl", pdf_parser="odl")["id"]
    assert api.jobs[odl_id]["pipeline"].config.pdf_parser == "odl"


def test_upload_original_filename_is_saved_in_run_metadata(api):
    client = ReviewAPIClient(api.server_port, api.token)
    run_id = client.create_run(b"%PDF-1.4\nfilename", filename="folder\\\uc6d0\uace0 \uc81c\ubaa9.pdf")["id"]
    for _ in range(100):
        path = api.config.output_root / run_id[:16] / "balanced-ollama" / "manifest.json"
        if path.exists():
            break
        time.sleep(0.01)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["source_name"] == "\uc6d0\uace0 \uc81c\ubaa9.pdf"


def test_target_journal_form_field_reaches_config(api):
    client = ReviewAPIClient(api.server_port, api.token)
    run_id = client.create_run(b"%PDF-1.4\njournal", target_journal="kja")["id"]
    assert api.jobs[run_id]["pipeline"].config.target_journal == "kja"


def test_api_seven_routes_and_reaction_export(api):
    client = ReviewAPIClient(api.server_port, api.token)
    pdf = b"%PDF-1.4\nsynthetic"
    created = client.create_run(pdf)
    run_id = created["id"]
    assert created["status_url"].endswith("/status")
    for _ in range(100):
        if client.get_status(run_id)["state"] == "done":
            break
        time.sleep(0.01)
    status = client.get_status(run_id)
    assert status["state"] == "done"
    assert status["run_timeout_s"] == 1800 and status["stage_timeout_s"] == 420
    assert status["stage_elapsed_s"] >= 0 and status["active_call"] is None
    assert client.get_result(run_id)["schema_version"] == "0.1"
    item_id = "c" * 12
    assert client.put_reaction(run_id, item_id, "disputed", "reason")["status"] == "disputed"
    assert "(이의)" in client.export_markdown(run_id)
    assert "quality kept" in client.export_markdown(run_id)
    assert client.get_result(run_id)["revisions"][0]["user_reaction"]["status"] == "disputed"
    client.delete_reaction(run_id, item_id)
    assert client.get_result(run_id)["revisions"][0]["user_reaction"]["status"] is None
    client.delete_run(run_id)
    assert _error_code(lambda: client.get_result(run_id)) == 404


def test_api_rejects_wrong_host_token_and_missing_confirmation(api):
    client = ReviewAPIClient(api.server_port, "wrong")
    assert _error_code(lambda: client.get_status("a" * 16)) == 401
    connection = http.client.HTTPConnection("127.0.0.1", api.server_port)
    connection.request("GET", "/api/runs/" + "a" * 16 + "/status",
                       headers={"Host": "evil.example", "Authorization": "Bearer " + api.token})
    response = connection.getresponse()
    assert response.status == 400
    response.read()
    connection.close()
    good = ReviewAPIClient(api.server_port, api.token)
    run_id = good.create_run(b"%PDF-1.4\nsynthetic")["id"]
    for _ in range(100):
        if good.get_status(run_id)["state"] == "done":
            break
        time.sleep(0.01)
    assert _error_code(lambda: good._request("DELETE", "/api/runs/" + run_id)) == 400


def test_api_rejects_codex_without_consent_and_oversize(api, monkeypatch):
    client = ReviewAPIClient(api.server_port, api.token)
    assert _error_code(lambda: client.create_run(
        b"%PDF-1.4\nsynthetic", backend="codex")) == 400
    assert _error_code(lambda: client.create_run(
        b"%PDF-1.4\nclaude", backend="claude")) == 400
    assert not api.jobs
    audit_path = api.config.output_root / "audit.jsonl"
    assert not audit_path.exists()
    monkeypatch.setattr("media_review.api_server.MAX_UPLOAD_BYTES", 8)
    assert _error_code(lambda: client.create_run(b"%PDF-1.4\nlarge")) == 413


def test_api_records_hashed_external_consent_only(api, monkeypatch):
    monkeypatch.setattr("media_review.api_server.backend_status",
                        lambda: {"ollama": True, "claude": True, "codex": False})
    client = ReviewAPIClient(api.server_port, api.token)
    assert client.get_backends() == {"ollama": True, "claude": True, "codex": False}
    pdf = b"%PDF-1.4\nprivate-manuscript"
    run_id = client.create_run(pdf, backend="claude", allow_external=True)["id"]
    for _ in range(100):
        if client.get_status(run_id)["state"] == "done":
            break
        time.sleep(0.01)
    records = [json.loads(line) for line in
               (api.config.output_root / "audit.jsonl").read_text(encoding="utf-8").splitlines()]
    consent = next(row for row in records
                   if row["event"] == "external_transmission_consent")
    assert consent["document_id"] == run_id
    assert consent["details"]["backend"] == "claude"
    assert len(consent["details"]["consent_hash"]) == 64
    assert "private-manuscript" not in json.dumps(consent)


def test_api_requires_authenticated_cli_before_external_run(api, monkeypatch):
    monkeypatch.setattr("media_review.api_server.backend_status",
                        lambda: {"ollama": True, "claude": False, "codex": False})
    client = ReviewAPIClient(api.server_port, api.token)
    assert _error_code(lambda: client.create_run(
        b"%PDF-1.4\nsynthetic", backend="claude", allow_external=True)) == 400
    assert not api.jobs
    assert not (api.config.output_root / "audit.jsonl").exists()


def test_api_rejects_upload_when_document_lock_is_live(api):
    import hashlib
    from media_review.pipeline import _RunLock
    pdf = b"%PDF-1.4\nlocked synthetic"
    doc_id = hashlib.sha256(pdf).hexdigest()[:16]
    lock = api.config.output_root / doc_id / "review.lock"
    with _RunLock(lock):
        with pytest.raises(HTTPError) as error:
            ReviewAPIClient(api.server_port, api.token).create_run(pdf)
    assert error.value.code == 409
    assert '이미 검토 중인 원고입니다.' in error.value.read().decode("utf-8")


def test_status_marks_abandoned_nonterminal_run_interrupted(api):
    run_id = "d" * 16 + "-balanced-ollama"
    run_dir = api.run_dir(run_id)
    run_dir.mkdir(parents=True)
    (run_dir / "run_state.json").write_text(json.dumps({"status": "reader"}), encoding="utf-8")
    status = ReviewAPIClient(api.server_port, api.token).get_status(run_id)
    assert status["state"] == "interrupted"
    assert status["stage"] == "interrupted"
    saved = json.loads((run_dir / "run_state.json").read_text(encoding="utf-8"))
    assert saved["status"] == "interrupted"


def test_reaction_note_without_verdict_persists_and_can_be_deleted(api):
    client = ReviewAPIClient(api.server_port, api.token)
    run_id = client.create_run(b"%PDF-1.4\nsynthetic-note")["id"]
    for _ in range(100):
        if client.get_status(run_id)["state"] == "done":
            break
        time.sleep(0.01)
    item_id = "c" * 12
    client.put_reaction(run_id, item_id, "accepted", "")
    assert client.get_result(run_id)["revisions"][0]["user_reaction"]["status"] == "accepted"
    client.delete_reaction(run_id, item_id)
    assert client.get_result(run_id)["revisions"][0]["user_reaction"]["status"] is None
    client.put_reaction(run_id, item_id, None, "note only")
    reaction = client.get_result(run_id)["revisions"][0]["user_reaction"]
    assert reaction == {"status": None, "note": "note only"}
    assert "note only" in client.export_markdown(run_id)
    client.delete_reaction(run_id, item_id)
    assert client.get_result(run_id)["revisions"][0]["user_reaction"] == {"status": None, "note": ""}
