"""Seven small standard-library helpers for the local review API."""

import json
import secrets
from urllib.parse import quote
from urllib.request import Request, urlopen


class ReviewAPIClient:
    def __init__(self, port: int, token: str):
        self.base = "http://127.0.0.1:%d" % port
        self.token = token

    def _request(self, method, path, data=None, content_type=None):
        headers = {"Authorization": "Bearer " + self.token}
        if content_type:
            headers["Content-Type"] = content_type
        request = Request(self.base + path, data=data, headers=headers, method=method)
        with urlopen(request, timeout=30) as response:
            body = response.read()
            if response.status == 204:
                return None
            if response.headers.get_content_type() == "application/json":
                return json.loads(body.decode("utf-8"))
            if response.headers.get_content_type() == "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
                return body
            return body.decode("utf-8")

    def create_run(
        self, pdf: bytes, mode="balanced", backend="ollama", allow_external=False,
        fields=(), cross_full=False, chief=False, model_tier="tiered", pdf_parser="pypdf",
        target_journal=None, filename="upload.pdf",
    ):
        boundary = secrets.token_hex(16)
        parts = []
        def add(name, value, filename=None):
            disposition = 'form-data; name="%s"' % name
            if filename:
                try:
                    filename.encode("ascii")
                except UnicodeEncodeError:
                    disposition += "; filename*=utf-8''%s" % quote(filename, safe="")
                else:
                    disposition += '; filename="%s"' % filename.replace('"', "")
            head = ('--%s\r\nContent-Disposition: %s\r\n' % (boundary, disposition))
            if filename:
                head += 'Content-Type: application/pdf\r\n'
            parts.append(head.encode("ascii") + b"\r\n" + value + b"\r\n")
        safe_filename = str(filename or "upload.pdf").replace("\\", "/").rsplit("/", 1)[-1]
        if not safe_filename or any(ord(char) < 32 for char in safe_filename):
            safe_filename = "upload.pdf"
        add("pdf", pdf, safe_filename[:255])
        for name, value in (("mode", mode), ("backend", backend),
                            ("allow_external", str(allow_external).lower()),
                            ("cross_full", str(cross_full).lower()),
                            ("chief", str(chief).lower()),
                            ("model_tier", model_tier), ("pdf_parser", pdf_parser)):
            add(name, value.encode("utf-8"))
        for field in fields:
            add("field", field.encode("utf-8"))
        if target_journal:
            add("target_journal", target_journal.encode("utf-8"))
        body = b"".join(parts) + ("--%s--\r\n" % boundary).encode("ascii")
        return self._request("POST", "/api/runs", body,
                             "multipart/form-data; boundary=" + boundary)

    def get_backends(self):
        return self._request("GET", "/api/backends")

    def get_status(self, run_id):
        return self._request("GET", "/api/runs/%s/status" % quote(run_id, safe=""))

    def get_result(self, run_id):
        return self._request("GET", "/api/runs/%s/result" % quote(run_id, safe=""))

    def put_reaction(self, run_id, item_id, status, note=""):
        return self._request("PUT", "/api/runs/%s/reactions/%s" % (
            quote(run_id, safe=""), quote(item_id, safe="")),
            json.dumps({"status": status, "note": note}).encode("utf-8"),
            "application/json")

    def delete_reaction(self, run_id, item_id):
        return self._request("DELETE", "/api/runs/%s/reactions/%s" % (
            quote(run_id, safe=""), quote(item_id, safe="")))

    def delete_run(self, run_id):
        safe_id = quote(run_id, safe="")
        return self._request("DELETE", "/api/runs/%s?confirm=%s" % (safe_id, safe_id))

    def export_markdown(self, run_id):
        return self._request("GET", "/api/runs/%s/export.md" % quote(run_id, safe=""))

