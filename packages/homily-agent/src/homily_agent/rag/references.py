"""Strict canonical locators for the locally indexed Bible and Catechism."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from prete_agent_support.references import MAX_REFERENCES, SourceReference

from homily_agent.rag.bible_parser import BOOK_METADATA
from homily_agent.rag.retrieval import MetadataFilter, RetrievalService, RetrievedDocument

_ABBREVIATIONS = frozenset(meta["abb"] for meta in BOOK_METADATA.values())
_BIBLE_LOOKUP_LIMIT = 32
_CCC_LOOKUP_LIMIT = 5


def _positive(value: int) -> bool:
    return type(value) is int and 1 <= value <= 999999


@dataclass(frozen=True)
class BibleReference:
    """One bounded interval in a single canonical chapter."""

    abbreviation: str
    chapter: int
    verse_start: int
    verse_end: int

    def __post_init__(self) -> None:
        if (
            self.abbreviation not in _ABBREVIATIONS
            or not all(_positive(value) for value in (self.chapter, self.verse_start, self.verse_end))
            or not 0 <= self.verse_end - self.verse_start < 1000
        ):
            raise ValueError("Invalid canonical Bible interval")


@dataclass(frozen=True)
class CatechismReference:
    """One numbered paragraph."""

    paragraph: int

    def __post_init__(self) -> None:
        if not _positive(self.paragraph):
            raise ValueError("Invalid Catechism paragraph")


Reference = BibleReference | CatechismReference


def resolve_selection(selection: Iterable[SourceReference]) -> tuple[Reference, ...]:
    """Validate the specialist's logical coordinates, not arbitrary metadata filters."""
    found: dict[Reference, None] = {}
    for index, item in enumerate(selection):
        if index >= MAX_REFERENCES:
            raise ValueError("Too many references")
        locator = item.locator
        if item.source == "Bible" and set(locator) == {"book", "chapter", "verse_start", "verse_end"}:
            reference: Reference = BibleReference(
                locator["book"], locator["chapter"], locator["verse_start"], locator["verse_end"]
            )
        elif item.source == "CCC" and set(locator) == {"paragraph"}:
            reference = CatechismReference(locator["paragraph"])
        else:
            raise ValueError("Unsupported source or locator shape")
        found[reference] = None
    return tuple(found)


def metadata_reference(metadata: dict) -> Reference | None:
    """Return a validated locator for actual stored metadata, not requested text."""
    try:
        if metadata.get("source") == "Bible":
            return BibleReference(
                metadata["abbreviation"], metadata["chapter"], metadata["verse_start"], metadata["verse_end"]
            )
        if metadata.get("source") == "CCC":
            return CatechismReference(metadata["paragraph_num"])
    except (KeyError, TypeError, ValueError):
        return None
    return None


def source_label(reference: Reference) -> str:
    """Format the actual evidence range, including legacy overlap."""
    if isinstance(reference, CatechismReference):
        return f"CCC §{reference.paragraph}"
    span = str(reference.verse_start)
    if reference.verse_end != reference.verse_start:
        span += f"-{reference.verse_end}"
    return f"Bible {reference.abbreviation} {reference.chapter},{span}"


def nominal_coverage(
    requested: Reference, actual: Iterable[Reference],
) -> tuple[Literal["complete", "partial", "not_found"], tuple[int, ...]]:
    """Compare actual whole-source locators; metadata cannot prove verse text."""
    if isinstance(requested, CatechismReference):
        return ("complete" if requested in actual else "not_found"), ()
    expected = set(range(requested.verse_start, requested.verse_end + 1))
    covered: set[int] = set()
    for locator in actual:
        if (
            isinstance(locator, BibleReference)
            and locator.abbreviation == requested.abbreviation
            and locator.chapter == requested.chapter
        ):
            covered.update(
                range(max(requested.verse_start, locator.verse_start), min(requested.verse_end, locator.verse_end) + 1)
            )
    missing = tuple(sorted(expected - covered))
    return ("not_found" if not covered else "partial" if missing else "complete"), missing


@dataclass(frozen=True)
class ReferenceLookupResult:
    """Stored evidence and nominal coverage of the requested canonical locator."""

    documents: tuple[RetrievedDocument, ...]
    status: Literal["complete", "partial", "not_found"]
    missing_verses: tuple[int, ...] = ()


def resolve_reference(retrieval: RetrievalService, reference: Reference) -> ReferenceLookupResult:
    """Resolve canonical metadata through the generic exact lookup primitive."""
    if isinstance(reference, BibleReference):
        filters = [
            MetadataFilter("source", "eq", "Bible"),
            MetadataFilter("abbreviation", "eq", reference.abbreviation),
            MetadataFilter("chapter", "eq", reference.chapter),
            MetadataFilter("verse_start", "lte", reference.verse_end),
            MetadataFilter("verse_end", "gte", reference.verse_start),
        ]
        limit = _BIBLE_LOOKUP_LIMIT
    elif isinstance(reference, CatechismReference):
        filters = [
            MetadataFilter("source", "eq", "CCC"),
            MetadataFilter("paragraph_num", "eq", reference.paragraph),
        ]
        limit = _CCC_LOOKUP_LIMIT
    else:
        raise TypeError("Unsupported reference type")

    documents = retrieval.lookup(filters, limit=limit)
    locators: list[Reference] = []
    for document in documents:
        actual = metadata_reference(document.metadata)
        if isinstance(reference, BibleReference) and isinstance(actual, BibleReference):
            if (
                actual.abbreviation != reference.abbreviation
                or actual.chapter != reference.chapter
                or actual.verse_start > reference.verse_end
                or actual.verse_end < reference.verse_start
            ):
                raise ValueError("Canonical source outside requested range")
        elif actual is None or actual != reference:
            raise ValueError("Canonical source metadata mismatch")
        locators.append(actual)

    ordered = sorted(
        documents,
        key=lambda doc: (doc.metadata.get("verse_start", 0), doc.metadata.get("verse_end", 0), doc.chunk_id or ""),
    )
    status, missing = nominal_coverage(reference, locators)
    return ReferenceLookupResult(tuple(ordered), status, missing)
