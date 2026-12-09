"""Offline comparison driver fixtures; no model downloads or live corpus."""

import hashlib
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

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
    assert result["metrics"]["packed"]["complete"]
    assert result["metrics"]["packed"]["coverage"] == 1


def test_stages_distinguish_retrieval_expansion_and_packing(driver):
    meta = {"source": "Bible", "book": "LUCA", "abbreviation": "Lc", "chapter": 15}
    child_meta = {**meta, "verse_start": 1, "verse_end": 1}
    parent_meta = {**meta, "verse_start": 1, "verse_end": 2}
    parent = CanonicalChunk("parent", "x" * 2501, parent_meta)
    child = Child(CanonicalChunk("child", "fragment", child_meta), (parent.chunk_id,))
    vector = [1.0] + [0.0] * 383
    cases = [
        {"id": "target", "query": "fixture", "judgment": "target", "targets": [parent_meta]},
        {"id": "negative", "query": "negative", "judgment": "negative", "targets": []},
    ]
    report = driver.run_profile(
        [child], {parent.chunk_id: parent}, driver.normalized([vector], 1),
        lambda query: vector, cases, False,
    )
    stages = report["queries"]["target"]["cutoffs"]["5"]["metrics"]
    assert stages["children"]["coverage"] == 0.5
    assert stages["expanded"]["coverage"] == 1
    assert stages["packed"]["coverage"] == 0
    negative = report["queries"]["negative"]["cutoffs"]["5"]["metrics"]
    assert all(stage["returned_any"] is None for stage in negative.values())
    assert all(stage["negative_returns"] is None for stage in report["summaries"]["5"].values())


def test_complete_ablation_with_fixture_encoders(driver, monkeypatch, tmp_path):
    import chromadb
    from chromadb.config import Settings

    corpus = tmp_path / "input"
    client = chromadb.PersistentClient(path=str(corpus), settings=Settings(anonymized_telemetry=False))
    collection = client.create_collection("corpus", metadata={"hnsw:space": "cosine"}, embedding_function=None)
    verse = Verse("VANGELO SECONDO LUCA", "Lc", 15, 1, "original", "NT", "Vangeli", "gospel")
    bible = Chunker().chunk_verses([verse])[0]
    vector = [1.0] + [0.0] * 383
    collection.add(
        ids=[bible.id] + [f"ccc_{n}" for n in range(1, 10)],
        documents=[bible.text] + ["paragraph"] * 9,
        metadatas=[bible.metadata] + [{"source": "CCC", "paragraph_num": n} for n in range(1, 10)],
        embeddings=[vector] * 10,
    )
    dataset = tmp_path / "cases.json"
    original = json.dumps({
        "schema": 1, "reviewed": True,
        "cases": [{"id": "test", "category": "reference", "query": "fixture",
                   "judgment": "target", "targets": [bible.metadata]}],
    }).encode()
    dataset.write_bytes(original)

    class Mini:
        DOWNLOAD_PATH = tmp_path
        EXTRACTED_FOLDER_NAME = "unused"

        def __init__(self, **kwargs):
            pass

        def __call__(self, texts):
            # Change the file after loading; the report must identify the original bytes.
            dataset.write_bytes(b"changed")
            return [vector for _ in texts]

    class Granite:
        max_length = 8192
        query_prefix = ""

        def __init__(self, directory, profile):
            pass

        def tokenizer(self, text, **kwargs):
            return {"input_ids": text.split()}

        def encode_query(self, query):
            return vector

        def encode_passages(self, texts):
            return [vector for _ in texts]

    tokenizer = SimpleNamespace(
        no_truncation=lambda: None, no_padding=lambda: None,
        encode=lambda text: SimpleNamespace(ids=text.split()),
    )
    monkeypatch.setattr(driver, "prepared_model", lambda: {"model": "fixture"})
    monkeypatch.setattr(driver, "ONNXMiniLM_L6_V2", Mini)
    monkeypatch.setattr(driver, "LocalEncoder", Granite)
    monkeypatch.setattr(driver, "Tokenizer", SimpleNamespace(from_file=lambda path: tokenizer))
    monkeypatch.setattr(driver, "BibleParser", lambda path: SimpleNamespace(parse_all=lambda: [verse]))
    monkeypatch.setattr(driver, "version", lambda name: "fixture")
    output = tmp_path / "report.json"
    monkeypatch.setattr("sys.argv", [
        "evaluate_full_corpus.py", "--corpus-dir", str(corpus), "--bible-dir", str(tmp_path),
        "--granite-dir", str(tmp_path), "--profile", str(Path(driver.__file__).with_name("granite_fp32_profile.json")),
        "--dataset", str(dataset), "--output", str(output),
    ])

    assert driver.main() == 0
    report = json.loads(output.read_text())
    assert report["schema"] == 2
    assert report["dataset_sha256"] == hashlib.sha256(original).hexdigest()
    assert report["query_tokens"]["test"] == {"minilm": 1, "granite": 1}
    assert set(report["profiles"]) == {
        "A_legacy_exact", "B_minilm_children", "C_granite_children", "D_granite_enriched",
    }
    for profile in report["profiles"].values():
        assert profile["summaries"]["10"]["packed"]["mean_target_coverage"] == 1
    assert collection.count() == 10
