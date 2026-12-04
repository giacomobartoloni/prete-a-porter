import pytest

from homily_agent.rag.vector_profile import EmbeddingProfile


def profile(model="granite"):
    return EmbeddingProfile(model, "revision", 2, "cls", artifact_digest="digest")


def test_fingerprint_separates_same_dimension_models():
    assert profile().fingerprint == profile().fingerprint
    assert profile().fingerprint != profile("jina").fingerprint


def test_normalization():
    assert profile().normalize([3, 4]) == pytest.approx([0.6, 0.8])


@pytest.mark.parametrize("vector", [[0, 0], [1], [float("nan"), 1], [float("inf"), 1]])
def test_invalid_vectors(vector):
    with pytest.raises(ValueError):
        profile().normalize(vector)
