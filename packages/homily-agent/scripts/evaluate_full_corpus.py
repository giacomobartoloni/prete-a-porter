"""Uniform, isolated full-corpus exact-cosine ablation (no serving activation)."""

import argparse
import hashlib
import json
import platform
import subprocess
import time
from importlib.metadata import version
from pathlib import Path

import numpy as np
from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2
from tokenizers import Tokenizer

from evaluate_retrieval import digest, inventory, isolated_collection, load_cases, prepared_model
from homily_agent.rag.bible_parser import BibleParser, Chunker
from homily_agent.rag.evaluation import evaluate, evidence_units, summarize, targets_for
from homily_agent.rag.local_encoder import LocalEncoder
from homily_agent.rag.parent_child import (
    CanonicalChunk, Child, build_bible, build_catechism, embedding_text, expand, pack_context,
)

GRANITE = "ibm-granite/granite-embedding-97m-multilingual-r2"


def normalized(rows, count):
    """Reject invalid or incompatible vectors before exact scoring."""
    matrix = np.asarray(rows, dtype=np.float32)
    if matrix.shape != (count, 384) or not np.isfinite(matrix).all():
        raise ValueError("Invalid vector batch")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    if not np.isfinite(norms).all() or (norms == 0).any():
        raise ValueError("Invalid vector norms")
    return matrix / norms


def read_corpus(collection):
    """Read the exact existing candidate universe and stored vectors."""
    chunks, vectors = [], []
    count = collection.count()
    for offset in range(0, count, 256):
        page = collection.get(limit=256, offset=offset, include=["documents", "metadatas", "embeddings"])
        for identifier, body, metadata, vector in zip(
            page["ids"], page["documents"], page["metadatas"], page["embeddings"], strict=True
        ):
            if metadata.get("source") not in {"Bible", "CCC"} or not evidence_units(metadata):
                raise ValueError("Expected the existing Bible and CCC corpus only")
            chunks.append(CanonicalChunk(identifier, body, metadata))
            vectors.append(vector)
    if len(chunks) != count or len({chunk.chunk_id for chunk in chunks}) != count:
        raise ValueError("Incomplete or duplicate corpus")
    order = sorted(range(count), key=lambda index: chunks[index].chunk_id)
    return [chunks[index] for index in order], normalized([vectors[index] for index in order], count)


def verify_legacy_bible(verses, stored):
    """Do not compare a different local source edition with the baseline."""
    keys = ("source", "book", "abbreviation", "chapter", "verse_start", "verse_end")

    def signature(body, metadata):
        return body, tuple(metadata.get(key) for key in keys)

    legacy = Chunker().chunk_verses(verses)
    expected = {chunk.id: signature(chunk.text, chunk.metadata) for chunk in legacy}
    actual = {chunk.chunk_id: signature(chunk.content, chunk.metadata) for chunk in stored if chunk.metadata["source"] == "Bible"}
    if len(expected) != len(legacy) or not expected or expected != actual:
        raise ValueError("Parsed Bible does not exactly reproduce stored legacy chunks")


def encode_children(children, encode, enriched, batch):
    """Encode all children in batches; retain only the matrix in memory."""
    started = time.perf_counter()
    parts = []
    for offset in range(0, len(children), batch):
        texts = [embedding_text(child.chunk, enriched) for child in children[offset:offset + batch]]
        parts.append(normalized(encode(texts), len(texts)))
    return np.concatenate(parts), time.perf_counter() - started


def run_profile(children, parents, matrix, encode_query, cases, capture_only):
    """Replay exact ranked children and measure actual packed evidence."""
    queries = {}
    for case in cases:
        started = time.perf_counter()
        query = normalized([encode_query(case["query"])], 1)[0]
        scores = matrix @ query
        ordered = sorted(range(len(children)), key=lambda index: (-float(scores[index]), children[index].chunk.chunk_id))
        ranked = [children[index] for index in ordered[:10]]
        row = {"seconds": time.perf_counter() - started, "cutoffs": {}}
        for cutoff in (5, 10):
            candidates = ranked[:cutoff]
            expanded = expand(candidates, parents)
            supplied, skipped, chars = pack_context(expanded)
            stages = {
                "children": [child.chunk for child in candidates],
                "expanded": expanded,
                "packed": supplied,
            }
            evidence = [{"id": chunk.chunk_id, "metadata": chunk.metadata} for chunk in supplied]
            result = {
                "children": [
                    {"id": child.chunk.chunk_id, "score": float(scores[index]), "parent_ids": child.parent_ids}
                    for child, index in zip(candidates, ordered[:cutoff], strict=True)
                ],
                "supplied": evidence,
                "skipped": skipped,
                "serialized_chars": chars,
                "expanded_count": len(expanded),
            }
            if not capture_only:
                # Candidate depth and evidence count are different after expansion.
                result["metrics"] = {}
                for stage, chunks in stages.items():
                    items = [{"metadata": chunk.metadata} for chunk in chunks]
                    depth = max(1, len(items))
                    result["metrics"][stage] = evaluate(
                        items, case, cutoff=depth, retrieved_k=depth,
                        measure_negative_returns=False,
                    )
            row["cutoffs"][str(cutoff)] = result
        queries[case["id"]] = row
    summaries = {
        str(cutoff): {
            stage: summarize(
                (row["cutoffs"][str(cutoff)]["metrics"][stage] for row in queries.values()),
                measure_negative_returns=False,
            )
            for stage in ("children", "expanded", "packed")
        }
        for cutoff in (5, 10)
    } if not capture_only else {}
    return {"queries": queries, "summaries": summaries, "children": len(children), "parents": len(parents)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-dir", type=Path, required=True, help="Quiescent corpus snapshot")
    parser.add_argument("--bible-dir", type=Path, required=True)
    parser.add_argument("--granite-dir", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--capture-only", action="store_true")
    parser.add_argument("--child-tokens", type=int, choices=(128, 256), default=128)
    parser.add_argument("--batch-size", type=int, default=16)
    args = parser.parse_args()
    if args.output.exists() or not (args.corpus_dir / "chroma.sqlite3").is_file() or not 1 <= args.batch_size <= 64:
        parser.error("Require a fresh output, existing corpus and batch size 1..64")
    if args.output.resolve().is_relative_to(args.corpus_dir.resolve()):
        parser.error("Output must be outside the input corpus")
    dataset = args.dataset.read_bytes()
    cases = load_cases(dataset, args.capture_only)
    with isolated_collection(args.corpus_dir, "corpus") as collection:
        return run(args, collection, cases, hashlib.sha256(dataset).hexdigest())


def run(args, collection, cases, dataset_sha256):
    profile = json.loads(args.profile.read_text(encoding="utf-8"))
    pinned_profile = json.loads(Path(__file__).with_name("granite_fp32_profile.json").read_text(encoding="utf-8"))
    if (
        profile != pinned_profile
        or
        profile.get("model") != GRANITE
        or profile.get("revision") != "c61e626a6255c490879d0af885078b61929d51f6"
        or profile.get("artifacts", {}).get(profile.get("onnx_file")) != "68e592b160673d30250824c1116bc6ab33f70efb22b97c9e1d7ce1e69c1c9d70"
    ):
        raise ValueError("Require the previously tested Granite FP32 revision/artifact")
    minilm_artifacts = prepared_model()
    if (collection.metadata or {}).get("hnsw:space") != "cosine":
        raise ValueError("Expected a cosine collection")
    corpus, legacy_units = inventory(collection)
    stored, legacy_vectors = read_corpus(collection)
    if len(stored) < 10:
        raise ValueError("Corpus too small for top-10 comparison")
    verses = BibleParser(str(args.bible_dir)).parse_all()
    verify_legacy_bible(verses, stored)

    mini = ONNXMiniLM_L6_V2(preferred_providers=["CPUExecutionProvider"])
    granite = LocalEncoder(args.granite_dir, profile)
    mini_tokenizer = Tokenizer.from_file(str(mini.DOWNLOAD_PATH / mini.EXTRACTED_FOLDER_NAME / "tokenizer.json"))
    mini_tokenizer.no_truncation()
    mini_tokenizer.no_padding()

    query_tokens = {}
    for case in cases:
        query = case["query"]
        counts = {
            "minilm": len(mini_tokenizer.encode(query).ids),
            "granite": len(granite.tokenizer(granite.query_prefix + query, truncation=False)["input_ids"]),
        }
        if counts["minilm"] > 256 or counts["granite"] > granite.max_length:
            raise ValueError(f"Query {case['id']} exceeds an encoder token limit")
        query_tokens[case["id"]] = counts

    def lengths(chunk):
        text = embedding_text(chunk, True)
        return len(mini_tokenizer.encode(text).ids), len(granite.tokenizer(text, truncation=False)["input_ids"])

    def count_tokens(chunk):
        return max(lengths(chunk))

    bible_children, bible_parents = build_bible(verses, count_tokens, child_tokens=args.child_tokens)
    ccc_children, ccc_parents = build_catechism(
        (chunk for chunk in stored if chunk.metadata["source"] == "CCC"),
        count_tokens, child_tokens=args.child_tokens,
    )
    children = bible_children + ccc_children
    parents = bible_parents | ccc_parents
    sizes = [lengths(child.chunk) for child in children]
    if any(m > 256 or g > granite.max_length for m, g in sizes):
        raise ValueError("An intact child exceeds an encoder limit; inspect source before changing policy")
    actual_units = {("Bible", verse.abbreviation, verse.chapter, verse.verse) for verse in verses}
    for chunk in stored:
        if chunk.metadata["source"] == "CCC":
            actual_units.update(evidence_units(chunk.metadata))
    parent_units = set().union(*(evidence_units(parent.metadata) for parent in parents.values()))
    if actual_units != parent_units:
        raise ValueError("Parent coverage differs from actual parsed source identities")
    if not args.capture_only and any(not targets_for(case) <= actual_units for case in cases):
        raise ValueError("A reviewed target is missing from the actual source")
    legacy = [Child(chunk, (chunk.chunk_id,)) for chunk in stored]
    legacy_parents = {chunk.chunk_id: chunk for chunk in stored}
    mini(["warmup"])
    granite.encode_query("warmup")
    probe_indices = sorted({0, len(stored) // 2, len(stored) - 1})
    parity_probes = []
    for index in probe_indices:
        fresh = normalized(mini([stored[index].content]), 1)[0]
        cosine = float(legacy_vectors[index] @ fresh)
        if cosine < 0.9999:
            raise ValueError("Stored MiniLM vector parity probe failed")
        parity_probes.append({"id": stored[index].chunk_id, "cosine": cosine})
    profiles = {
        "A_legacy_exact": run_profile(legacy, legacy_parents, legacy_vectors, lambda query: mini([query])[0], cases, args.capture_only)
    }
    for name, encode, encode_query, enriched in (
        ("B_minilm_children", mini, lambda query: mini([query])[0], False),
        ("C_granite_children", granite.encode_passages, granite.encode_query, False),
        ("D_granite_enriched", granite.encode_passages, granite.encode_query, True),
    ):
        matrix, seconds = encode_children(children, encode, enriched, args.batch_size)
        profiles[name] = run_profile(children, parents, matrix, encode_query, cases, args.capture_only)
        profiles[name]["passage_encoding_seconds"] = seconds
        del matrix
    _, final_vectors = read_corpus(collection)
    if (
        inventory(collection)[0] != corpus or prepared_model() != minilm_artifacts
        or not np.array_equal(final_vectors, legacy_vectors)
    ):
        raise RuntimeError("Legacy corpus, vectors or artifacts changed during evaluation")
    report = {
        "schema": 2, "kind": "uniform_exact_cosine", "capture_only": args.capture_only,
        "corpus": corpus,
        "legacy_vector_sha256": hashlib.sha256(legacy_vectors.tobytes()).hexdigest(),
        "legacy_parity_probes": parity_probes,
        "legacy_nominal_units_without_actual_source": len(legacy_units - actual_units),
        "dataset_sha256": dataset_sha256,
        "query_tokens": query_tokens,
        "query_token_limits": {"minilm": 256, "granite": granite.max_length},
        "child_layout_sha256": digest([(child.chunk.chunk_id, child.parent_ids, digest(child.chunk.content)) for child in children]),
        "child_tokens": args.child_tokens, "parent_verses": 8, "overlap_verses": 2,
        "oversized_children": sum(max(size) > args.child_tokens for size in sizes),
        "max_minilm_tokens": max(size[0] for size in sizes),
        "max_granite_tokens": max(size[1] for size in sizes),
        "granite_profile": profile, "minilm_artifacts": minilm_artifacts,
        "machine": platform.machine(), "python": platform.python_version(),
        "versions": {name: version(name) for name in ("chromadb", "numpy", "onnxruntime", "transformers", "tokenizers")},
        "git_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "git_dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], text=True).strip()),
        "batch_size": args.batch_size,
        "profiles": profiles,
        "notes": [
            "Unthresholded exact cosine: abstention is not measured; no runtime ANN or serving-model decision.",
            "Child CCC coverage denotes paragraph identity, not full paragraph text; expanded and packed stages measure parents.",
            "Query lengths include special tokens; over-limit queries are rejected before encoding.",
            "All B/C/D use identical child boundaries, sized conservatively with both enriched tokenizers.",
            "Complete parents packed under existing limits; legacy range metadata can include absent verses.",
            "Three stored-vector parity probes are sampled checks, not exhaustive encoder parity.",
            "One warm query per case; source review, official encoder parity and target Linux qualification still required.",
        ],
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    print(f"Report: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
