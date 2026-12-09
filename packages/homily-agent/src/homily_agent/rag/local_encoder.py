"""Offline candidate encoders; artifacts must be prepared and verified externally."""
import hashlib
import math
from pathlib import Path
from threading import Lock


MODELS = {
    "ibm-granite/granite-embedding-97m-multilingual-r2": (384, "cls", "", ""),
    "jinaai/jina-embeddings-v5-text-nano-retrieval": (768, "last", "Query: ", "Document: "),
}


class LocalEncoder:
    def __init__(self, directory: Path, profile: dict):
        model = profile["model"]
        if model not in MODELS:
            raise ValueError("Unsupported local model")
        dimensions, pooling, query_prefix, passage_prefix = MODELS[model]
        if (profile["dimensions"], profile["pooling"], profile["query_prefix"],
                profile["passage_prefix"]) != (dimensions, pooling, query_prefix, passage_prefix):
            raise ValueError("Model profile does not match retrieval settings")
        if profile.get("runtime") != "onnx-cpu":
            raise ValueError("Unsupported runtime")
        revision = profile.get("revision", "")
        if len(revision) != 40 or any(c not in "0123456789abcdef" for c in revision):
            raise ValueError("Immutable model revision required")
        max_length = profile["max_length"]
        if type(max_length) is not int or not 1 <= max_length <= 8192:
            raise ValueError("Invalid token limit")
        if model.startswith("jinaai/") and profile.get("license_approved") is not True:
            raise ValueError("Jina license clearance required")
        root = directory.resolve(strict=True)
        artifacts = profile["artifacts"]
        if not isinstance(artifacts, dict) or not artifacts:
            raise ValueError("Artifact manifest required")
        actual = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
        if actual != set(artifacts):
            raise ValueError("Unexpected or missing model artifacts")
        for name, digest in artifacts.items():
            path = root / name
            if not path.resolve().is_relative_to(root) or path.is_symlink():
                raise ValueError("Unsafe artifact path")
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                    raise ValueError("Artifact checksum mismatch")
        import onnxruntime as ort
        from transformers import AutoTokenizer

        self.tokenizer = AutoTokenizer.from_pretrained(str(root), local_files_only=True, trust_remote_code=False)
        model_file = profile["onnx_file"]
        if model_file not in artifacts:
            raise ValueError("ONNX file missing from manifest")
        self.session = ort.InferenceSession(str(root / model_file), providers=["CPUExecutionProvider"])
        self.output = profile["output_name"]
        self.dimensions = dimensions
        self.pooling = pooling
        self.query_prefix = query_prefix
        self.passage_prefix = passage_prefix
        self.max_length = max_length
        self.lock = Lock()

    def _encode(self, texts: list[str], prefix: str) -> list[list[float]]:
        if not texts:
            return []
        import numpy as np

        with self.lock:
            tokens = self.tokenizer([prefix + t for t in texts], padding=True, truncation=True,
                                    max_length=self.max_length, return_tensors="np")
            inputs = {item.name: tokens[item.name] for item in self.session.get_inputs()}
            hidden = self.session.run([self.output], inputs)[0]
            if hidden.ndim != 3 or hidden.shape[:2] != tokens["attention_mask"].shape:
                raise ValueError("Expected token-level ONNX output")
            if self.pooling == "cls":
                rows = hidden[:, 0, :]
            else:
                mask = tokens["attention_mask"]
                last = np.where(mask != 0, np.arange(mask.shape[1]), -1).max(axis=1)
                if (last < 0).any():
                    raise ValueError("Empty token sequence")
                rows = hidden[np.arange(len(texts)), last, :]
        result = []
        for row in rows:
            vector = [float(v) for v in row]
            norm = math.hypot(*vector)
            if len(vector) != self.dimensions or not math.isfinite(norm) or norm == 0:
                raise ValueError("Invalid model output")
            result.append([v / norm for v in vector])
        return result

    def encode_query(self, text: str) -> list[float]:
        return self._encode([text], self.query_prefix)[0]

    def encode_passages(self, texts: list[str]) -> list[list[float]]:
        return self._encode(texts, self.passage_prefix)
