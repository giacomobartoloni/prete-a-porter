from unittest.mock import MagicMock

import pytest

from homily_agent.rag.postgres_writer import Chunk, PostgresWriter


@pytest.mark.parametrize("vectors", [[], [[0, 0]], [[1]], [[float("nan"), 1]]])
def test_invalid_batch_never_connects(vectors):
    connect = MagicMock()
    with pytest.raises(ValueError):
        PostgresWriter(connect).stage("corpus", "release", {"dimensions": 2}, 2,
                                     [Chunk("id", "text", {})], vectors)
    connect.assert_not_called()


def test_stage_does_not_activate():
    connect = MagicMock()
    cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = None
    fingerprint = PostgresWriter(connect).stage(
        "corpus", "release", {"dimensions": 2}, 2, [Chunk("id", "text", {})], [[1, 0]]
    )
    assert len(fingerprint) == 64
    assert all("active_release" not in str(call) for call in cursor.method_calls)
    assert cursor.executemany.call_count == 2
