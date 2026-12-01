import json
from typing import Dict, List
from urllib.error import URLError
from urllib.request import Request, urlopen

from .security import validate_local_host, validate_model


class LocalEmbedder:
    """Batch embedding client restricted to a loopback Ollama server."""

    def __init__(
        self,
        model: str = "bge-m3",
        host: str = "http://127.0.0.1:11434",
    ):
        self.model = validate_model(model)
        self.host = validate_local_host(host)

    def embed(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        payload = json.dumps(
            {"model": self.model, "input": texts, "truncate": True},
            ensure_ascii=False,
        ).encode("utf-8")
        request = Request(
            self.host + "/api/embed",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=600) as response:
                result: Dict[str, object] = json.loads(
                    response.read().decode("utf-8")
                )
        except URLError as exc:
            raise RuntimeError("Local Ollama embedding request failed: %s" % exc) from exc
        embeddings = result.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise RuntimeError("Ollama returned an invalid embedding response.")
        return embeddings
