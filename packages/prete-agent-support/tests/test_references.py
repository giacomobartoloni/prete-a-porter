"""The shared selector is independent of the specialist's corpus."""

import pytest
from pydantic import ValidationError

from prete_agent_support.references import SourceReference, reference_payload


def test_generic_sources_round_trip_without_domain_logic():
    selectors = [
        {"source": "manual", "locator": {"document": "installation-guide", "section": "3.2"}},
        {"source": "regulation", "locator": {"document": "GDPR", "article": 6}},
    ]
    assert reference_payload(selectors) == selectors
    assert reference_payload([]) == []
    assert reference_payload([{"source": "manual", "locator": {"page": 2.0}}]) == [
        {"source": "manual", "locator": {"page": 2}}
    ]


@pytest.mark.parametrize(
    "selector",
    [
        {"source": "", "locator": {"page": 2}},
        {"source": " ", "locator": {"page": 2}},
        {"source": "manual", "locator": {}},
        {"source": "manual", "locator": {"page": True}},
        {"source": "manual", "locator": {"page": 2.5}},
        {"source": "manual", "locator": {"page": 2**53}},
        {"source": "manual", "locator": {"page": {"$gt": 2}}},
        {"source": "manual", "locator": {" ": 2}},
        {"source": "manual", "locator": {"page": 2}, "operator": "gte"},
    ],
)
def test_reference_shape_rejects_unbounded_or_non_scalar_coordinates(selector):
    with pytest.raises(ValidationError):
        SourceReference.model_validate(selector)


def test_selection_is_bounded():
    with pytest.raises(ValidationError):
        reference_payload([{"source": "manual", "locator": {"page": n}} for n in range(9)])
