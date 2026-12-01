import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Optional


class AuditLog:
    """Tamper-evident metadata log. Paper text and filenames are never recorded."""

    def __init__(self, path: Path):
        self.path = path.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(
        self, event: str, document_id: str = "", details: Optional[Dict] = None
    ) -> str:
        previous = self._last_hash()
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "document_id": document_id,
            "details": details or {},
            "previous_hash": previous,
        }
        canonical = json.dumps(
            record, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        record_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        record["record_hash"] = record_hash
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False) + "\n")
        return record_hash

    def verify(self) -> bool:
        previous = ""
        if not self.path.exists():
            return True
        try:
            lines = self.path.read_text(encoding="utf-8-sig").splitlines()
            for line in lines:
                if not line.strip():
                    continue
                record = json.loads(line)
                if not isinstance(record, dict):
                    return False
                supplied = record.pop("record_hash", None)
                if not isinstance(supplied, str):
                    return False
                if record.get("previous_hash") != previous:
                    return False
                canonical = json.dumps(
                    record, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                )
                calculated = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                if supplied != calculated:
                    return False
                previous = supplied
        except (OSError, UnicodeError, json.JSONDecodeError):
            return False
        return True

    def _last_hash(self) -> str:
        if not self.path.exists():
            return ""
        lines = [
            line for line in self.path.read_text(encoding="utf-8-sig").splitlines()
            if line.strip()
        ]
        return json.loads(lines[-1])["record_hash"] if lines else ""
