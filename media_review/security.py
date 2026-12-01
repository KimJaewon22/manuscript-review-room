import ipaddress
import socket
from pathlib import Path
from urllib.parse import urlparse


class SecurityError(ValueError):
    pass


def validate_local_host(host: str) -> str:
    parsed = urlparse(host)
    if parsed.scheme != "http" or not parsed.hostname:
        raise SecurityError("Ollama host must be a local http:// address.")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(parsed.hostname, parsed.port)}
    except socket.gaierror as exc:
        raise SecurityError("Cannot resolve Ollama host.") from exc
    if not addresses or any(not ipaddress.ip_address(addr).is_loopback for addr in addresses):
        raise SecurityError("External model hosts are forbidden; use localhost/127.0.0.1.")
    return host.rstrip("/")


def validate_model(model: str) -> str:
    lowered = model.lower()
    if "cloud" in lowered or not model.strip():
        raise SecurityError("Cloud or empty model names are forbidden.")
    return model


def validate_input(path_value: str) -> Path:
    parsed = urlparse(path_value)
    if parsed.scheme and len(parsed.scheme) > 1:
        raise SecurityError("Remote document URLs are forbidden.")
    path = Path(path_value).expanduser().resolve()
    if not path.is_file():
        raise SecurityError("Input file does not exist: %s" % path)
    if path.suffix.lower() != ".pdf":
        raise SecurityError("Only local PDF files are accepted.")
    return path


MAX_UPLOAD_BYTES = 100 * 1024 * 1024


def validate_pdf_bytes(data: bytes) -> bytes:
    if not data:
        raise SecurityError("Empty upload.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise SecurityError("PDF exceeds the 100MB upload limit.")
    if not data.startswith(b"%PDF-"):
        raise SecurityError("Missing PDF header.")
    return data


def safe_run_dir(root: Path, document_id: str) -> Path:
    root = root.resolve()
    target = (root / document_id).resolve()
    if root != target.parent:
        raise SecurityError("Unsafe output path.")
    target.mkdir(parents=True, exist_ok=True)
    return target

