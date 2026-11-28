"""Rank fusion without mixing incomparable similarity scales."""
from dataclasses import replace

from .retrieval import RetrievedDocument


def fuse(channels: list[list[RetrievedDocument]], top_k: int, k: int = 60) -> list[RetrievedDocument]:
    if not 1 <= top_k <= 100 or k < 1:
        raise ValueError("Invalid fusion bounds")
    scores: dict[str, float] = {}
    documents: dict[str, RetrievedDocument] = {}
    for channel in channels:
        seen: set[str] = set()
        for rank, doc in enumerate(channel, 1):
            if not doc.chunk_id or doc.chunk_id in seen:
                continue
            seen.add(doc.chunk_id)
            documents.setdefault(doc.chunk_id, doc)
            scores[doc.chunk_id] = scores.get(doc.chunk_id, 0.0) + 1 / (k + rank)
    ordered = sorted(scores, key=lambda cid: (-scores[cid], cid))
    return [replace(documents[cid], score=scores[cid]) for cid in ordered[:top_k]]
