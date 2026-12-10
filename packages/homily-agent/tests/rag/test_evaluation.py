"""Offline evaluator checks with synthetic canonical metadata."""

import pytest

from homily_agent.rag.evaluation import accepted_candidates, evaluate, evidence_units, summarize, targets_for


def bible(start, end):
    return {"source": "Bible", "abbreviation": "Lc", "chapter": 15, "verse_start": start, "verse_end": end}


def candidate(start, end, score=0.8):
    return {"metadata": bible(start, end), "score": score}


def test_overlap_is_not_double_counted():
    case = {"judgment": "target", "targets": [bible(11, 32)]}
    result = evaluate([candidate(1, 17), candidate(16, 32)], case, cutoff=2, retrieved_k=2)
    assert result["coverage"] == 1
    assert result["complete"]
    assert result["reciprocal_rank"] == 1
    assert result["missing_units"] == []


def test_partial_coverage_and_threshold_are_separate():
    case = {"judgment": "target", "targets": [bible(11, 32)]}
    raw = [candidate(1, 17, 0.8), candidate(16, 32, 0.6)]
    accepted = accepted_candidates(raw, 0.7)
    result = evaluate(accepted, case, cutoff=2, retrieved_k=2)
    assert result["coverage"] == pytest.approx(7 / 22)
    assert not result["complete"]
    assert len(result["missing_units"]) == 15
    with pytest.raises(ValueError, match="depth"):
        evaluate(raw, case, cutoff=10, retrieved_k=2)


def test_ccc_and_bible_are_distinct():
    ccc = {"source": "CCC", "paragraph_num": 15}
    case = {"judgment": "target", "targets": [ccc]}
    result = evaluate([candidate(1, 17), {"metadata": ccc}], case, cutoff=2, retrieved_k=2)
    assert result["complete"]
    assert result["reciprocal_rank"] == 0.5


@pytest.mark.parametrize("metadata", [bible(2, 1), bible(True, 4), bible(1, 1001), {"source": "CCC"}])
def test_malformed_canonical_metadata_fails(metadata):
    with pytest.raises(ValueError):
        evidence_units(metadata)


def test_unjudged_negative_and_error_are_not_positive_misses():
    unknown = evaluate([], {"judgment": "unjudged"}, cutoff=5, retrieved_k=5)
    negative = evaluate([candidate(1, 2)], {"judgment": "negative"}, cutoff=5, retrieved_k=5)
    summary = summarize([unknown, negative, {"status": "error"}])
    assert summary["unjudged"] == summary["errors"] == summary["negative_returns"] == 1
    assert summary["mean_target_coverage"] is None
    assert summary["labeled_mrr"] is None


def test_targets_cannot_be_silently_unjudged():
    with pytest.raises(ValueError):
        targets_for({"judgment": "unjudged", "targets": [bible(1, 2)]})


def test_nonfinite_scores_are_excluded():
    assert accepted_candidates([candidate(1, 2, float("nan")), candidate(1, 2)], 0.7) == [candidate(1, 2)]
