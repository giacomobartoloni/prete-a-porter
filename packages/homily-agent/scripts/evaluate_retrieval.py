"""Read-only baseline capture against an already prepared local Chroma corpus."""

import argparse
import hashlib
import json
import math
import os
import platform
import shutil
import subprocess
import time
from collections import Counter
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import chromadb
from chromadb.config import Settings
from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

from homily_agent.rag.evaluation import accepted_candidates, evaluate, evidence_units, summarize, targets_for

MODEL_FILES = (
    "config.json", "model.onnx", "special_tokens_map.json",
    "tokenizer_config.json", "tokenizer.json", "vocab.txt",
)
METADATA_KEYS = ("source", "abbreviation", "chapter", "verse_start", "verse_end", "paragraph_num")


def digest(value: Any) -> str:
    """Hash canonical JSON without exposing source bodies."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def prepared_model() -> dict[str, str]:
    """Require the locked Chroma encoder's complete extracted cache before use."""
    if version("chromadb") != "0.5.23":
        raise RuntimeError("Requalify the cache contract for this Chroma version")
    directory = ONNXMiniLM_L6_V2.DOWNLOAD_PATH / ONNXMiniLM_L6_V2.EXTRACTED_FOLDER_NAME
    paths = [directory / name for name in MODEL_FILES]
    if any(not path.is_file() or path.stat().st_size == 0 for path in paths):
        raise RuntimeError("Prepare the existing MiniLM cache separately before evaluation")
    hashes = {}
    for path in paths:
        with path.open("rb") as stream:
            hashes[path.name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return hashes


@contextmanager
def isolated_collection(corpus_dir: Path, name: str):
    """Open only a disposable copy of a quiescent input snapshot."""
    with TemporaryDirectory(prefix="rag-evaluation-") as directory:
        snapshot = Path(directory) / "corpus"
        shutil.copytree(corpus_dir, snapshot)
        client = chromadb.PersistentClient(
            path=str(snapshot),
            settings=Settings(anonymized_telemetry=False, migrations="validate"),
        )
        yield client.get_collection(name, embedding_function=None)


def inventory(collection: Any) -> tuple[dict[str, Any], set]:
    """Fingerprint a quiescent corpus; never create or change a collection."""
    count = collection.count()
    if not count:
        raise ValueError("Corpus is empty")
    records = {}
    sources = Counter()
    units: set = set()
    for offset in range(0, count, 256):
        page = collection.get(limit=256, offset=offset, include=["documents", "metadatas"])
        for identifier, body, metadata in zip(page["ids"], page["documents"], page["metadatas"], strict=True):
            if identifier in records or not isinstance(body, str) or not isinstance(metadata, dict):
                raise ValueError("Invalid or duplicate corpus record")
            records[identifier] = digest([body, metadata])
            sources[metadata.get("source", "unknown")] += 1
            units.update(evidence_units(metadata))
    if len(records) != count or collection.count() != count:
        raise ValueError("Corpus changed during inventory")
    return {"count": count, "sources": dict(sources), "sha256": digest(records)}, units


def load_cases(dataset: bytes, capture_only: bool) -> list[dict[str, Any]]:
    """Require an explicit local review before scoring draft annotations."""
    data = json.loads(dataset)
    if data["schema"] != 1 or (not capture_only and data.get("reviewed") is not True):
        raise ValueError("Review and freeze the dataset locally, or use --capture-only")
    cases = data["cases"]
    ids = set()
    for case in cases:
        if not isinstance(case["id"], str) or not case["id"] or case["id"] in ids:
            raise ValueError("Invalid or duplicate query ID")
        if not isinstance(case["query"], str) or not case["query"].strip():
            raise ValueError("Empty query")
        if not isinstance(case["category"], str) or not case["category"]:
            raise ValueError("Missing query category")
        ids.add(case["id"])
        targets_for(case)
    if not cases:
        raise ValueError("Dataset is empty")
    return cases


def capture(collection: Any, encoder: Any, query: str, k: int) -> list[dict[str, Any]]:
    """Capture real ANN candidates before thresholding, with stable IDs."""
    vector = encoder([query])[0]
    result = collection.query(query_embeddings=[vector.tolist()], n_results=k, include=["distances", "metadatas"])
    candidates = []
    for identifier, distance, metadata in zip(
        result["ids"][0], result["distances"][0], result["metadatas"][0], strict=True
    ):
        if distance is None or not math.isfinite(distance):
            continue
        metadata = {key: metadata[key] for key in METADATA_KEYS if metadata and key in metadata}
        evidence_units(metadata)
        candidates.append({"id": identifier, "score": 1.0 - distance, "metadata": metadata})
    return candidates


def main() -> int:
    """Capture a baseline on a stopped-ingestion local corpus."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus-dir", type=Path, required=True, help="Quiescent corpus snapshot")
    parser.add_argument("--collection", default="corpus")
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--capture-only", action="store_true")
    parser.add_argument("--top-k", type=int, default=int(os.getenv("RAG_TOP_K", "5")))
    parser.add_argument("--threshold", type=float, default=float(os.getenv("RAG_MIN_SIMILARITY", "0.7")))
    args = parser.parse_args()
    if args.top_k < 1 or not math.isfinite(args.threshold):
        parser.error("Require a positive candidate depth and finite threshold")
    if args.output.exists() or not (args.corpus_dir / "chroma.sqlite3").is_file():
        parser.error("Require an existing corpus and a fresh output path")
    if args.output.resolve().is_relative_to(args.corpus_dir.resolve()):
        parser.error("Output must be outside the input corpus")
    dataset = args.dataset.read_bytes()
    cases = load_cases(dataset, args.capture_only)
    artifacts = prepared_model()
    with isolated_collection(args.corpus_dir, args.collection) as collection:
        return run(args, collection, cases, hashlib.sha256(dataset).hexdigest(), artifacts)


def run(args, collection, cases, dataset_sha256, artifacts) -> int:
    if (collection.metadata or {}).get("hnsw:space") != "cosine":
        raise ValueError("Expected a cosine collection")
    corpus, units = inventory(collection)
    if not args.capture_only:
        for case in cases:
            if not targets_for(case) <= units:
                raise ValueError(f"Target metadata absent for case {case['id']}")
    encoder = ONNXMiniLM_L6_V2(preferred_providers=["CPUExecutionProvider"])
    started = time.perf_counter()
    encoder(["warmup"])
    warmup_seconds = time.perf_counter() - started
    k = min(args.top_k, corpus["count"])
    cutoffs = sorted({n for n in (5, 10, k) if n <= k})
    rows = []
    for case in cases:
        row = {"id": case["id"], "category": case["category"]}
        start = time.perf_counter()
        try:
            raw = capture(collection, encoder, case["query"], k)
            accepted = accepted_candidates(raw, args.threshold)
            row.update(status="ok", raw=raw, accepted=accepted)
            if not args.capture_only:
                row["metrics"] = {
                    str(cutoff): {
                        "raw": evaluate(raw, case, cutoff=cutoff, retrieved_k=k),
                        "accepted": evaluate(accepted, case, cutoff=cutoff, retrieved_k=k),
                    }
                    for cutoff in cutoffs
                }
        except Exception as error:
            row.update(status="error", error_type=type(error).__name__)
        row["seconds"] = time.perf_counter() - start
        rows.append(row)
    if inventory(collection)[0] != corpus or prepared_model() != artifacts:
        raise RuntimeError("Corpus or model artifacts changed during evaluation")
    summaries = {
        str(cutoff): {
            stage: summarize(
                row["metrics"][str(cutoff)][stage] if row["status"] == "ok" else row
                for row in rows
            )
            for stage in ("raw", "accepted")
        }
        for cutoff in cutoffs
    } if not args.capture_only else {}
    report = {
        "schema": 1,
        "kind": "legacy_chroma_ann",
        "git_sha": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "git_dirty": bool(subprocess.check_output(["git", "status", "--porcelain"], text=True).strip()),
        "dataset_sha256": dataset_sha256,
        "capture_only": args.capture_only,
        "corpus": corpus,
        "model": "Chroma ONNX MiniLM",
        "artifact_sha256": artifacts,
        "provider": "CPUExecutionProvider",
        "versions": {name: version(name) for name in ("chromadb", "onnxruntime", "tokenizers", "numpy")},
        "machine": platform.machine(),
        "python": platform.python_version(),
        "warmup_seconds": warmup_seconds,
        "requested_k": args.top_k,
        "retrieved_k": k,
        "threshold": args.threshold,
        "rows": rows,
        "summaries": summaries,
        "notes": [
            "Metadata span coverage is nominal, not exhaustive relevance or generation grounding.",
            "Accepted results are a filtered subset of the same ANN candidates, without refill.",
            "One warm query per case; use a quiescent snapshot and stable model cache.",
            "Unjudged cases are not negative cases; no nDCG without reviewed graded qrels.",
        ],
    }
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    print(f"Report: {args.output}")
    return int(any(row["status"] == "error" for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
