from __future__ import annotations

import argparse
import json
from pathlib import Path

from credit_review.milvus_store import (
    DEFAULT_COLLECTION,
    DEFAULT_CORPUS_PATH,
    DEFAULT_MILVUS_URI,
    MilvusStoreError,
    build_milvus_index,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Milvus vector index for the credit policy RAG corpus.")
    parser.add_argument("--corpus", default=str(DEFAULT_CORPUS_PATH), help="JSONL corpus path.")
    parser.add_argument("--uri", default=DEFAULT_MILVUS_URI, help="Milvus URI, for example http://localhost:19530.")
    parser.add_argument("--collection", default=DEFAULT_COLLECTION, help="Milvus collection name.")
    parser.add_argument("--no-reset", action="store_true", help="Do not drop the existing collection.")
    args = parser.parse_args()
    try:
        result = build_milvus_index(
            corpus_path=Path(args.corpus),
            uri=args.uri,
            collection_name=args.collection,
            reset=not args.no_reset,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except MilvusStoreError as exc:
        print(json.dumps({
            "status": "error",
            "uri": args.uri,
            "collection": args.collection,
            "message": str(exc),
            "next_steps": [
                "Start Milvus, for example: docker compose -f docker-compose.milvus.yml up -d",
                "Or set MILVUS_URI to a reachable Milvus/Zilliz endpoint.",
                "Then rerun: python scripts/build_milvus_index.py",
            ],
        }, ensure_ascii=False, indent=2))
        raise SystemExit(2)


if __name__ == "__main__":
    main()
