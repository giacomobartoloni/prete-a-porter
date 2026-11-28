"""Append-only staging for fresh source ingestion; never activates a release."""
import hashlib
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Chunk:
    id: str
    content: str
    metadata: dict


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


class PostgresWriter:
    def __init__(self, connect: Callable[[], Any]):
        self._connect = connect

    def stage(
        self, corpus_id: str, release_id: str, profile: dict,
        dimensions: int, chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]],
    ) -> str:
        if not chunks or len(chunks) != len(vectors) or len({c.id for c in chunks}) != len(chunks):
            raise ValueError("Invalid corpus batch")
        if not 1 <= dimensions <= 16000 or profile.get("dimensions") != dimensions:
            raise ValueError("Invalid profile dimensions")
        config = canonical_json(profile)
        fingerprint = hashlib.sha256(config.encode()).hexdigest()
        records = []
        embeddings = []
        for chunk, vector in zip(chunks, vectors, strict=True):
            if not chunk.id or not chunk.content.strip() or not isinstance(chunk.metadata, dict):
                raise ValueError("Invalid chunk")
            if len(vector) != dimensions or not all(math.isfinite(v) for v in vector):
                raise ValueError("Invalid vector")
            norm = math.hypot(*vector)
            if not math.isfinite(norm) or norm == 0:
                raise ValueError("Invalid vector norm")
            records.append((corpus_id, chunk.id, chunk.content, canonical_json(chunk.metadata)))
            embeddings.append((release_id, corpus_id, chunk.id, dimensions,
                               "[" + ",".join(str(float(v)) for v in vector) + "]"))
        manifest = hashlib.sha256(canonical_json(sorted(records)).encode()).hexdigest()
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(81724001)")
            cur.execute("SELECT manifest_sha256 FROM rag.corpora WHERE id = %s", (corpus_id,))
            existing = cur.fetchone()
            if existing is None:
                cur.execute("INSERT INTO rag.corpora VALUES (%s, %s)", (corpus_id, manifest))
                cur.executemany("INSERT INTO rag.chunks VALUES (%s, %s, %s, %s::jsonb)", records)
            else:
                if existing[0] != manifest:
                    raise ValueError("Corpus manifest mismatch")
                cur.execute("SELECT chunk_id, content, metadata FROM rag.chunks WHERE corpus_id = %s", (corpus_id,))
                actual = sorted((corpus_id, cid, content, canonical_json(metadata))
                                for cid, content, metadata in cur.fetchall())
                if actual != sorted(records):
                    raise ValueError("Stored corpus differs from manifest")
            cur.execute("""
                INSERT INTO rag.embedding_profiles(fingerprint, dimensions, config)
                VALUES (%s, %s, %s::jsonb) ON CONFLICT (fingerprint) DO NOTHING
            """, (fingerprint, dimensions, config))
            cur.execute("""
                INSERT INTO rag.releases(id, corpus_id, profile_id, dimensions)
                VALUES (%s, %s, %s, %s)
            """, (release_id, corpus_id, fingerprint, dimensions))
            cur.executemany("""
                INSERT INTO rag.embeddings VALUES (%s, %s, %s, %s, %s::extensions.vector)
            """, embeddings)
        return fingerprint
