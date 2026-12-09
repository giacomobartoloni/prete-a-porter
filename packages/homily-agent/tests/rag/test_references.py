"""Canonical lookup uses actual metadata rather than similarity."""

import pytest
from chromadb.errors import InvalidCollectionException

from homily_agent.rag import retrieval
from homily_agent.rag.references import (
    BibleReference,
    CatechismReference,
    extract_references,
    parse_reference,
    resolve_reference,
)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Lc 15,11-32", BibleReference("Lc", 15, 11, 32)),
        ("Luca 15:11–32", BibleReference("Lc", 15, 11, 32)),
        ("Luca 15,11", BibleReference("Lc", 15, 11, 11)),
        ("Giona 1,1", BibleReference("Gn", 1, 1, 1)),
        ("Genesi 1,1", BibleReference("Gen", 1, 1, 1)),
        ("1Gv 3,1", BibleReference("1Gv", 3, 1, 1)),
        ("CCC §263", CatechismReference(263)),
        ("Catechismo 263", CatechismReference(263)),
    ],
)
def test_supported_references(text, expected):
    assert parse_reference(text) == expected


@pytest.mark.parametrize("text", ["Gn 1,1", "Lc 15,32-11", "Lc 15,0", "Lc 15", "Lc 15,1-16,3", "Lc 15,1.3", "foo 15,1", "CCC 0", "CCC 1-3"])
def test_unsupported_references_are_not_guessed(text):
    assert parse_reference(text) is None


def test_preference_extraction_is_bounded_and_deduplicated():
    assert extract_references(["Parabola (Lc 15,11-32)", "Luca 15:11–32", "CCC 263", "testo Lc 15,1"]) == (
        BibleReference("Lc", 15, 11, 32), CatechismReference(263)
    )
    assert len(extract_references(f"CCC {n}" for n in range(1, 100))) == 8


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


def test_inline_references_reuse_the_canonical_grammar_and_deduplicate():
    assert extract_references(
        ["Lc 15,11-32"],
        instructions="Utilizzare Luca 15:11–32 e il CCC §2629 (la preghiera).",
    ) == (BibleReference("Lc", 15, 11, 32), CatechismReference(2629))
    assert extract_references(
        [], instructions="Parabola: Lc 15,11-32. Fonte: Catechismo 2629."
    ) == (BibleReference("Lc", 15, 11, 32), CatechismReference(2629))
    assert extract_references(
        [], instructions="Vedi 1Gv 3,1 e Giona 1,1."
    ) == (BibleReference("1Gv", 3, 1, 1), BibleReference("Gn", 1, 1, 1))


@pytest.mark.parametrize(
    "locator",
    ["Gn 1,1", "Lc 15", "Lc 15,0", "Lc 15,32-11", "Lc 15,1-16,3",
     "Lc 15,1.3", "Lc 15,1a", "Lc 15,1-", "CCC 1-3", "CCC 0", "CCC 2629a", "XCCC 263",
     "CCC 2629 / 2631", "Lc 15,1 / 3"],
)
def test_inline_references_do_not_guess_unsupported_prefixes(locator):
    assert extract_references([], instructions=f"Considera {locator}.") == ()


def test_inline_references_share_the_existing_budget():
    structured = [f"CCC {n}" for n in range(1, 8)]
    assert extract_references(
        structured, instructions="CCC 1 e CCC 2629 e CCC 2631."
    ) == tuple(CatechismReference(n) for n in [*range(1, 8), 2629])
    assert extract_references([], instructions="x" * 4000 + " CCC 2629") == ()
    assert extract_references([], instructions="x" * 1500 + " CCC 2629.") == (CatechismReference(2629),)
