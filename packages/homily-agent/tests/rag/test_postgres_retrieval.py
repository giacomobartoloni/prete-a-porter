from unittest.mock import Mock

import pytest

from homily_agent.rag.postgres_retrieval import PostgresRetrieval
from homily_agent.rag.postgres_store import Release


def test_mismatch_never_encodes():
    store = Mock()
    store.active_release.return_value = Release("r", "other", 2)
    encoder = Mock()
    service = PostgresRetrieval(store, encoder, "profile", 2)
    with pytest.raises(ValueError, match="incompatible"):
        service.retrieve("query")
    encoder.assert_not_called()
    store.search.assert_not_called()


def test_retrieval_pins_release():
    store = Mock()
    release = Release("r", "profile", 2)
    store.active_release.return_value = release
    encoder = Mock(return_value=[1, 0])
    service = PostgresRetrieval(store, encoder, "profile", 2)
    service.retrieve("query")
    encoder.assert_called_once_with("query")
    store.search.assert_called_once_with(release, "profile", [1, 0], 5, -1.0)
