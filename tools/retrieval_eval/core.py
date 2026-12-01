"""Search evaluation with an optional loopback embedder or caller-supplied factory."""
import importlib
import json
import math
import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

from media_review.embeddings import LocalEmbedder

DEFAULT_K = (1, 3, 5, 10)
SMALL_SAMPLE = 20
CHUNK_FETCH_LIMIT = 50  # LiteratureStore.search clamps to 50 chunks.
_DOI_RE = re.compile(r"(10\.\d{4,9}/\S+)", re.IGNORECASE)


# ---------------------------------------------------------------- identity
def _norm_text(text: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]+", "", (text or "").lower())


def normalize_doi(value: str) -> str:
    match = _DOI_RE.search(value or "")
    return match.group(1).lower().rstrip(".,;") if match else ""


def normalize_relevant(value: str) -> str:
    """Key for a ground-truth entry: 'doi:<doi>' or 'title:<title>|<year>'."""
    doi = normalize_doi(value)
    if doi:
        return "doi:" + doi
    title, sep, year = (value or "").rpartition("|")
    if not sep:
        title, year = year, ""
    return "title:%s|%s" % (_norm_text(title), year.strip())


def hit_keys(hit) -> List[str]:
    keys = []
    doi = normalize_doi(getattr(hit, "doi", "") or "")
    if doi:
        keys.append("doi:" + doi)
    year = getattr(hit, "year", None)
    keys.append("title:%s|%s" % (_norm_text(hit.title), year if year else ""))
    return keys


# ----------------------------------------------------------------- metrics
def recall_at_k(ranked: Sequence[str], relevant: Iterable[str], k: int) -> float:
    relevant = set(relevant)
    if not relevant:
        raise ValueError("relevant set is empty")
    return len(relevant.intersection(ranked[:k])) / len(relevant)


def hit_at_k(ranked: Sequence[str], relevant: Iterable[str], k: int) -> float:
    return 1.0 if set(relevant).intersection(ranked[:k]) else 0.0


def first_relevant_rank(ranked: Sequence[str], relevant: Iterable[str]) -> Optional[int]:
    relevant = set(relevant)
    for rank, item in enumerate(ranked, start=1):
        if item in relevant:
            return rank
    return None


def reciprocal_rank(ranked: Sequence[str], relevant: Iterable[str]) -> float:
    rank = first_relevant_rank(ranked, relevant)
    return 1.0 / rank if rank else 0.0


def query_metrics(ranked: Sequence[str], relevant: Iterable[str], ks: Sequence[int]) -> Dict[str, float]:
    relevant = list(relevant)
    out: Dict[str, float] = {}
    for k in ks:
        out["recall@%d" % k] = recall_at_k(ranked, relevant, k)
        out["hit@%d" % k] = hit_at_k(ranked, relevant, k)
    out["mrr"] = reciprocal_rank(ranked, relevant)
    return out


def mean_metrics(per_query: List[Dict[str, float]]) -> Dict[str, float]:
    if not per_query:
        return {}
    return {name: sum(q[name] for q in per_query) / len(per_query) for name in per_query[0]}


def fold_to_documents(hits: Iterable) -> List[str]:
    """Chunk hits -> unique document ids, keeping each document's best rank."""
    seen: List[str] = []
    for hit in hits:
        if hit.document_id not in seen:
            seen.append(hit.document_id)
    return seen


# ----------------------------------------------------------------- queries
def load_queries(path: Path) -> List[Dict[str, object]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list) or not data:
        raise ValueError("queries file must be a non-empty JSON list")
    seen = set()
    for item in data:
        for field in ("id", "query", "relevant"):
            if field not in item:
                raise ValueError("query entry missing '%s': %r" % (field, item))
        if not str(item["query"]).strip():
            raise ValueError("empty query: %s" % item["id"])
        if not item["relevant"]:
            raise ValueError("query has no relevant entries: %s" % item["id"])
        if item["id"] in seen:
            raise ValueError("duplicate query id: %s" % item["id"])
        seen.add(item["id"])
    return data


def query_warnings(queries: Sequence[Dict[str, object]]) -> List[str]:
    warnings = []
    examples = [q["id"] for q in queries if str(q.get("note", "")).startswith("EXAMPLE")]
    if examples:
        warnings.append(
            "EXAMPLE 질의가 실행 대상에 섞여 있습니다(실측정에서 제외하세요): %s"
            % ", ".join(map(str, examples))
        )
    if len(queries) < SMALL_SAMPLE:
        warnings.append(
            "질의 %d개(<%d): 표본이 작아 차이를 주장할 수 없음. 방향만 참고하세요."
            % (len(queries), SMALL_SAMPLE)
        )
    return warnings


def load_embedder(spec: str):
    """Construct a loopback client or load an explicitly named factory."""
    module_name, separator, attr = spec.partition(":")
    if module_name == "ollama":
        return LocalEmbedder(model=attr) if separator else LocalEmbedder()
    if not module_name or not attr:
        raise ValueError("--embedder must look like 'package.module:factory'")
    return getattr(importlib.import_module(module_name), attr)()


class EmbeddingFailure(RuntimeError):
    pass


class _CheckedEmbedder:
    def __init__(self, client, rows):
        self.client = client
        self.model = client.model
        self.dimensions = {row["dimension"] for row in rows}

    def embed(self, texts):
        try:
            vectors = self.client.embed(texts)
            if len(vectors) != len(texts) or any(
                not vector or self.dimensions != {len(vector)}
                or any(not isinstance(value, (float, int)) or not math.isfinite(value)
                       for value in vector)
                for vector in vectors
            ):
                raise ValueError("Invalid embedding vector")
        except (OSError, RuntimeError, ValueError, TypeError, AttributeError, OverflowError) as exc:
            raise EmbeddingFailure("임베딩 서버 연결 또는 응답 오류로 keyword로 물러남") from exc
        return vectors


# --------------------------------------------------------------------- run
def run_evaluation(
    store,
    queries: Sequence[Dict[str, object]],
    mode: str = "keyword",
    ks: Sequence[int] = DEFAULT_K,
    embedder=None,
    library: str = "",
    embedder_info=None,
) -> Dict[str, object]:
    if mode not in ("keyword", "hybrid"):
        raise ValueError("mode must be keyword or hybrid")
    ks = sorted(set(int(k) for k in ks))
    used, reason = mode, ""
    if mode == "hybrid":
        if embedder is None:
            used, reason = "keyword", "임베더가 주입되지 않아 keyword로 물러남"
        elif store.embedding_count(embedder.model) == 0:
            used, reason = "keyword", "모델 '%s'의 임베딩 색인이 없어 keyword로 물러남" % embedder.model
            reason += ". python -m media_review.library_cli index --model %s 실행이 필요합니다." % embedder.model
    rows = store.embedding_rows(embedder.model) if used == "hybrid" else None

    try:
        checked = _CheckedEmbedder(embedder, rows) if rows is not None else None
        results, per_query = _evaluate_queries(store, queries, ks, checked, rows)
    except EmbeddingFailure as exc:
        used, reason = "keyword", str(exc)
        results, per_query = _evaluate_queries(store, queries, ks, None, None)
    return {
        "version": 1, "library": library, "mode_requested": mode, "mode_used": used,
        "fallback_reason": reason, "embedder": embedder_info, "k": ks, "n_queries": len(results),
        "warnings": query_warnings(queries), "summary": mean_metrics(per_query),
        "queries": results,
    }


def _evaluate_queries(store, queries, ks, embedder, rows):
    results, per_query = [], []
    for item in queries:
        relevant = sorted({normalize_relevant(r) for r in item["relevant"]})
        error = ""
        try:
            if embedder is not None:
                hits = store.hybrid_search(item["query"], embedder, limit=CHUNK_FETCH_LIMIT, rows=rows)
            else:
                hits = store.search(item["query"], limit=CHUNK_FETCH_LIMIT)
        except ValueError as exc:  # e.g. query without usable terms
            hits, error = [], str(exc)
        # Fold chunks to documents; label each by the ground-truth key it satisfies.
        docs, ranked = [], []
        for hit in hits:
            if hit.document_id in docs:
                continue
            docs.append(hit.document_id)
            matched = [key for key in hit_keys(hit) if key in relevant]
            ranked.append(matched[0] if matched else "doc:" + hit.document_id)
        metrics = query_metrics(ranked, relevant, ks)
        per_query.append(metrics)
        results.append({
            "id": item["id"], "query": item["query"], "relevant": relevant,
            "ranked_documents": docs,
            "first_relevant_rank": first_relevant_rank(ranked, relevant),
            "metrics": metrics, "error": error,
        })
    return results, per_query


# ----------------------------------------------------------------- compare
def compare_runs(a: Dict[str, object], b: Dict[str, object]) -> Dict[str, object]:
    deltas = {}
    for name in sorted(set(a["summary"]) & set(b["summary"])):
        deltas[name] = {"a": a["summary"][name], "b": b["summary"][name],
                        "delta": b["summary"][name] - a["summary"][name]}
    a_q = {q["id"]: q for q in a["queries"]}
    improved, worsened = [], []
    for q in b["queries"]:
        before = a_q.get(q["id"])
        if before is None:
            continue
        ra, rb = before["first_relevant_rank"], q["first_relevant_rank"]
        key_a = ra if ra else float("inf")
        key_b = rb if rb else float("inf")
        if key_b < key_a:
            improved.append({"id": q["id"], "from": ra, "to": rb})
        elif key_b > key_a:
            worsened.append({"id": q["id"], "from": ra, "to": rb})
    shared = len(set(a_q) & {q["id"] for q in b["queries"]})
    warnings = []
    if shared < SMALL_SAMPLE:
        warnings.append("공통 질의 %d개(<%d): 표본이 작아 차이를 주장할 수 없음." % (shared, SMALL_SAMPLE))
    if a.get("mode_used") != b.get("mode_used"):
        warnings.append("실행 방식이 다릅니다: %s vs %s" % (a.get("mode_used"), b.get("mode_used")))
    a_embedder, b_embedder = a.get("embedder"), b.get("embedder")
    a_model = a_embedder.get("model") if isinstance(a_embedder, dict) else a_embedder
    b_model = b_embedder.get("model") if isinstance(b_embedder, dict) else b_embedder
    if a_model and b_model and a_model != b_model:
        warnings.append("임베더 모델 또는 지정이 다릅니다. %s vs %s" % (a_model, b_model))
    return {"metrics": deltas, "improved": improved, "worsened": worsened,
            "shared_queries": shared, "warnings": warnings}


def format_comparison(result: Dict[str, object]) -> str:
    lines = ["%-12s %8s %8s %8s" % ("metric", "A", "B", "diff")]
    for name, row in result["metrics"].items():
        lines.append("%-12s %8.3f %8.3f %+8.3f" % (name, row["a"], row["b"], row["delta"]))
    for title, key in (("순위 상승", "improved"), ("순위 하락", "worsened")):
        lines.append("\n%s (%d)" % (title, len(result[key])))
        for row in result[key]:
            lines.append("  %s: %s -> %s" % (row["id"], row["from"] or "없음", row["to"] or "없음"))
    for warning in result["warnings"]:
        lines.append("\n경고: " + warning)
    return "\n".join(lines)
