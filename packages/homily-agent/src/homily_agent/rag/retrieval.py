"""
Document retrieval and local corpus storage.
"""

import logging
import math
import os
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

logger = logging.getLogger(__name__)

try:
    import chromadb
    from chromadb.config import Settings
    from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2
except ImportError:
    chromadb = None
    Settings = None
    ONNXMiniLM_L6_V2 = None


@dataclass
class RetrievedDocument:
    """
    A document retrieved from the knowledge base.

    Attributes:
        content: The text content of the document
        source: Source of the document (file name or source name)
        score: Cosine similarity for semantic results; None for deterministic matches
        metadata: Additional metadata about the document
        chunk_id: Stable stored ID when available
    """
    content: str
    source: str
    score: float | None
    metadata: dict
    chunk_id: str | None = None


@dataclass(frozen=True)
class MetadataFilter:
    """One validated, backend-neutral scalar metadata predicate."""

    field: str
    operator: Literal["eq", "lte", "gte"]
    value: str | int | float | bool

    def __post_init__(self) -> None:
        if (
            not isinstance(self.field, str)
            or not self.field
            or self.field != self.field.strip()
            or self.field.startswith("$")
        ):
            raise ValueError("Invalid metadata field")
        if self.operator not in ("eq", "lte", "gte"):
            raise ValueError("Unsupported metadata operator")
        if type(self.value) not in (str, int, float, bool):
            raise ValueError("Metadata filter requires a scalar value")
        if isinstance(self.value, float) and not math.isfinite(self.value):
            raise ValueError("Metadata filter requires a finite value")
        if self.operator != "eq" and type(self.value) not in (int, float):
            raise ValueError("Range filters require numeric values")


class LookupLimitExceeded(ValueError):
    """The complete result set exceeds the requested lookup bound."""


class RetrievalService:
    """
    Service for retrieving documents from a local corpus.

    Uses ChromaDB for vector storage and similarity search.

    Attributes:
        collection_name: Name of the ChromaDB collection
        top_k: Number of documents to retrieve
        min_similarity: Minimum similarity threshold (0-1)
    """

    def __init__(
        self,
        persist_directory: str = "data/chroma_db",
        collection_name: str = "corpus",
        top_k: int | None = None,
        min_similarity: float | None = None
    ):
        """
        Initialize the retrieval service.

        Args:
            persist_directory: Directory to persist the ChromaDB database
            collection_name: Name of the collection
            top_k: Number of documents to retrieve
            min_similarity: Minimum similarity threshold
        """
        self.persist_directory = persist_directory
        self.collection_name = collection_name
        self.top_k = top_k if top_k is not None else int(os.getenv("RAG_TOP_K", "5"))
        self.min_similarity = min_similarity if min_similarity is not None else float(os.getenv("RAG_MIN_SIMILARITY", "0.7"))

        self.client = None
        self.collection = None

    def _ensure_client(self) -> None:
        """Initialize storage independently of the embedding function."""
        if self.client is None:
            if chromadb is None:
                raise ImportError(
                    "chromadb is required. Install with: pip install chromadb"
                )

            os.makedirs(self.persist_directory, exist_ok=True)

            self.client = chromadb.PersistentClient(
                path=self.persist_directory,
                settings=Settings(anonymized_telemetry=False),
            )

    def _ensure_initialized(self) -> None:
        """Ensure the ChromaDB client and collection are initialized."""
        self._ensure_client()
        if self.collection is None:
            ef = ONNXMiniLM_L6_V2(preferred_providers=["CPUExecutionProvider"]) if ONNXMiniLM_L6_V2 is not None else None
            self.collection = self.client.get_or_create_collection(
                self.collection_name,
                metadata={"hnsw:space": "cosine"},
                embedding_function=ef,
            )

    def add_documents(
        self,
        documents: list[str],
        ids: list[str],
        metadatas: list[dict] | None = None
    ) -> None:
        """
        Add documents to the knowledge base.

        Args:
            documents: List of document texts
            ids: List of unique IDs for the documents
            metadatas: Optional list of metadata dictionaries
        """
        self._ensure_initialized()

        if metadatas is None:
            metadatas = [{"source": doc_id} for doc_id in ids]

        if not documents:
            return
        self.collection.upsert(
            documents=documents,
            ids=ids,
            metadatas=metadatas
        )
        logger.info(f"Added {len(documents)} documents to collection")

    def retrieve(self, query: str) -> list[RetrievedDocument]:
        """
        Retrieve relevant documents for a query.

        Args:
            query: The search query

        Returns:
            List of RetrievedDocument objects, sorted by similarity score
        """
        started = time.perf_counter()
        self._ensure_initialized()

        results = self.collection.query(
            query_texts=[query],
            n_results=self.top_k
        )

        documents = []
        invalid_distances = 0
        raw_count = len((results.get("documents") or [[]])[0])
        ids = (results.get("ids") or [[]])[0]
        if results["documents"] and results["documents"][0]:
            for i, doc in enumerate(results["documents"][0]):
                distances = results.get("distances")
                if not distances or not distances[0] or i >= len(distances[0]):
                    invalid_distances += 1
                    continue
                distance = distances[0][i]
                if distance is None or not math.isfinite(distance):
                    invalid_distances += 1
                    continue
                score = 1.0 - distance

                if score >= self.min_similarity:
                    metadata = results["metadatas"][0][i] if results["metadatas"] else {}
                    documents.append(RetrievedDocument(
                        content=doc,
                        source=metadata.get("source", "unknown"),
                        score=score,
                        metadata=metadata,
                        chunk_id=ids[i] if i < len(ids) else None,
                    ))

        logger.info(
            "rag_retrieval raw=%d accepted=%d invalid_distances=%d duration_ms=%.1f",
            raw_count, len(documents), invalid_distances, (time.perf_counter() - started) * 1000,
        )
        return documents

    def lookup(self, filters: Sequence[MetadataFilter], *, limit: int) -> list[RetrievedDocument]:
        """Read a complete bounded metadata match set, without query embeddings.

        All filters are ANDed. Missing fields never match. Numeric values
        compare across int/float; booleans and strings are separate types.
        An over-limit match set raises rather than returning an arbitrary
        subset. Complete matches are sorted by ID.
        """
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Lookup limit must be between 1 and 100")
        if not 1 <= len(filters) <= 16 or not all(isinstance(item, MetadataFilter) for item in filters):
            raise ValueError("Lookup requires 1 to 16 metadata filters")

        clauses = [{item.field: {f"${item.operator}": item.value}} for item in filters]
        where = clauses[0] if len(clauses) == 1 else {"$and": clauses}
        self._ensure_client()
        collection = self.collection
        if collection is None:
            collection = self.client.get_collection(self.collection_name, embedding_function=None)
        rows = collection.get(where=where, limit=limit + 1, include=["documents", "metadatas"])
        if len(rows["ids"]) > limit:
            raise LookupLimitExceeded("Metadata lookup exceeded its result limit")

        documents: list[RetrievedDocument] = []
        seen: set[str] = set()
        for identifier, body, metadata in zip(rows["ids"], rows["documents"], rows["metadatas"], strict=True):
            if (
                not isinstance(identifier, str)
                or not identifier
                or identifier in seen
                or not isinstance(body, str)
                or not body.strip()
                or not isinstance(metadata, dict)
            ):
                raise ValueError("Invalid metadata lookup record")
            seen.add(identifier)
            source = metadata.get("source")
            documents.append(
                RetrievedDocument(
                    content=body,
                    source=source if isinstance(source, str) else "unknown",
                    score=None,
                    metadata=metadata,
                    chunk_id=identifier,
                )
            )
        return sorted(documents, key=lambda document: document.chunk_id or "")

    def get_document_count(self) -> int:
        """
        Get the number of documents in the collection.

        Returns:
            Number of documents
        """
        self._ensure_initialized()
        return self.collection.count()

    def reset_collection(self) -> None:
        """
        Delete and recreate the collection.
        """
        self._ensure_initialized()
        self.client.delete_collection(self.collection_name)
        self.collection = None
        self._ensure_initialized()
        logger.info(f"Reset collection: {self.collection_name}")

    def delete_collection(self) -> None:
        """
        Delete the collection and all its documents.
        """
        if self.client is not None:
            self.client.delete_collection(self.collection_name)
            self.collection = None
            logger.info(f"Deleted collection: {self.collection_name}")


def load_theological_corpus(
    corpus_directory: str = "data/theological_corpus",
    retrieval_service: RetrievalService | None = None
) -> RetrievalService:
    """
    Load documents from the theological corpus directory into ChromaDB.

    Args:
        corpus_directory: Path to the corpus directory
        retrieval_service: Optional existing retrieval service to use

    Returns:
        The populated RetrievalService instance
    """
    if retrieval_service is None:
        retrieval_service = RetrievalService()

    corpus_path = Path(corpus_directory)
    if not corpus_path.exists():
        logger.warning(f"Corpus directory not found: {corpus_directory}")
        return retrieval_service

    documents = []
    ids = []
    metadatas = []

    for file_path in corpus_path.rglob("*.txt"):
        try:
            content = file_path.read_text(encoding="utf-8")
            relative_path = file_path.relative_to(corpus_path)
            doc_id = f"doc_{relative_path.as_posix()}"
            metadata = {
                "source": str(relative_path),
                "type": "theological_document"
            }

            chunks = _chunk_text(content, chunk_size=1000, overlap=100)
            for i, chunk in enumerate(chunks):
                documents.append(chunk)
                ids.append(f"{doc_id}_chunk_{i}")
                metadatas.append(metadata.copy())

        except Exception as e:
            logger.error(f"Error loading {file_path}: {e}")

    if documents:
        retrieval_service.add_documents(documents, ids, metadatas)
        logger.info(f"Loaded {len(documents)} document chunks from corpus")

    return retrieval_service


def _chunk_text(text: str, chunk_size: int = 1000, overlap: int = 100) -> list[str]:
    """
    Split text into overlapping chunks.

    Args:
        text: Text to chunk
        chunk_size: Maximum size of each chunk
        overlap: Number of characters to overlap between chunks

    Returns:
        List of text chunks
    """
    if chunk_size <= 0 or not 0 <= overlap < chunk_size:
        raise ValueError("chunk_size must be positive and overlap must satisfy 0 <= overlap < chunk_size")
    chunks = []
    start = 0

    while start < len(text):
        end = start + chunk_size
        chunks.append(text[start:end])
        if end >= len(text):
            break
        start = end - overlap

    return chunks
