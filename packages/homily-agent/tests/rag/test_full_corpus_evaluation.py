"""Offline comparison driver fixtures; no model downloads or live corpus."""

import importlib
from pathlib import Path

import numpy as np
import pytest

from homily_agent.rag.bible_parser import Chunker, Verse
from homily_agent.rag.parent_child import CanonicalChunk, Child


@pytest.fixture
def driver(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    return importlib.import_module("evaluate_full_corpus")


def test_legacy_reconstruction_refuses_different_edition(driver):
    verses = [Verse("VANGELO SECONDO LUCA", "Lc", 15, 1, "original", "NT", "Vangeli", "gospel")]
    stored = [CanonicalChunk(chunk.id, chunk.text, chunk.metadata) for chunk in Chunker().chunk_verses(verses)]
    driver.verify_legacy_bible(verses, stored)
    changed = [Verse("VANGELO SECONDO LUCA", "Lc", 15, 1, "changed", "NT", "Vangeli", "gospel")]
    with pytest.raises(ValueError, match="reproduce"):
        driver.verify_legacy_bible(changed, stored)


def test_matrix_validation_rejects_nonfinite_zero_and_wrong_dimensions(driver):
    for vector in ([1.0], [0.0] * 384, [float("nan")] * 384):
        with pytest.raises(ValueError):
            driver.normalized([vector], 1)
    assert np.linalg.norm(driver.normalized([[1.0] * 384], 1)[0]) == pytest.approx(1)


def test_exact_replay_measures_expanded_packed_evidence(driver):
    meta = {"source": "CCC", "paragraph_num": 263}
    parent = CanonicalChunk("parent_ccc_263", "complete paragraph", meta)
    child = Child(CanonicalChunk("child_ccc_263", "fragment", meta), (parent.chunk_id,))
    other = CanonicalChunk("other", "other paragraph", {"source": "CCC", "paragraph_num": 264})
    children = [child, Child(other, (other.chunk_id,))]
    vector = [1.0] + [0.0] * 383
    other_vector = [0.0, 1.0] + [0.0] * 382
    report = driver.run_profile(
        children, {parent.chunk_id: parent, other.chunk_id: other},
        driver.normalized([vector, other_vector], 2), lambda query: vector,
        [{"id": "test", "query": "fixture", "judgment": "target", "targets": [meta]}], False,
    )
    result = report["queries"]["test"]["cutoffs"]["5"]
    assert result["supplied"][0]["id"] == parent.chunk_id
    assert result["metrics"]["complete"]
    assert result["metrics"]["coverage"] == 1
