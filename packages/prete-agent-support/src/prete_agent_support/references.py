"""Bounded logical source references shared by callers and specialist agents.

The envelope deliberately contains no corpus names, metadata operators, or
storage-specific fields. The receiving specialist validates locator semantics.
"""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

MAX_REFERENCES = 8
_MAX_SAFE_INTEGER = 2**53 - 1
Identifier = Annotated[str, Field(strict=True, min_length=1, max_length=64)]
LocatorValue = (
    Annotated[str, Field(strict=True, min_length=1, max_length=256)]
    | Annotated[int, Field(strict=True, ge=-_MAX_SAFE_INTEGER, le=_MAX_SAFE_INTEGER)]
)


class SourceReference(BaseModel):
    """A logical source identifier and its domain-defined coordinates."""

    model_config = ConfigDict(extra="forbid")
    source: Identifier
    locator: dict[Identifier, LocatorValue] = Field(min_length=1, max_length=8)

    @field_validator("locator", mode="before")
    @classmethod
    def restore_integral_coordinates(cls, value: object) -> object:
        # A2A protobuf Value encodes JSON integers as doubles.
        if isinstance(value, dict):
            return {
                key: int(item) if type(item) is float and item.is_integer() and abs(item) <= _MAX_SAFE_INTEGER else item
                for key, item in value.items()
            }
        return value

    @field_validator("source")
    @classmethod
    def validate_source(cls, value: str) -> str:
        if not value.strip() or value != value.strip():
            raise ValueError("Invalid source identifier")
        return value

    @field_validator("locator")
    @classmethod
    def validate_locator(cls, value: dict[str, str | int]) -> dict[str, str | int]:
        if any(not key.strip() or key != key.strip() for key in value):
            raise ValueError("Invalid coordinate name")
        if any(isinstance(item, str) and not item.strip() for item in value.values()):
            raise ValueError("Blank coordinate")
        return value


ReferenceSelection = Annotated[list[SourceReference], Field(max_length=MAX_REFERENCES)]
REFERENCE_SELECTION = TypeAdapter(ReferenceSelection)


def reference_payload(value: object) -> list[dict]:
    """Validate and serialize a complete selection without interpreting its domain."""
    return REFERENCE_SELECTION.dump_python(REFERENCE_SELECTION.validate_python(value), mode="json")
