from media_review.audit import AuditLog


def test_hash_chained_audit_log_detects_tampering(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append("start", "doc1")
    log.append("finish", "doc1", {"agent_count": 10})
    assert log.verify()
    path.write_text(path.read_text(encoding="utf-8").replace("finish", "changed"), encoding="utf-8")
    assert not log.verify()


def test_audit_verification_returns_false_for_malformed_records(tmp_path):
    path = tmp_path / "audit.jsonl"
    path.write_text('{"event": "incomplete"}\nnot-json\n', encoding="utf-8")

    assert not AuditLog(path).verify()


def test_audit_verification_accepts_bom_and_blank_lines(tmp_path):
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append("start", "doc1")
    content = path.read_text(encoding="utf-8")
    path.write_text("\ufeff\n" + content + "\n", encoding="utf-8")

    assert log.verify()
