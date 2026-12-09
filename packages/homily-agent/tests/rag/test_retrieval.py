"""Storage lifecycle and provenance checks with real Chroma and local vectors."""

import pytest
from chromadb.errors import InvalidCollectionException

from homily_agent.rag import retrieval


class LocalEmbedding:
    """Tiny deterministic vectors keep storage tests independent of downloads."""

    def __call__(self, input):
        return [[1.0, float(len(text) % 7 + 1), 0.5] for text in input]


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setattr(retrieval, "ONNXMiniLM_L6_V2", lambda **kwargs: LocalEmbedding())
    return retrieval.RetrievalService(persist_directory=str(tmp_path / "vectors"), min_similarity=-1)


def test_reset_on_fresh_service_removes_existing_corpus(service):
    service.add_documents(["old source"], ["old"])
    fresh = retrieval.RetrievalService(persist_directory=service.persist_directory)
    fresh.reset_collection()
    assert fresh.get_document_count() == 0


def test_deleted_collection_can_be_reused(service):
    service.add_documents(["old source"], ["old"])
    service.delete_collection()
    service.add_documents(["new source"], ["new"])
    assert service.get_document_count() == 1


def test_reingestion_updates_stable_ids(service):
    service.add_documents(["original"], ["same"], [{"source": "CCC", "paragraph_num": 1}])
    service.add_documents(["corrected"], ["same"], [{"source": "CCC", "paragraph_num": 1}])
    assert service.get_document_count() == 1
    assert service.retrieve("corrected")[0].content == "corrected"


def test_text_sources_with_same_basename_keep_distinct_identity(service, tmp_path):
    for directory, content in [("one", "first source"), ("two", "second source")]:
        source = tmp_path / "corpus" / directory / "notes.txt"
        source.parent.mkdir(parents=True)
        source.write_text(content)
    retrieval.load_theological_corpus(str(tmp_path / "corpus"), service)
    assert service.get_document_count() == 2
    assert {doc.source for doc in service.retrieve("source")} == {"one/notes.txt", "two/notes.txt"}


def test_missing_distances_are_not_fabricated_as_perfect_matches(service, monkeypatch):
    service._ensure_initialized()
    monkeypatch.setattr(
        type(service.collection),
        "query",
        lambda *args, **kwargs: {
            "documents": [["unsupported match"]],
            "distances": None,
            "metadatas": [[{"source": "unknown"}]],
        },
    )
    assert service.retrieve("query") == []


@pytest.mark.parametrize("size,overlap", [(0, 0), (5, 5), (5, 7), (5, -1)])
def test_invalid_chunk_windows_fail_instead_of_hanging(size, overlap):
    # Empty input avoids a hang in the broken implementation while still
    # exercising the invalid configuration independently of source content.
    with pytest.raises(ValueError):
        retrieval._chunk_text("", size, overlap)


def test_chunking_does_not_emit_redundant_tail():
    assert retrieval._chunk_text("abcdef", 6, 2) == ["abcdef"]
    assert retrieval._chunk_text("abcdefghijk", 6, 2) == ["abcdef", "efghij", "ijk"]


@pytest.fixture
def technical_documents(service):
    service.add_documents(
        ["later page", "earlier page", "different revision", "other document"],
        ["manual-b", "manual-a", "manual-v2", "other"],
        [
            {"source": "manual", "revision": 1, "page_start": 10, "page_end": 15, "published": True},
            {"source": "manual", "revision": 1, "page_start": 1, "page_end": 10, "published": True},
            {"source": "manual", "revision": 2, "page_start": 1, "page_end": 15, "published": False},
            {"source": "other", "revision": 1, "page_start": 1, "page_end": 15, "published": True},
        ],
    )
    return service


def test_generic_metadata_lookup_without_encoder(technical_documents, monkeypatch):
    def unavailable(**kwargs):
        raise AssertionError("Lookup must not initialize an encoder")

    monkeypatch.setattr(retrieval, "ONNXMiniLM_L6_V2", unavailable)
    fresh = retrieval.RetrievalService(persist_directory=technical_documents.persist_directory)
    F = retrieval.MetadataFilter
    results = fresh.lookup(
        [
            F("source", "eq", "manual"),
            F("revision", "eq", 1),
            F("page_start", "lte", 12),
            F("page_end", "gte", 9),
            F("published", "eq", True),
        ],
        limit=2,
    )
    assert [doc.chunk_id for doc in results] == ["manual-a", "manual-b"]
    assert [doc.content for doc in results] == ["earlier page", "later page"]
    assert all(doc.score is None and doc.source == "manual" for doc in results)
    assert fresh.collection is None
    assert fresh.lookup([F("source", "eq", "absent")], limit=2) == []
    assert [doc.chunk_id for doc in fresh.lookup([F("published", "eq", False)], limit=1)] == ["manual-v2"]


def test_lookup_rejects_overflow_instead_of_truncating(technical_documents):
    with pytest.raises(retrieval.LookupLimitExceeded):
        technical_documents.lookup([retrieval.MetadataFilter("source", "eq", "manual")], limit=2)
    assert len(technical_documents.lookup([retrieval.MetadataFilter("source", "eq", "manual")], limit=3)) == 3


@pytest.mark.parametrize(
    "field,operator,value",
    [
        ("", "eq", 1),
        (" source", "eq", 1),
        ("$or", "eq", 1),
        ("source", "in", 1),
        ("source", "eq", ["manual"]),
        ("source", "eq", None),
        ("page", "lte", "10"),
        ("page", "gte", True),
        ("page", "lte", float("nan")),
        ("page", "eq", float("inf")),
    ],
)
def test_invalid_metadata_filters(field, operator, value):
    with pytest.raises(ValueError):
        retrieval.MetadataFilter(field, operator, value)


@pytest.mark.parametrize("limit", [0, -1, 101, True, 1.5])
def test_invalid_limit_fails_before_storage(tmp_path, limit):
    service = retrieval.RetrievalService(persist_directory=str(tmp_path / "vectors"))
    with pytest.raises(ValueError, match="Lookup limit"):
        service.lookup([retrieval.MetadataFilter("source", "eq", "manual")], limit=limit)
    assert service.client is None


def test_empty_or_untyped_filters_fail_before_storage(tmp_path):
    service = retrieval.RetrievalService(persist_directory=str(tmp_path / "vectors"))
    for filters in ([], [{"source": "manual"}], [retrieval.MetadataFilter("source", "eq", "manual")] * 17):
        with pytest.raises(ValueError, match="metadata filters"):
            service.lookup(filters, limit=2)
    assert service.client is None


def test_generic_lookup_does_not_create_collection(tmp_path):
    service = retrieval.RetrievalService(persist_directory=str(tmp_path / "vectors"))
    with pytest.raises(InvalidCollectionException):
        service.lookup([retrieval.MetadataFilter("source", "eq", "manual")], limit=2)
    assert service.client.list_collections() == []


@pytest.mark.parametrize(
    "rows",
    [
        {"ids": ["a", "a"], "documents": ["one", "two"], "metadatas": [{}, {}]},
        {"ids": ["a"], "documents": [""], "metadatas": [{}]},
        {"ids": ["a"], "documents": ["one"], "metadatas": [None]},
        {"ids": ["a"], "documents": [], "metadatas": [{}]},
    ],
)
def test_metadata_lookup_rejects_malformed_records(service, monkeypatch, rows):
    service._ensure_initialized()
    monkeypatch.setattr(type(service.collection), "get", lambda *args, **kwargs: rows)
    with pytest.raises(ValueError):
        service.lookup([retrieval.MetadataFilter("source", "eq", "manual")], limit=2)


@pytest.fixture
def scalar_documents(service):
    service.add_documents(
        ["integer", "float", "boolean", "string", "missing", "higher", "lower"],
        ["int", "float", "bool", "str", "missing", "higher", "lower"],
        [
            {"source": "fixture", "value": 1},
            {"source": "fixture", "value": 1.0},
            {"source": "fixture", "value": True},
            {"source": "fixture", "value": "1"},
            {"source": "fixture"},
            {"source": "fixture", "value": 1.5},
            {"source": "fixture", "value": 0.5},
        ],
    )
    return service


@pytest.mark.parametrize(
    "operator,value,expected",
    [
        ("eq", 1, ["float", "int"]),
        ("eq", 1.0, ["float", "int"]),
        ("eq", True, ["bool"]),
        ("eq", "1", ["str"]),
        ("gte", 1, ["float", "higher", "int"]),
        ("lte", 1.0, ["float", "int", "lower"]),
        ("eq", False, []),
    ],
)
def test_metadata_scalar_semantics(scalar_documents, operator, value, expected):
    result = scalar_documents.lookup(
        [retrieval.MetadataFilter("value", operator, value)], limit=10
    )
    assert [doc.chunk_id for doc in result] == expected


def test_retrieval_log_reports_counts_without_query(service, caplog):
    import logging

    service.add_documents(["fixture"], ["fixture"])
    caplog.set_level(logging.DEBUG, logger=retrieval.__name__)
    service.retrieve("PRIVATE_QUERY_SENTINEL")
    records = [record for record in caplog.records if record.name == retrieval.__name__]
    events = [record for record in records if record.getMessage().startswith("rag_retrieval ")]
    assert len(events) == 1
    assert events[0].levelno == logging.INFO
    assert "raw=1 accepted=1 invalid_distances=0" in events[0].getMessage()
    assert "PRIVATE_QUERY_SENTINEL" not in caplog.text
