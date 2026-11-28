"""Read-only pgvector storage; connection factory supplied by the caller."""
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from .retrieval import RetrievedDocument


@dataclass(frozen=True)
class Release:
    id: str
    profile_id: str
    dimensions: int


class PostgresStore:
    """Pin an immutable release before encoding; never mix embedding profiles."""

    def __init__(self, connect: Callable[[], Any]):
        self._connect = connect

    def active_release(self) -> Release:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("""
                SELECT r.id, r.profile_id, r.dimensions
                FROM rag.active_release a JOIN rag.releases r ON r.id = a.release_id
                WHERE a.singleton AND r.validated
            """)
            row = cur.fetchone()
        if row is None:
            raise RuntimeError("No validated active RAG release")
        return Release(*row)

    def search(
        self, release: Release, profile_id: str, vector: Sequence[float],
        top_k: int, min_similarity: float = -1.0,
    ) -> list[RetrievedDocument]:
        if profile_id != release.profile_id:
            raise ValueError("Embedding profile mismatch")
        if not 1 <= top_k <= 100 or not math.isfinite(min_similarity) or not -1 <= min_similarity <= 1:
            raise ValueError("Invalid retrieval bounds")
        if len(vector) != release.dimensions or not all(math.isfinite(v) for v in vector):
            raise ValueError("Invalid query vector")
        norm = math.hypot(*vector)
        if not math.isfinite(norm) or norm == 0:
            raise ValueError("Invalid query vector norm")
        # Bind the vector as text, explicitly cast to the extension type.
        # Materialization prevents mixed-dimension distance evaluation.
        literal = "[" + ",".join(str(float(v)) for v in vector) + "]"
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("""
                WITH selected AS MATERIALIZED (
                    SELECT e.chunk_id, e.corpus_id, e.embedding
                    FROM rag.embeddings e JOIN rag.releases r ON r.id = e.release_id
                    WHERE r.id = %s AND r.profile_id = %s
                      AND r.dimensions = %s AND r.validated
                ), ranked AS (
                    SELECT chunk_id, corpus_id,
                        1 - (embedding OPERATOR(extensions.<=>) %s::extensions.vector) AS score
                    FROM selected
                )
                SELECT c.content, c.metadata, ranked.score, c.chunk_id
                FROM ranked JOIN rag.chunks c USING (corpus_id, chunk_id)
                WHERE ranked.score >= %s
                ORDER BY ranked.score DESC, c.chunk_id COLLATE "C"
                LIMIT %s
            """, (release.id, profile_id, release.dimensions, literal, min_similarity, top_k))
            rows = cur.fetchall()
        return [
            RetrievedDocument(content=content, source=metadata.get("source", "unknown"),
                              score=float(score), metadata=metadata, chunk_id=chunk_id)
            for content, metadata, score, chunk_id in rows if math.isfinite(score)
        ]

    def lexical(self, release: Release, query: str, top_k: int) -> list[RetrievedDocument]:
        if not 1 <= top_k <= 100:
            raise ValueError("Invalid retrieval bounds")
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("""
                WITH q AS (SELECT websearch_to_tsquery('italian', %s) AS terms)
                SELECT c.content, c.metadata,
                       ts_rank_cd(to_tsvector('italian', c.content), q.terms) AS score,
                       c.chunk_id
                FROM rag.chunks c JOIN rag.releases r ON r.corpus_id = c.corpus_id
                CROSS JOIN q
                WHERE r.id = %s AND r.profile_id = %s AND r.validated
                  AND to_tsvector('italian', c.content) @@ q.terms
                ORDER BY score DESC, c.chunk_id COLLATE "C"
                LIMIT %s
            """, (query, release.id, release.profile_id, top_k))
            rows = cur.fetchall()
        return [RetrievedDocument(content=content, source=metadata.get("source", "unknown"),
                                  score=float(score), metadata=metadata, chunk_id=chunk_id)
                for content, metadata, score, chunk_id in rows]
