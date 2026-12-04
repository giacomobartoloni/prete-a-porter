"""Canonical lookup uses actual metadata rather than similarity."""

import pytest
from chromadb.errors import InvalidCollectionException

from homily_agent.rag import retrieval
from homily_agent.rag.references import BibleReference, CatechismReference, parse_reference, preference_references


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
    assert preference_references(["Parabola (Lc 15,11-32)", "Luca 15:11–32", "CCC 263", "testo Lc 15,1"]) == (
        BibleReference("Lc", 15, 11, 32), CatechismReference(263)
    )
    assert len(preference_references(f"CCC {n}" for n in range(1, 100))) == 8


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
    result = fresh.lookup_reference(BibleReference("Lc", 15, 11, 32))
    assert result.status == "complete"
    assert result.missing_verses == ()
    assert [doc.chunk_id for doc in result.documents] == ["a", "b"]
    assert all(doc.score is None for doc in result.documents)
    assert fresh.lookup_reference(CatechismReference(263)).documents[0].chunk_id == "c"
    assert fresh.lookup_reference(CatechismReference(99999)).status == "not_found"
    assert fresh.lookup_reference(BibleReference("Lc", 999, 1, 2)).status == "not_found"


def test_lookup_reports_gap_not_just_any_overlap(stored):
    result = stored.lookup_reference(BibleReference("Lc", 15, 30, 34))
    assert result.status == "partial"
    assert result.missing_verses == (33, 34)
    assert [doc.chunk_id for doc in result.documents] == ["b"]


def test_lookup_does_not_create_a_missing_collection(tmp_path, monkeypatch):
    monkeypatch.setattr(retrieval, "ONNXMiniLM_L6_V2", lambda **kwargs: LocalEmbedding())
    service = retrieval.RetrievalService(persist_directory=str(tmp_path / "empty"))
    with pytest.raises(InvalidCollectionException):
        service.lookup_reference(CatechismReference(263))
    assert service.client.list_collections() == []
