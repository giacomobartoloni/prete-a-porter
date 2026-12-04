"""Model identity and validation for local retrieval."""
import hashlib
import json
import math
from dataclasses import asdict, dataclass
from typing import Sequence


@dataclass(frozen=True)
class EmbeddingProfile:
    model: str
    revision: str
    dimensions: int
    pooling: str
    query_prefix: str = ""
    passage_prefix: str = ""
    runtime: str = "onnx-cpu"
    artifact_digest: str = ""

    def __post_init__(self) -> None:
        if not self.model or not self.revision or not self.artifact_digest:
            raise ValueError("Model, immutable revision and artifact digest are required")
        if self.dimensions <= 0:
            raise ValueError("Invalid embedding dimensions")

    @property
    def fingerprint(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()

    def normalize(self, values: Sequence[float]) -> list[float]:
        if len(values) != self.dimensions or not all(math.isfinite(v) for v in values):
            raise ValueError("Invalid embedding shape or non-finite value")
        norm = math.hypot(*values)
        if not math.isfinite(norm) or norm == 0:
            raise ValueError("Invalid embedding norm")
        return [float(v / norm) for v in values]
