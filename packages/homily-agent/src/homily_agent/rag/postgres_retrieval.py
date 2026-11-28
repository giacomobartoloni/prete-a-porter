"""PostgreSQL retrieval seam; no corpus ingestion or implicit model loading."""
import math
from collections.abc import Callable, Sequence
from typing import Any

from .postgres_store import PostgresStore
from .retrieval import RetrievedDocument


class PostgresRetrieval:
    def __init__(
        self, store: PostgresStore, encode_query: Callable[[str], Sequence[float]],
        profile_id: str, dimensions: int, top_k: int = 5, min_similarity: float = -1.0,
    ):
        if not profile_id or not 1 <= dimensions <= 16000:
            raise ValueError("Invalid embedding profile")
        if not 1 <= top_k <= 100 or not math.isfinite(min_similarity) or not -1 <= min_similarity <= 1:
            raise ValueError("Invalid retrieval bounds")
        self.store = store
        self.encode_query = encode_query
        self.profile_id = profile_id
        self.dimensions = dimensions
        self.top_k = top_k
        self.min_similarity = min_similarity

    def retrieve(self, query: str) -> list[RetrievedDocument]:
        if not query.strip():
            return []
        release = self.store.active_release()
        if release.profile_id != self.profile_id or release.dimensions != self.dimensions:
            raise ValueError("Active release is incompatible with configured encoder")
        vector = self.encode_query(query)
        return self.store.search(release, self.profile_id, vector, self.top_k, self.min_similarity)


def connection_factory(dsn: str) -> Callable[[], Any]:
    """Optional psycopg 3 integration; caller owns driver installation."""
    if not dsn:
        raise ValueError("RAG database DSN is required")

    def connect():
        import psycopg

        return psycopg.connect(
            dsn, connect_timeout=5,
            options="-c statement_timeout=5000 -c lock_timeout=2000 -c default_transaction_read_only=on",
        )

    return connect
