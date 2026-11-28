"""Opt-in retrieval facade for an externally prepared RAG release."""
import hashlib
import json
import math
from typing import Any, Protocol

from .postgres_store import PostgresStore
from .retrieval import RetrievedDocument


class QueryEncoder(Protocol):
    def encode_query(self, text: str) -> list[float]: ...


class PostgresRetrieval:
    def __init__(
        self, store: PostgresStore, encoder: QueryEncoder, profile: dict[str, Any],
        top_k: int = 5, min_similarity: float = -1.0, hybrid: bool = False,
    ):
        if not 1 <= top_k <= 100 or not math.isfinite(min_similarity) or not -1 <= min_similarity <= 1:
            raise ValueError("Invalid retrieval bounds")
        dimensions = profile.get("dimensions")
        if type(dimensions) is not int or not 1 <= dimensions <= 16000:
            raise ValueError("Invalid profile dimensions")
        config = json.dumps(profile, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        self.profile_id = hashlib.sha256(config.encode()).hexdigest()
        self.dimensions = dimensions
        self.store = store
        self.encoder = encoder
        self.top_k = top_k
        self.min_similarity = min_similarity
        self.hybrid = hybrid

    def retrieve(self, query: str) -> list[RetrievedDocument]:
        release = self.store.active_release()
        if release.profile_id != self.profile_id or release.dimensions != self.dimensions:
            raise ValueError("Active release incompatible with configured encoder")
        # No database connection is retained during CPU encoding.
        vector = self.encoder.encode_query(query)
        if not self.hybrid:
            return self.store.search(release, self.profile_id, vector, self.top_k, self.min_similarity)
        from .hybrid import fuse

        limit = max(20, self.top_k)
        dense = self.store.search(release, self.profile_id, vector, limit, self.min_similarity)
        lexical = self.store.lexical(release, query, limit)
        return fuse([dense, lexical], self.top_k)


def create_connection_pool(dsn: str) -> Any:
    """Optional psycopg pool, created explicitly by deployment code."""
    if not dsn:
        raise ValueError("Missing RAG database DSN")
    try:
        from psycopg_pool import ConnectionPool
    except ImportError:
        raise RuntimeError("PostgreSQL runtime requires psycopg and psycopg-pool") from None
    pool = ConnectionPool(
        conninfo=dsn, min_size=0, max_size=4, max_waiting=8, timeout=5,
        kwargs={"connect_timeout": 5, "options": "-c statement_timeout=5000 -c default_transaction_read_only=on"},
        open=False,
    )
    pool.open()
    return pool
