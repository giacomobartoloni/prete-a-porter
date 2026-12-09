"""Canonical lookup uses actual metadata rather than similarity."""

import pytest
from chromadb.errors import InvalidCollectionException

from prete_agent_support.references import SourceReference

from homily_agent.rag import retrieval
from homily_agent.rag.references import (
    BibleReference,
    CatechismReference,
    resolve_selection,
    resolve_reference,
)


@pytest.mark.parametrize(
    "source,locator,expected",
    [
        ("Bible", {"book": "Lc", "chapter": 15, "verse_start": 11, "verse_end": 32},
         BibleReference("Lc", 15, 11, 32)),
        ("Bible", {"book": "Gen", "chapter": 1, "verse_start": 1, "verse_end": 1},
         BibleReference("Gen", 1, 1, 1)),
        ("Bible", {"book": "Gn", "chapter": 1, "verse_start": 1, "verse_end": 1},
         BibleReference("Gn", 1, 1, 1)),
        ("CCC", {"paragraph": 2629}, CatechismReference(2629)),
    ],
)
def test_supported_structured_references(source, locator, expected):
    selection = [SourceReference(source=source, locator=locator)]
    assert resolve_selection(selection) == (expected,)


@pytest.mark.parametrize(
    "source,locator",
    [
        ("manual", {"document": "guide", "page": 2}),
        ("Bible", {"book": "Luca", "chapter": 15, "verse_start": 11, "verse_end": 32}),
        ("Bible", {"book": "Lc", "chapter": 15, "verse_start": 32, "verse_end": 11}),
        ("Bible", {"book": "Lc", "chapter": 15, "verse_start": 0, "verse_end": 32}),
        ("Bible", {"book": "Lc", "chapter": 15, "verse_start": "11", "verse_end": 32}),
        ("Bible", {"book": "Lc", "chapter": 15, "verse_start": 1, "verse_end": 1001}),
        ("Bible", {"book": "Lc", "chapter": 15}),
        ("CCC", {"paragraph": 0}),
        ("CCC", {"paragraph": "2629"}),
        ("CCC", {"paragraph": 1000000}),
        ("CCC", {"paragraph": 2629, "field": "unexpected"}),
    ],
)
def test_specialist_rejects_unsupported_source_or_coordinates(source, locator):
    with pytest.raises(ValueError):
        resolve_selection([SourceReference(source=source, locator=locator)])


def test_selection_preserves_order_and_deduplicates():
    one = SourceReference(source="CCC", locator={"paragraph": 263})
    two = SourceReference(source="CCC", locator={"paragraph": 2629})
    assert resolve_selection([two, one, two]) == (CatechismReference(2629), CatechismReference(263))
    with pytest.raises(ValueError, match="Too many references"):
        resolve_selection([one] * 9)


class LocalEmbedding:
    def __call__(self, input):
        return [[1.0, 0.5, 0.25] for _ in input]


def bible(start, end):
    return {"source": "Bible", "abbreviation": "Lc", "chapter": 15, "verse_start": start, "verse_end": end}


@pytest.fixture
def stored(tmp_path, monkeypatch):
    monkeypatch.setattr(retrieval, "ONNXMiniLM_L6_V2", lambda **kwargs: LocalEmbedding())
    service = retrieval.RetrievalService(persist_directory=str(tmp_path / "vectors"))
    service.add_documents(
        ["later passage", "earlier passage", "other source"],
        ["b", "a", "c"],
        [bible(16, 32), bible(1, 17), {"source": "CCC", "paragraph_num": 263}],
    )
    return service


def test_lookup_uses_existing_store_even_if_encoder_constructor_fails(stored, monkeypatch):
    def unavailable(**kwargs):
        raise AssertionError("Encoder must not be initialized for lookup")

    monkeypatch.setattr(retrieval, "ONNXMiniLM_L6_V2", unavailable)
    fresh = retrieval.RetrievalService(persist_directory=stored.persist_directory, min_similarity=2)
    result = resolve_reference(fresh, BibleReference("Lc", 15, 11, 32))
    assert result.status == "complete"
    assert result.missing_verses == ()
    assert [doc.chunk_id for doc in result.documents] == ["a", "b"]
    assert all(doc.score is None for doc in result.documents)
    assert resolve_reference(fresh, CatechismReference(263)).documents[0].chunk_id == "c"
    assert resolve_reference(fresh, CatechismReference(99999)).status == "not_found"
    assert resolve_reference(fresh, BibleReference("Lc", 999, 1, 2)).status == "not_found"


def test_lookup_reports_gap_not_just_any_overlap(stored):
    result = resolve_reference(stored, BibleReference("Lc", 15, 30, 34))
    assert result.status == "partial"
    assert result.missing_verses == (33, 34)
    assert [doc.chunk_id for doc in result.documents] == ["b"]


def test_lookup_does_not_create_a_missing_collection(tmp_path, monkeypatch):
    monkeypatch.setattr(retrieval, "ONNXMiniLM_L6_V2", lambda **kwargs: LocalEmbedding())
    service = retrieval.RetrievalService(persist_directory=str(tmp_path / "empty"))
    with pytest.raises(InvalidCollectionException):
        resolve_reference(service, CatechismReference(263))
    assert service.client.list_collections() == []


def test_resolver_translates_scope_and_rejects_mismatched_metadata():
    from homily_agent.rag.retrieval import MetadataFilter, RetrievedDocument

    class Store:
        def lookup(self, filters, *, limit):
            assert filters == [
                MetadataFilter("source", "eq", "Bible"),
                MetadataFilter("abbreviation", "eq", "Lc"),
                MetadataFilter("chapter", "eq", 15),
                MetadataFilter("verse_start", "lte", 32),
                MetadataFilter("verse_end", "gte", 11),
            ]
            assert limit == 32
            return [RetrievedDocument("wrong", "Bible", None, bible(1, 5), "wrong")]

    with pytest.raises(ValueError, match="outside requested range"):
        resolve_reference(Store(), BibleReference("Lc", 15, 11, 32))


def test_resolver_propagates_overflow_without_claiming_missing():
    from homily_agent.rag.retrieval import LookupLimitExceeded

    class Store:
        def lookup(self, filters, *, limit):
            assert limit == 5
            raise LookupLimitExceeded("overflow")

    with pytest.raises(LookupLimitExceeded):
        resolve_reference(Store(), CatechismReference(263))
