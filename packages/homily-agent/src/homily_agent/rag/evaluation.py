"""Offline target-span evaluation; not a relevance or grounding oracle."""

import math
from collections.abc import Iterable
from typing import Any

Unit = tuple[str, str, int, int]


def _positive_int(value: Any) -> int:
    if type(value) is not int or value < 1:
        raise ValueError("Expected a positive canonical locator")
    return value


def evidence_units(metadata: dict[str, Any]) -> set[Unit]:
    """Return nominal canonical units, counting overlapping chunks only once."""
    if metadata.get("source") == "CCC":
        return {("CCC", "", 0, _positive_int(metadata.get("paragraph_num")))}
    if metadata.get("source") != "Bible":
        return set()
    book = metadata.get("abbreviation")
    if not isinstance(book, str) or not book.strip():
        raise ValueError("Missing canonical book abbreviation")
    chapter = _positive_int(metadata.get("chapter"))
    start = _positive_int(metadata.get("verse_start"))
    end = _positive_int(metadata.get("verse_end"))
    if end < start or end - start >= 1000:
        raise ValueError("Invalid or oversized canonical span")
    return {("Bible", book, chapter, verse) for verse in range(start, end + 1)}


def targets_for(case: dict[str, Any]) -> set[Unit]:
    """Validate target annotations independently of the retrieved ranking."""
    targets: set[Unit] = set()
    for locator in case.get("targets", []):
        units = evidence_units(locator)
        if not units:
            raise ValueError("Unsupported target annotation")
        targets.update(units)
    judgment = case["judgment"]
    if judgment not in {"target", "negative", "unjudged"}:
        raise ValueError("Unknown judgment")
    if (judgment == "target") != bool(targets):
        raise ValueError("Only target judgments may have nonempty targets")
    return targets


def evaluate(
    candidates: list[dict[str, Any]],
    case: dict[str, Any],
    *,
    cutoff: int,
    retrieved_k: int,
    measure_negative_returns: bool = True,
) -> dict[str, Any]:
    """Measure labeled coverage at a valid cutoff, not exhaustive relevance."""
    if not 0 < cutoff <= retrieved_k:
        raise ValueError("Cutoff exceeds retrieved candidate depth")
    targets = targets_for(case)
    if case["judgment"] == "unjudged":
        return {"judgment": "unjudged"}
    if case["judgment"] == "negative":
        return {"judgment": "negative", "returned_any": bool(candidates[:cutoff]) if measure_negative_returns else None}
    covered: set[Unit] = set()
    first_rank = None
    for rank, candidate in enumerate(candidates[:cutoff], 1):
        overlap = targets & evidence_units(candidate["metadata"])
        if overlap and first_rank is None:
            first_rank = rank
        covered.update(overlap)
    return {
        "judgment": "target",
        "coverage": len(covered) / len(targets),
        "complete": covered == targets,
        "reciprocal_rank": 1 / first_rank if first_rank else 0.0,
        "missing_units": [list(unit) for unit in sorted(targets - covered)],
    }


def accepted_candidates(
    candidates: Iterable[dict[str, Any]], threshold: float
) -> list[dict[str, Any]]:
    """Apply the legacy runtime threshold without changing candidate order."""
    if not math.isfinite(threshold):
        raise ValueError("Threshold must be finite")
    return [
        candidate
        for candidate in candidates
        if math.isfinite(candidate["score"]) and candidate["score"] >= threshold
    ]


def summarize(rows: Iterable[dict[str, Any]], *, measure_negative_returns: bool = True) -> dict[str, Any]:
    """Keep unknown judgments and errors outside positive metric denominators."""
    rows = list(rows)
    positives = [row for row in rows if row.get("judgment") == "target"]
    negatives = [row for row in rows if row.get("judgment") == "negative"]
    return {
        "judged_targets": len(positives),
        "judged_negatives": len(negatives),
        "unjudged": sum(row.get("judgment") == "unjudged" for row in rows),
        "errors": sum(row.get("status") == "error" for row in rows),
        "mean_target_coverage": (
            sum(row["coverage"] for row in positives) / len(positives) if positives else None
        ),
        "complete_targets": sum(row["complete"] for row in positives),
        "labeled_mrr": (
            sum(row["reciprocal_rank"] for row in positives) / len(positives) if positives else None
        ),
        "negative_returns": sum(row["returned_any"] for row in negatives) if measure_negative_returns else None,
    }
