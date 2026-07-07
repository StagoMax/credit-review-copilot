from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Iterable

from pymilvus import DataType, MilvusClient
from pymilvus.exceptions import MilvusException

from .embedding import embed_text, embed_texts, embedding_status, get_embedding_provider, policy_chunk_text
from .reranker import rerank_policies, reranker_status

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CORPUS_PATH = ROOT / "data" / "rag_corpus" / "credit_policy_corpus.jsonl"
DEFAULT_MILVUS_URI = os.getenv("MILVUS_URI", "http://localhost:19530")
DEFAULT_COLLECTION = os.getenv("MILVUS_COLLECTION", "credit_policy_chunks")
DEFAULT_TIMEOUT = float(os.getenv("MILVUS_TIMEOUT_SECONDS", "2"))
STATUS_TTL_SECONDS = float(os.getenv("MILVUS_STATUS_TTL_SECONDS", "10"))

OUTPUT_FIELDS = [
    "policy_id",
    "source_id",
    "source",
    "source_type",
    "source_url",
    "source_file",
    "document_title",
    "title",
    "section_path_json",
    "section_index",
    "chunk_index",
    "sentence_start",
    "sentence_end",
    "text",
    "char_count",
    "content_hash",
    "tags_json",
    "tag_reasons_json",
    "product_scope_json",
    "license_note",
    "embedding_provider",
    "embedding_model",
    "embedding_dim",
]


class MilvusStoreError(RuntimeError):
    pass


_STATUS_CACHE: dict[tuple[str, str], tuple[float, dict]] = {}


def clear_milvus_status_cache() -> None:
    _STATUS_CACHE.clear()


def _stable_int_id(policy_id: str) -> int:
    digest = hashlib.blake2b(policy_id.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "little", signed=False) & 0x7FFF_FFFF_FFFF_FFFF


def _connect(uri: str = DEFAULT_MILVUS_URI, timeout: float = DEFAULT_TIMEOUT) -> MilvusClient:
    if uri.endswith(".db"):
        Path(uri).parent.mkdir(parents=True, exist_ok=True)
    return MilvusClient(uri=uri, timeout=timeout)


def load_corpus(path: Path = DEFAULT_CORPUS_PATH) -> list[dict]:
    rows: list[dict] = []
    if path.exists():
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    rows.append(json.loads(line))
    return rows


def _collection_schema(dimension: int) -> object:
    schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False)
    schema.add_field(field_name="id", datatype=DataType.INT64, is_primary=True)
    schema.add_field(field_name="vector", datatype=DataType.FLOAT_VECTOR, dim=dimension)
    schema.add_field(field_name="policy_id", datatype=DataType.VARCHAR, max_length=128)
    schema.add_field(field_name="source_id", datatype=DataType.VARCHAR, max_length=128)
    schema.add_field(field_name="source", datatype=DataType.VARCHAR, max_length=512)
    schema.add_field(field_name="source_type", datatype=DataType.VARCHAR, max_length=128)
    schema.add_field(field_name="source_url", datatype=DataType.VARCHAR, max_length=1024)
    schema.add_field(field_name="source_file", datatype=DataType.VARCHAR, max_length=1024)
    schema.add_field(field_name="document_title", datatype=DataType.VARCHAR, max_length=512)
    schema.add_field(field_name="title", datatype=DataType.VARCHAR, max_length=512)
    schema.add_field(field_name="section_path_json", datatype=DataType.VARCHAR, max_length=1024)
    schema.add_field(field_name="section_index", datatype=DataType.INT64)
    schema.add_field(field_name="chunk_index", datatype=DataType.INT64)
    schema.add_field(field_name="sentence_start", datatype=DataType.INT64)
    schema.add_field(field_name="sentence_end", datatype=DataType.INT64)
    schema.add_field(field_name="text", datatype=DataType.VARCHAR, max_length=2048)
    schema.add_field(field_name="char_count", datatype=DataType.INT64)
    schema.add_field(field_name="content_hash", datatype=DataType.VARCHAR, max_length=128)
    schema.add_field(field_name="tags_json", datatype=DataType.VARCHAR, max_length=1024)
    schema.add_field(field_name="tag_reasons_json", datatype=DataType.VARCHAR, max_length=2048)
    schema.add_field(field_name="product_scope_json", datatype=DataType.VARCHAR, max_length=1024)
    schema.add_field(field_name="license_note", datatype=DataType.VARCHAR, max_length=1024)
    schema.add_field(field_name="embedding_provider", datatype=DataType.VARCHAR, max_length=128)
    schema.add_field(field_name="embedding_model", datatype=DataType.VARCHAR, max_length=256)
    schema.add_field(field_name="embedding_dim", datatype=DataType.INT64)
    return schema


def _index_params() -> object:
    index_params = MilvusClient.prepare_index_params()
    index_params.add_index(
        field_name="vector",
        index_type=os.getenv("MILVUS_INDEX_TYPE", "AUTOINDEX"),
        metric_type="COSINE",
    )
    return index_params


def ensure_collection(
    *,
    client: MilvusClient,
    collection_name: str = DEFAULT_COLLECTION,
    dimension: int,
    reset: bool = False,
) -> None:
    if reset and client.has_collection(collection_name):
        client.drop_collection(collection_name)
    if client.has_collection(collection_name):
        return
    client.create_collection(
        collection_name=collection_name,
        schema=_collection_schema(dimension),
        index_params=_index_params(),
    )


def _to_milvus_row(policy: dict, vector: list[float], status: dict) -> dict:
    return {
        "id": _stable_int_id(policy["policy_id"]),
        "vector": vector,
        "policy_id": policy["policy_id"],
        "source_id": policy.get("source_id", ""),
        "source": policy.get("source", ""),
        "source_type": policy.get("source_type", ""),
        "source_url": policy.get("source_url", ""),
        "source_file": policy.get("source_file", ""),
        "document_title": policy.get("document_title", ""),
        "title": policy.get("title", ""),
        "section_path_json": json.dumps(policy.get("section_path", []), ensure_ascii=False),
        "section_index": int(policy.get("section_index", 0)),
        "chunk_index": int(policy.get("chunk_index", 0)),
        "sentence_start": int(policy.get("sentence_start", 0)),
        "sentence_end": int(policy.get("sentence_end", 0)),
        "text": policy.get("text", ""),
        "char_count": int(policy.get("char_count", len(policy.get("text", "")))),
        "content_hash": policy.get("content_hash", ""),
        "tags_json": json.dumps(policy.get("tags", []), ensure_ascii=False),
        "tag_reasons_json": json.dumps(policy.get("tag_reasons", {}), ensure_ascii=False),
        "product_scope_json": json.dumps(policy.get("product_scope", []), ensure_ascii=False),
        "license_note": policy.get("license_note", ""),
        "embedding_provider": status["provider"],
        "embedding_model": status["model"],
        "embedding_dim": int(status["dimension"]),
    }


def _batches(rows: list[dict], batch_size: int) -> Iterable[list[dict]]:
    for idx in range(0, len(rows), batch_size):
        yield rows[idx : idx + batch_size]


def build_milvus_index(
    *,
    corpus_path: Path = DEFAULT_CORPUS_PATH,
    uri: str = DEFAULT_MILVUS_URI,
    collection_name: str = DEFAULT_COLLECTION,
    reset: bool = True,
    batch_size: int = 128,
) -> dict:
    corpus = load_corpus(corpus_path)
    if not corpus:
        raise MilvusStoreError(f"empty RAG corpus: {corpus_path}")
    try:
        provider = get_embedding_provider()
        status = embedding_status()
        client = _connect(uri)
        ensure_collection(client=client, collection_name=collection_name, dimension=provider.dimension, reset=reset)
        for policy_batch in _batches(corpus, batch_size):
            vectors = embed_texts([policy_chunk_text(policy) for policy in policy_batch])
            rows = [_to_milvus_row(policy, vector, status) for policy, vector in zip(policy_batch, vectors)]
            client.insert(collection_name=collection_name, data=rows)
        client.flush(collection_name)
        stats = client.get_collection_stats(collection_name)
        client.close()
        clear_milvus_status_cache()
        return {
            "status": "ok",
            "uri": uri,
            "collection": collection_name,
            "embedding": status,
            "corpus_chunks": len(corpus),
            "row_count": int(stats.get("row_count", len(corpus))),
        }
    except Exception as exc:  # pragma: no cover - integration boundary
        raise MilvusStoreError(str(exc)) from exc


def _decode_policy(entity: dict, score: float | None = None) -> dict:
    policy = {
        "policy_id": entity.get("policy_id", ""),
        "source_id": entity.get("source_id", ""),
        "source": entity.get("source", ""),
        "source_type": entity.get("source_type", ""),
        "source_url": entity.get("source_url", ""),
        "source_file": entity.get("source_file", ""),
        "document_title": entity.get("document_title", ""),
        "title": entity.get("title", ""),
        "section_path": json.loads(entity.get("section_path_json") or "[]"),
        "section_index": entity.get("section_index", 0),
        "chunk_index": entity.get("chunk_index", 0),
        "sentence_start": entity.get("sentence_start", 0),
        "sentence_end": entity.get("sentence_end", 0),
        "text": entity.get("text", ""),
        "char_count": entity.get("char_count", 0),
        "content_hash": entity.get("content_hash", ""),
        "tags": json.loads(entity.get("tags_json") or "[]"),
        "tag_reasons": json.loads(entity.get("tag_reasons_json") or "{}"),
        "product_scope": json.loads(entity.get("product_scope_json") or "[]"),
        "license_note": entity.get("license_note", ""),
        "embedding_provider": entity.get("embedding_provider", ""),
        "embedding_model": entity.get("embedding_model", ""),
        "embedding_dim": entity.get("embedding_dim", 0),
    }
    if score is not None:
        policy["_score"] = score
    return policy


def _terms(query: str) -> set[str]:
    return set(re.findall(r"[A-Za-z_]+|[\u4e00-\u9fff]{2,}", query.lower()))


def _rerank(policies: list[dict], tags: list[str], query: str) -> list[dict]:
    tag_set = set(tags)
    query_terms = _terms(query)
    scored: list[tuple[float, dict]] = []
    for idx, policy in enumerate(policies):
        score = float(policy.get("_score", 0.0))
        policy_tags = set(policy.get("tags", []))
        score += len(tag_set & policy_tags) * 0.12
        haystack = " ".join([
            str(policy.get("policy_id", "")),
            str(policy.get("source_id", "")),
            str(policy.get("source", "")),
            str(policy.get("title", "")),
            str(policy.get("text", "")),
            " ".join(policy.get("tags", [])),
        ]).lower()
        score += sum(0.04 for term in query_terms if term and term in haystack)
        policy["_hybrid_score"] = score
        scored.append((score - idx * 0.0001, policy))
    return [policy for _, policy in sorted(scored, key=lambda item: item[0], reverse=True)]


def search_milvus(
    *,
    query: str,
    tags: list[str] | None = None,
    limit: int = 8,
    uri: str = DEFAULT_MILVUS_URI,
    collection_name: str = DEFAULT_COLLECTION,
    candidate_limit: int = 40,
    apply_neural_reranker: bool = True,
) -> list[dict]:
    tags = tags or []
    try:
        client = _connect(uri)
        if not client.has_collection(collection_name):
            client.close()
            raise MilvusStoreError(f"Milvus collection not found: {collection_name}")
        client.load_collection(collection_name)
        vector_query = query + "\n" + " ".join(tags)
        raw = client.search(
            collection_name=collection_name,
            data=[embed_text(vector_query)],
            limit=max(limit, candidate_limit),
            output_fields=OUTPUT_FIELDS,
            search_params={"metric_type": "COSINE"},
        )
        client.close()
    except Exception as exc:  # pragma: no cover - integration boundary
        if isinstance(exc, MilvusStoreError):
            raise
        if isinstance(exc, MilvusException):
            raise MilvusStoreError(str(exc)) from exc
        raise MilvusStoreError(str(exc)) from exc
    policies = []
    for hit in raw[0] if raw else []:
        entity = hit.get("entity", {})
        score = hit.get("distance")
        policies.append(_decode_policy(entity, score=score))
    hybrid_ranked = _rerank(policies, tags, query)
    if not apply_neural_reranker:
        return hybrid_ranked[:limit]
    reranked = rerank_policies(query, hybrid_ranked[:candidate_limit])
    return reranked[:limit]


def milvus_status(
    uri: str = DEFAULT_MILVUS_URI,
    collection_name: str = DEFAULT_COLLECTION,
    *,
    force_refresh: bool = False,
) -> dict:
    cache_key = (uri, collection_name)
    cached = _STATUS_CACHE.get(cache_key)
    now = time.time()
    if cached and not force_refresh and now - cached[0] < STATUS_TTL_SECONDS:
        return dict(cached[1])
    try:
        client = _connect(uri)
        collections = client.list_collections()
        exists = collection_name in collections
        stats = client.get_collection_stats(collection_name) if exists else {}
        client.close()
        status = {
            "enabled": True,
            "connected": True,
            "uri": uri,
            "collection": collection_name,
            "collection_exists": exists,
            "row_count": int(stats.get("row_count", 0)) if exists else 0,
            "embedding": embedding_status(),
            "reranker": reranker_status(),
            "message": "Milvus is connected.",
        }
    except Exception as exc:  # pragma: no cover - integration boundary
        status = {
            "enabled": True,
            "connected": False,
            "uri": uri,
            "collection": collection_name,
            "collection_exists": False,
            "row_count": 0,
            "embedding": embedding_status(),
            "reranker": reranker_status(),
            "message": str(exc),
        }
    _STATUS_CACHE[cache_key] = (now, status)
    return dict(status)
