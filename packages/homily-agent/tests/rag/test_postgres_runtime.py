from unittest.mock import Mock

import pytest

from homily_agent.rag.postgres_runtime import PostgresRetrieval
from homily_agent.rag.postgres_store import Release


def test_mismatched_release_never_encodes():
    store, encoder = Mock(), Mock()
    service = PostgresRetrieval(store, encoder, {"dimensions": 2})
    store.active_release.return_value = Release("release", "wrong", 2)
    with pytest.raises(ValueError, match="incompatible"):
        service.retrieve("query")
    encoder.encode_query.assert_not_called()
    store.search.assert_not_called()


def test_retrieval_pins_release_and_profile():
    store, encoder = Mock(), Mock()
    service = PostgresRetrieval(store, encoder, {"dimensions": 2})
    release = Release("release", service.profile_id, 2)
    store.active_release.return_value = release
    encoder.encode_query.return_value = [1.0, 0.0]
    store.search.return_value = []
    assert service.retrieve("query") == []
    store.search.assert_called_once_with(release, service.profile_id, [1.0, 0.0], 5, -1.0)
