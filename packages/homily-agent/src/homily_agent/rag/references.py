"""Strict canonical locators for the locally indexed Bible and Catechism."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from typing import Literal

from homily_agent.rag.bible_parser import BOOK_METADATA
from homily_agent.rag.retrieval import MetadataFilter, RetrievalService, RetrievedDocument

_ABBREVIATIONS = frozenset(meta["abb"] for meta in BOOK_METADATA.values())
_ALIASES = {value.casefold(): value for value in _ABBREVIATIONS}
_ALIASES.update({name.casefold(): meta["abb"] for name, meta in BOOK_METADATA.items()})
_ALIASES.update({
    "genesi": "Gen", "esodo": "Es", "giona": "Gn", "salmi": "Sal",
    "isaia": "Is", "matteo": "Mt", "marco": "Mc", "luca": "Lc",
    "giovanni": "Gv", "atti": "At", "romani": "Rm",
})
# Some liturgical sources abbreviate Genesis as Gn; our index uses Gn for Jonah.
# Require the unambiguous full name or Gen rather than guess the intended book.
_ALIASES.pop("gn")
_VERSE_SPAN = r"([0-9]{1,6})\s*[:,]\s*([0-9]{1,6})(?:\s*[-–—]\s*([0-9]{1,6}))?"
_BIBLE = re.compile(r"(.+?)\s+" + _VERSE_SPAN)
_CCC = re.compile(r"(?:CCC|Catechismo)\s*§?\s*([0-9]{1,6})", re.IGNORECASE)
_BOOK_NAMES = "|".join(re.escape(name) for name in sorted(_ALIASES, key=lambda name: (-len(name), name)))
# Reject a supported prefix of an unsupported range, list or suffixed verse.
_INLINE_REFERENCE = re.compile(
    rf"(?<!\w)(?:{_CCC.pattern}|(?:{_BOOK_NAMES})\s+{_VERSE_SPAN})"
    r"(?!\w|\s*[-–—/]|\s*[,.:;]\s*[0-9])",
    re.IGNORECASE,
)
_MAX_REFERENCES = 8
_MAX_ITEMS = 32
_BIBLE_LOOKUP_LIMIT = 32
_CCC_LOOKUP_LIMIT = 5


def _positive(value: int) -> bool:
    return type(value) is int and value > 0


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


def parse_reference(text: str) -> Reference | None:
    """Recognize a complete supported locator, never a partial match in prose."""
    text = " ".join(text.strip().split())
    match = _CCC.fullmatch(text)
    try:
        if match:
            return CatechismReference(int(match[1]))
        match = _BIBLE.fullmatch(text)
        if match:
            abbreviation = _ALIASES.get(match[1].casefold())
            if abbreviation:
                return BibleReference(abbreviation, int(match[2]), int(match[3]), int(match[4] or match[3]))
    except ValueError:
        return None
    return None


def extract_references(
    values: Iterable[str], *, instructions: str | None = None,
) -> tuple[Reference, ...]:
    """Prioritize structured locators; optionally discover explicit prose mentions.

    A mention is a retrieval candidate, not proof of affirmative user intent.
    """
    candidates: list[str] = []
    for value in islice(values, _MAX_ITEMS):
        if len(value) <= 1024:
            candidates.append(value)
            candidates.extend(re.findall(r"\(([^()]*)\)", value))
    if instructions and len(instructions) <= 4000:
        candidates.extend(match.group() for match in _INLINE_REFERENCE.finditer(" ".join(instructions.split())))

    found: dict[Reference, None] = {}
    for candidate in candidates:
        reference = parse_reference(candidate)
        if reference is not None:
            found[reference] = None
            if len(found) == _MAX_REFERENCES:
                break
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
