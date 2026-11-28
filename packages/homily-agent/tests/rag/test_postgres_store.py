from unittest.mock import MagicMock

import pytest

from homily_agent.rag.postgres_store import PostgresStore, Release


@pytest.mark.parametrize("profile,vector", [
    ("other", [1, 0]), ("profile", [1]), ("profile", [0, 0]),
    ("profile", [float("nan"), 1]),
])
def test_invalid_query_never_connects(profile, vector):
    connect = MagicMock()
    with pytest.raises(ValueError):
        PostgresStore(connect).search(Release("release", "profile", 2), profile, vector, 5)
    connect.assert_not_called()


def test_search_binds_release_and_preserves_identity():
    connect = MagicMock()
    cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [("text", {"source": "CCC"}, 0.9, "ccc_1")]
    result = PostgresStore(connect).search(Release("release", "profile", 2), "profile", [1, 0], 5)
    sql, params = cursor.execute.call_args.args
    assert "AS MATERIALIZED" in sql
    assert params == ("release", "profile", 2, "[1.0,0.0]", -1.0, 5)
    assert result[0].chunk_id == "ccc_1"
    assert result[0].score == 0.9


def test_no_active_release_fails_closed():
    connect = MagicMock()
    cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = None
    with pytest.raises(RuntimeError, match="No validated"):
        PostgresStore(connect).active_release()
