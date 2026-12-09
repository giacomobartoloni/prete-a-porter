"""
Tool definitions for Chat Orchestrator.

Defines tool functions for the chat orchestrator including:
- Date/calendar tools
- Liturgical data retrieval via A2A protocol
- Homily generation via A2A protocol
"""

import json
import os
import asyncio
import logging
import re
from datetime import datetime, timedelta
from typing import Dict, Any, Optional
from langchain_core.tools import tool

from prete_agent_support.references import ReferenceSelection, reference_payload

from chat_core import remote_agents

logger = logging.getLogger(__name__)


def _parse_llm_json(text: str, *, field_name: str) -> dict:
    """Parse JSON string from LLM, handling single quotes via ast.literal_eval."""
    if not text or not text.strip():
        logger.warning("Missing LLM JSON for %s, returning empty dict", field_name)
        return {}
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    import ast
    try:
        result = ast.literal_eval(text)
        if isinstance(result, dict):
            return result
    except (ValueError, SyntaxError, MemoryError):
        pass
    logger.warning("Failed to parse LLM JSON for %s, returning empty dict", field_name)
    return {}


def _apply_spoken_duration(preferences: dict, *, source_text: str | None = None) -> dict:
    """Use a clearly global word count or homily duration as the target length."""
    updated = dict(preferences)
    instructions = source_text if source_text is not None else updated.get("instructions")
    if not isinstance(instructions, str):
        return updated

    constraints = _explicit_word_constraints(instructions)
    if constraints:
        maximum = constraints.get("max_word_count")
        count = constraints.get("target_word_count", maximum)
        if count is not None and 50 <= count <= 3000:
            updated["target_word_count"] = count
        if maximum is not None:
            # Keep even an out-of-range explicit cap so domain validation rejects
            # it instead of silently generating more words than requested.
            updated["max_word_count"] = maximum
        elif source_text is not None:
            updated.pop("max_word_count", None)
        return updated

    minutes = _explicit_homily_duration(instructions)
    if minutes is not None and 50 / 120 <= minutes <= 3000 / 120:
        updated["target_word_count"] = round(minutes * 120)
        if source_text is not None:
            updated.pop("max_word_count", None)
    return updated


_COUNT = r"(\d{1,3}(?:[.,]\d{3})|\d{1,4})"
_WORD_UNIT = r"(?:parole|words)\b"
_SUBPART_REQUEST_TEXT = (
    r"(?:preghiera|prayer|introduzione|introduction|conclusione|conclusion|sezione|section|"
    r"paragrafo|paragraph|citazione|citazioni|citation|citations|quote|quotes|esempio|example|"
    r"parabola|parable|metafora|metaphor|riflessione|reflection|applicazione|application)"
)
_SUBPART_REQUEST = re.compile(rf"\b{_SUBPART_REQUEST_TEXT}\b", re.IGNORECASE)
_STRUCTURAL_SUBPART_REQUEST = re.compile(
    r"\b(?:preghiera|prayer|introduzione|introduction|conclusione|conclusion|sezione|section|"
    r"paragrafo|paragraph|citazione|citazioni|citation|citations|quote|quotes)\b",
    re.IGNORECASE,
)
_HOMILY_REQUEST = re.compile(r"\b(?:omelia|homily)\b", re.IGNORECASE)


def _word_count_value(value: str) -> int:
    return int(re.sub(r"[.,]", "", value))


def _explicit_word_constraints(text: str) -> dict[str, int]:
    """Extract global targets and hard maxima, excluding subpart constraints."""
    constraints: dict[str, int] = {}
    clauses = re.split(r"(?<!\d)[,;.!?]|[,;.!?](?!\d)", text)
    for clause in clauses:
        if not clause.strip():
            continue
        patterns = (
            rf"\b(?:massimo|al massimo|max(?:imum)?|non oltre|no more than|senza superare|non superare)\s+(?:di\s*)?{_COUNT}\s*{_WORD_UNIT}",
            rf"\b(?:{_COUNT})\s*{_WORD_UNIT}\s+(?:totali|in totale|total)\b",
            rf"\b(?:omelia|homily)\b\s+(?:per\s+(?:i\s+|the\s+)?(?:bambini|children|kids|ragazzi|youth|adulti|adults)\s+)?(?:di|da|in|of)?\s*{_COUNT}\s*{_WORD_UNIT}",
        )
        for index, pattern in enumerate(patterns):
            for match in re.finditer(pattern, clause, re.IGNORECASE):
                if _is_subpart_word_constraint(clause, match.start(), match.end()):
                    continue
                count = _word_count_value(match.group(1))
                if index == 0:
                    constraints["max_word_count"] = min(count, constraints.get("max_word_count", count))
                else:
                    constraints.setdefault("target_word_count", count)

    # A bare count is global when it follows a homily duration as its own clause.
    for previous, clause in zip(clauses, clauses[1:]):
        if not _HOMILY_DURATION_RE.search(previous):
            continue
        match = re.fullmatch(rf"\s*{_COUNT}\s*{_WORD_UNIT}\s*", clause, re.IGNORECASE)
        if match:
            constraints.setdefault("target_word_count", _word_count_value(match.group(1)))
    return constraints


def _is_subpart_word_constraint(clause: str, start: int, end: int) -> bool:
    """Exclude a count scoped to a named homily part while keeping later global limits."""
    before = clause[:start]
    after = clause[end:]
    previous_subparts = list(_SUBPART_REQUEST.finditer(before))
    previous_homilies = list(_HOMILY_REQUEST.finditer(before))
    if previous_subparts and (
        not previous_homilies or previous_subparts[-1].start() > previous_homilies[-1].start()
    ):
        subpart = previous_subparts[-1]
        connector = before[subpart.end() :]
        connector_words = re.findall(r"\b[\w'-]+\b", connector.casefold())
        local_link = re.search(
            r"\b(?:di|da|con|per|for|of|with|usa|use|dedica|dedicate|al|alla|ai|alle|"
            r"massimo|max|maximum)\s*$",
            connector,
            re.I,
        )
        local_prefix = re.search(
            r"\b(?:per|for|in|to)\s+(?:(?:il|lo|la|l['’]|the|a|an)\s*)?$",
            before[: subpart.start()],
            re.I,
        )
        global_bound = re.match(
            r"\s*(?:senza\s+superare|non\s+superare|non\s+oltre|no\s+more\s+than)\b",
            clause[start:],
            re.I,
        )
        explicit_section = _STRUCTURAL_SUBPART_REQUEST.fullmatch(subpart.group())
        if len(connector_words) <= 8 and not {"omelia", "homily", "parole", "words"}.intersection(
            connector_words
        ) and not re.search(r"\d", connector) and (
            local_prefix or ((not connector_words or local_link) and (not global_bound or explicit_section))
        ):
            return True

    scope_after = re.match(
        rf"\s*(?:(?:soltanto|solo|only)\s+)?"
        rf"(?:(?:in\s+totale|in\s+total|totale|totali|total|overall|complessiv[ei])\s+)?"
        rf"(?:(?:per|for|in|within|of|to|nel|nella|nei|nelle|del|della|delle|dei|al|alla|ai|alle)\s+|"
        rf"(?:all|nell)['’])"
        rf"(?:(?:il|lo|la|l['’]|the|a|an)\s*)?"
        rf"(?:(?:sola|solo|only|finale|final)\s+)?{_SUBPART_REQUEST_TEXT}\b",
        after,
        re.IGNORECASE,
    )
    return scope_after is not None


_HOMILY_DURATION_RE = re.compile(
    r"\b(?:omelia|homily)\b\s+(?:per\s+(?:i\s+|the\s+)?(?:bambini|children|kids|ragazzi|youth|adulti|adults)\s+)?(?:di|da|of)?\s*(\d+(?:[.,]\d+)?)\s*(?:minuto|minuti|minute|minutes|min)\b"
    r"|\b(\d+(?:[.,]\d+)?)\s*-?\s*(?:minuto|minuti|minute|minutes|min)\s+(?:per\s+(?:i\s+|the\s+)?(?:bambini|children|kids|ragazzi|youth|adulti|adults)\s+)?(?:omelia|homily)\b",
    re.IGNORECASE,
)


def _explicit_homily_duration(text: str) -> float | None:
    """Parse only durations attached directly to an omelia/homily request."""
    match = _HOMILY_DURATION_RE.search(text)
    if not match:
        return None
    raw = next(group for group in match.groups() if group is not None)
    return float(raw.replace(",", "."))


_READING_KEYS = [("first_reading", "First"), ("psalm", "Psalm"), ("second_reading", "Second"), ("gospel", "Gospel")]
_REQUIRED_READING_KEYS = ("first_reading", "psalm", "gospel")
_METADATA_KEYS = ("date", "occasion", "season", "color", "year_cycle", "sunday_or_weekday")
_YEAR_CYCLES = {"A", "B", "C"}
_WEEKDAY_KINDS = {"Sunday", "Weekday"}
_OCCASION_ALIASES = {
    "sunday": "mass",
    "weekday": "mass",
    "daily": "mass",
}
_CANONICAL_OCCASIONS = frozenset({"mass", "marriage", "baptism", "funeral"})


def canonicalize_occasion(value: Any) -> str:
    """Normalize sunday/weekday/daily to mass; reject unknown occasions."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValueError("liturgical occasion is required")
    if not isinstance(value, str):
        raise ValueError(f"invalid liturgical occasion type: {type(value).__name__}")
    normalized = value.strip().lower()
    normalized = _OCCASION_ALIASES.get(normalized, normalized)
    if normalized not in _CANONICAL_OCCASIONS:
        raise ValueError(f"unknown liturgical occasion: {value}")
    return normalized


def resolve_request_occasion(
    method_occasion: Any,
    *nested_occasions: Any,
    payload_occasion: Any = None,
    metadata_occasion: Any = None,
) -> str:
    """Resolve method and every explicit nested occasion to one canonical value.

    Absent nested values inherit the canonical method occasion. Every explicit
    value across outer/data/readings/metadata must agree after alias normalization.
    """
    canonical = canonicalize_occasion(method_occasion)
    values = list(nested_occasions)
    if payload_occasion is not None:
        values.append(payload_occasion)
    if metadata_occasion is not None:
        values.append(metadata_occasion)
    for raw in values:
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            continue
        nested = canonicalize_occasion(raw)
        if nested != canonical:
            raise ValueError(
                f"liturgical occasion conflict: method={canonical} nested={nested}"
            )
    return canonical


def _nonblank_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _reading_fields_complete(reading: Optional[dict]) -> bool:
    """Require nonblank string reference and text."""
    if not isinstance(reading, dict):
        return False
    return _nonblank_string(reading.get("reference")) and _nonblank_string(
        reading.get("text")
    )


def _reading_text_missing(reading: Optional[dict]) -> bool:
    return reading is not None and not _reading_fields_complete(reading)


def _references_match(selected: Optional[str], fetched: Optional[str]) -> bool:
    if not selected or not fetched:
        return False
    return selected.strip() == fetched.strip()


def _required_reading_keys(mapped: dict, occasion: str) -> tuple[str, ...]:
    if occasion != "mass":
        return _REQUIRED_READING_KEYS
    metadata = mapped.get("metadata")
    kind = mapped.get("_sunday_or_weekday")
    if kind not in _WEEKDAY_KINDS:
        kind = metadata.get("sunday_or_weekday") if isinstance(metadata, dict) else None
    if kind in _WEEKDAY_KINDS:
        sunday = kind == "Sunday"
    else:
        try:
            sunday = datetime.fromisoformat(mapped.get("date", "")).weekday() == 6
        except (TypeError, ValueError):
            sunday = False
    return _REQUIRED_READING_KEYS + (("second_reading",) if sunday else ())


def _required_readings_complete(mapped: dict, occasion: str = "mass") -> bool:
    for key in _required_reading_keys(mapped, occasion):
        if not _reading_fields_complete(mapped.get(key)):
            return False
    return True


def _explicit_occasions_from_payload(liturgical_data: Any) -> list[Any]:
    """Collect every explicit occasion across outer/data/readings/metadata.

    Incomplete metadata may later be dropped; occasions must still be validated
    against the method. No first-wins masking of nested conflicts.
    """
    found: list[Any] = []
    if not isinstance(liturgical_data, dict):
        return found

    stack: list[Any] = [liturgical_data]
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        node_id = id(node)
        if node_id in seen:
            continue
        seen.add(node_id)
        raw = node.get("occasion")
        if raw is not None and (not isinstance(raw, str) or raw.strip()):
            found.append(raw)
        meta = node.get("metadata")
        if isinstance(meta, dict):
            meta_occ = meta.get("occasion")
            if meta_occ is not None and (
                not isinstance(meta_occ, str) or meta_occ.strip()
            ):
                found.append(meta_occ)
        for child_key in ("data", "readings"):
            child = node.get(child_key)
            if isinstance(child, dict):
                stack.append(child)
    return found


def _normalize_reading(reading: Any, reading_type: str) -> Optional[dict]:
    """Coerce a reading into the {reference, text, type} shape the homily agent validates.

    ``None`` means genuinely absent (eligible for recovery). Present-but-invalid
    shapes (blank/non-string reference, non-object non-string values) raise
    ``ValueError`` so callers reject instead of silently dropping the key.
    Bare nonblank strings remain valid reference-only input for text recovery.
    """
    if reading is None:
        return None

    if isinstance(reading, str):
        if not reading.strip():
            raise ValueError(f"invalid {reading_type}: blank reference")
        return {"reference": reading, "text": "", "type": reading_type}

    if not isinstance(reading, dict):
        raise ValueError(
            f"invalid {reading_type}: unsupported type {type(reading).__name__}"
        )

    normalized = dict(reading)
    normalized.setdefault("type", reading_type)
    normalized.setdefault("text", "")
    if "reference" in normalized:
        reference = normalized["reference"]
    elif "ref" in normalized:
        reference = normalized["ref"]
    else:
        raise ValueError(f"invalid {reading_type}: missing reference")
    if not isinstance(reference, str) or not reference.strip():
        raise ValueError(f"invalid {reading_type}: bad reference")
    normalized["reference"] = reference
    return normalized


def _normalize_metadata(metadata: Any, date: Any, occasion: Any) -> Optional[dict]:
    """Return a LiturgicalMetadata-shaped dict, or None so the homily agent applies its default."""
    if not isinstance(metadata, dict):
        return None

    normalized = dict(metadata)
    normalized.setdefault("date", date)
    normalized.setdefault("occasion", occasion)
    if not all(normalized.get(key) for key in _METADATA_KEYS):
        logger.warning(f"Dropping incomplete liturgical metadata: {metadata}")
        return None
    if normalized["year_cycle"] not in _YEAR_CYCLES or normalized["sunday_or_weekday"] not in _WEEKDAY_KINDS:
        logger.warning(f"Dropping non-conforming liturgical metadata: {metadata}")
        return None
    return normalized


def _has_top_level_readings(data: dict) -> bool:
    """True when any reading sits directly on the object.

    Checking only ``first_reading`` mis-classified partial payloads — the LLM
    may omit a reading it has no content for, which sent the whole object down
    the nested-readings branch and silently dropped everything.
    """
    return any(key in data for key, _ in _READING_KEYS)


def _map_liturgical_data(liturgical_data: dict) -> dict:
    """Map liturgy agent response to LiturgicalReading format expected by homily agent.
    
    Handles three formats:
    - Already in LiturgicalReading format (readings at top level)
    - Nested under "data" key (from A2A response wrapper)
    - Nested under "readings" key (from liturgy agent contract)

    In every case each reading is normalized into the {reference, text, type} object the
    homily agent validates.
    """
    inner = liturgical_data if _has_top_level_readings(liturgical_data) else liturgical_data.get("data", liturgical_data)
    if not isinstance(inner, dict):
        inner = liturgical_data
    nested = inner.get("readings")
    readings = nested if isinstance(nested, dict) else inner

    mapped = {
        "date": inner.get("date") or readings.get("date"),
        "occasion": inner.get("occasion") or readings.get("occasion"),
        "metadata": inner.get("metadata") or readings.get("metadata"),
    }
    for key, reading_type in _READING_KEYS:
        reading = _normalize_reading(readings.get(key), reading_type)
        if reading:
            mapped[key] = reading

    metadata = _normalize_metadata(mapped.get("metadata"), mapped.get("date"), mapped.get("occasion"))
    if metadata:
        mapped["metadata"] = metadata
    else:
        raw_metadata = mapped.get("metadata")
        raw_kind = raw_metadata.get("sunday_or_weekday") if isinstance(raw_metadata, dict) else None
        if isinstance(raw_kind, str) and raw_kind in _WEEKDAY_KINDS:
            # Retain valid day context even when other metadata fields are unusable.
            mapped["_sunday_or_weekday"] = raw_kind
        mapped.pop("metadata", None)

    return mapped


async def _with_full_reading_texts(mapped: dict, occasion: str) -> dict:
    """Recover missing/absent required readings without substituting selections.

    Absent required keys are filled from fresh data. Present incomplete readings
    are filled only when the fetched reference matches. Absent optional readings
    (e.g. weekday second reading) stay absent and are never invented. Complete
    selections are preserved.
    """
    incomplete_keys: list[str] = []
    required_keys = _required_reading_keys(mapped, occasion)
    for key, _ in _READING_KEYS:
        reading = mapped.get(key)
        if key in required_keys:
            if reading is None or not _reading_fields_complete(reading):
                incomplete_keys.append(key)
        elif _reading_text_missing(reading):
            incomplete_keys.append(key)
    if not incomplete_keys or not mapped.get("date"):
        return mapped

    try:
        result = await request_liturgical_data(occasion, mapped["date"])
        if result.get("error") or result.get("status") == "error":
            return mapped
        fresh = _map_liturgical_data(result)
        if occasion == "mass" and not any(key in mapped for key, _ in _READING_KEYS):
            # Date-only recovery must use the exact complete successful retrieval.
            if result.get("status") != "success" or fresh.get("date") != mapped["date"]:
                return mapped
            return fresh if _required_readings_complete(fresh, occasion) else mapped
    except Exception as e:
        logger.warning(f"Could not re-fetch readings to fill missing texts: {e}")
        return mapped

    recovered: list[str] = []
    for key in incomplete_keys:
        selected = mapped.get(key)
        fetched = fresh.get(key)
        if not _reading_fields_complete(fetched):
            continue
        if selected is None:
            # Absent required key: adopt the complete fetched reading.
            mapped[key] = dict(fetched)
            recovered.append(key)
            continue
        if not _references_match(selected.get("reference"), fetched.get("reference")):
            logger.warning(
                "Refusing liturgical recovery for %s: selected=%r fetched=%r",
                key,
                selected.get("reference"),
                fetched.get("reference"),
            )
            continue
        filled = dict(selected)
        filled["text"] = fetched["text"]
        filled["reference"] = fetched["reference"]
        filled.setdefault("type", fetched.get("type"))
        mapped[key] = filled
        recovered.append(key)

    if not mapped.get("metadata") and fresh.get("metadata"):
        mapped["metadata"] = fresh["metadata"]
    if recovered:
        logger.info(
            "Recovered reading texts from the liturgy agent for: %s",
            ", ".join(recovered),
        )
    return mapped


# ── Date tools ──────────────────────────────────────────


@tool
def get_current_date(**kwargs: object) -> str:
    """Get the current date and time in a human-readable format.

    Args:
        **kwargs: Arbitrary keyword arguments (ignored).

    Returns:
        str: The current date and time as a formatted string.
    """
    now = datetime.now()
    return now.strftime("%A, %B %d, %Y at %I:%M %p")


@tool
def calculate_date(query: str) -> str:
    """Calculate dates based on natural language queries.

    Handles 'next Sunday', 'tomorrow', 'in 3 days', etc. (English or Italian).

    Args:
        query: Natural language date query.

    Returns:
        Formatted date string or error message.
    """
    now = datetime.now()
    query_lower = query.lower().strip()

    day_map = {
        "sunday": 6, "domenica": 6,
        "monday": 0, "lunedì": 0, "lunedi": 0,
        "tuesday": 1, "martedì": 1, "martedi": 1,
        "wednesday": 2, "mercoledì": 2, "mercoledi": 2,
        "thursday": 3, "giovedì": 3, "giovedi": 3,
        "friday": 4, "venerdì": 4, "venerdi": 4,
        "saturday": 5, "sabato": 5,
    }

    for day_name, day_num in day_map.items():
        if day_name in query_lower:
            days_ahead = (day_num - now.weekday()) % 7
            if days_ahead == 0:
                days_ahead = 7
            target_date = now + timedelta(days=days_ahead)
            return target_date.strftime("%A, %B %d, %Y")

    if "tomorrow" in query_lower or "domani" in query_lower:
        return (now + timedelta(days=1)).strftime("%A, %B %d, %Y")

    if "yesterday" in query_lower or "ieri" in query_lower:
        return (now - timedelta(days=1)).strftime("%A, %B %d, %Y")

    match = re.search(r'(?:in|tra)\s+(\d+)\s+(?:days|giorni)', query_lower)
    if match:
        return (now + timedelta(days=int(match.group(1)))).strftime("%A, %B %d, %Y")

    if "next week" in query_lower or "prossima settimana" in query_lower:
        return (now + timedelta(weeks=1)).strftime("%A, %B %d, %Y")

    return f"Could not parse date query: '{query}'. Today is {now.strftime('%A, %B %d, %Y')}."


def _today_iso() -> str:
    """Get current date in YYYY-MM-DD format."""
    return datetime.now().strftime("%Y-%m-%d")


def _normalize_date(date_str: Optional[str]) -> Optional[str]:
    """
    Normalize a date string to YYYY-MM-DD format.

    Handles:
    - Already formatted YYYY-MM-DD dates (returns as-is)
    - Relative dates: "today", "tomorrow", "yesterday"
    - Italian: "oggi", "domani", "ieri"
    - Weekday names, English and Italian: "next sunday", "domenica"
    - Human-readable dates, as produced by calculate_date
    - None (returns None)

    The weekday and readable-format branches exist because this function is the
    last boundary before the liturgy agent, which accepts only ISO dates. The
    model is asked to resolve relative dates with calculate_date first, but it
    often passes the phrase straight through — and calculate_date itself returns
    "Sunday, September 20, 2026", which is not ISO either. Normalising here is
    the only point that covers both mistakes.

    Args:
        date_str: Date string to normalize

    Returns:
        Date in YYYY-MM-DD format, or None if input is None
    """
    if date_str is None:
        return None

    raw = date_str.strip()
    normalized = raw.lower()

    # Check if already YYYY-MM-DD format
    if re.match(r'^\d{4}-\d{2}-\d{2}$', normalized):
        return normalized

    # Handle relative dates
    now = datetime.now()

    if normalized in ["today", "oggi"]:
        return now.strftime("%Y-%m-%d")

    if normalized in ["tomorrow", "domani"]:
        return (now + timedelta(days=1)).strftime("%Y-%m-%d")

    if normalized in ["yesterday", "ieri"]:
        return (now - timedelta(days=1)).strftime("%Y-%m-%d")

    # Weekday names resolve to the next occurrence of that weekday.
    day_map = {
        "sunday": 6, "domenica": 6,
        "monday": 0, "lunedì": 0, "lunedi": 0,
        "tuesday": 1, "martedì": 1, "martedi": 1,
        "wednesday": 2, "mercoledì": 2, "mercoledi": 2,
        "thursday": 3, "giovedì": 3, "giovedi": 3,
        "friday": 4, "venerdì": 4, "venerdi": 4,
        "saturday": 5, "sabato": 5,
    }
    for day_name, day_num in day_map.items():
        if day_name in normalized:
            days_ahead = (day_num - now.weekday()) % 7
            if days_ahead == 0:
                days_ahead = 7
            return (now + timedelta(days=days_ahead)).strftime("%Y-%m-%d")

    # Human-readable dates, including the format calculate_date returns.
    for fmt in ("%A, %B %d, %Y", "%A %B %d, %Y", "%B %d, %Y", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue

    # If we can't parse it, log warning and return as-is
    # (will cause error in agent, which will be caught and reported)
    logger.warning(f"Could not normalize date string: {date_str}")
    return date_str


def _integral_field(value: Any, *, minimum: int) -> int:
    """Protobuf Value uses doubles; accept only actual integral numbers."""
    if type(value) is int:
        number = value
    elif type(value) is float and value.is_integer():
        number = int(value)
    else:
        raise ValueError("Invalid integral field in liturgy result")
    if number < minimum:
        raise ValueError("Invalid integral field in liturgy result")
    return number


def _validate_ritual_collection(data: Any, occasion: str) -> int:
    """Check the ritual result and restore its integer IDs at the tool boundary."""
    if not isinstance(data, dict) or set(data) != {occasion}:
        raise ValueError("Liturgy agent returned an invalid ritual collection")
    collection = data[occasion]
    if not isinstance(collection, dict) or not _nonblank_string(collection.get("occasion_name")):
        raise ValueError("Liturgy agent returned an invalid ritual collection")
    readings = collection.get("general_readings")
    if not isinstance(readings, list):
        raise ValueError("Liturgy agent returned an invalid ritual collection")
    for reading in readings:
        if not _reading_fields_complete(reading) or not all(
            _nonblank_string(reading.get(field)) for field in ("type", "theme")
        ):
            raise ValueError("Liturgy agent returned an incomplete ritual reading")
        reading["id"] = _integral_field(reading.get("id"), minimum=1)
    return len(readings)


async def request_liturgical_data(
    occasion: str,
    date: Optional[str] = None
) -> Dict[str, Any]:
    """
    Request liturgical readings for a specific occasion.
    
    This tool communicates with the Liturgy Agent via A2A protocol
    to retrieve liturgical readings.
    
    Args:
        occasion: Type of liturgical occasion (marriage, baptism, funeral, etc.)
        date: Optional date in YYYY-MM-DD format. If not provided, uses current date.
        
    Returns:
        Dictionary with readings data including first_reading, psalm, 
        second_reading, gospel, and metadata.
        
    Raises:
        RuntimeError: If A2A communication fails
    
    Example:
        >>> data = await request_liturgical_data(
        ...     occasion="marriage",
        ...     date="2024-01-15"
        ... )
        >>> print(data["readings"]["gospel"]["reference"])
    """

    requested_date = _normalize_date(date) or _today_iso()
    logger.info(f"Requesting liturgical data: occasion={occasion}, date={requested_date}")
    result = await remote_agents.request_agent(
        os.environ.get("A2A_LITURGY_URL", "http://localhost:8001"),
        {"operation": "get_readings", "occasion": occasion, "date": requested_date},
        timeout=60.0,
    )
    if result["status"] == "success":
        data = result.get("data")
        if not isinstance(data, dict):
            raise ValueError("Liturgy agent returned no structured readings")
        canonical = canonicalize_occasion(occasion)
        if canonical != "mass":
            if result.get("source") != "lectionary":
                raise ValueError("Liturgy agent returned an invalid ritual source")
            _validate_ritual_collection(data, canonical)
        else:
            mapped = _map_liturgical_data(result)
            resolve_request_occasion(canonical, *_explicit_occasions_from_payload(result))
            metadata = data.get("metadata")
            if (
                mapped.get("date") != requested_date
                or (isinstance(metadata, dict) and metadata.get("date", requested_date) != requested_date)
                or not _required_readings_complete(mapped)
                or (datetime.fromisoformat(requested_date).weekday() == 6
                    and not _reading_fields_complete(mapped.get("second_reading")))
            ):
                raise ValueError("Liturgy agent returned incomplete or mismatched readings")
    return result


async def get_lectionary_options(occasion: str) -> Dict[str, Any]:
    """
    Get lectionary options for a specific occasion.
    
    Args:
        occasion: Type of liturgical occasion
        
    Returns:
        Dictionary with lectionary data
        
    Raises:
        RuntimeError: If A2A communication fails
    """

    logger.info(f"Requesting lectionary options: occasion={occasion}")
    result = await remote_agents.request_agent(
        os.environ.get("A2A_LITURGY_URL", "http://localhost:8001"),
        {"operation": "get_lectionary", "occasion": occasion},
        timeout=60.0,
    )
    if result["status"] == "success":
        if result.get("occasion") != occasion:
            raise ValueError("Liturgy agent returned an invalid lectionary")
        actual_count = _validate_ritual_collection(result.get("lectionary"), occasion)
        if _integral_field(result.get("readings_count"), minimum=0) != actual_count:
            raise ValueError("Liturgy agent returned an inconsistent readings count")
        result["readings_count"] = actual_count
        return {key: value for key, value in result.items() if key != "status"}
    return result


# ========== SYNCHRONOUS WRAPPERS FOR LANGCHAIN TOOLS ==========

@tool
async def get_liturgical_readings(occasion: str, date: Optional[str] = None) -> Dict[str, Any]:
    """Request liturgical readings for Sunday Mass or special occasions.
    
    Args:
        occasion: Type of liturgical occasion:
            - "sunday" or "mass" for Sunday/daily Mass readings
            - "marriage" for wedding ceremony
            - "baptism" for baptism ceremony  
            - "funeral" for funeral service
        date: Optional date in YYYY-MM-DD format. If not provided, uses current date.
        
    Returns:
        Dictionary with readings data including first_reading, psalm, second_reading, gospel.
    """
    try:
        result = await request_liturgical_data(occasion, date)
        return result
    except Exception as e:
        logger.error(f"Error getting liturgical readings: {e}")
        return {
            "error": str(e),
            "occasion": occasion,
            "date": date or _today_iso()
        }


@tool
async def get_liturgical_lectionary(occasion: str) -> Dict[str, Any]:
    """Get available lectionary options for a specific liturgical occasion.
    
    Args:
        occasion: Type of liturgical occasion (marriage, baptism, funeral)
        Note: This does NOT work for sunday/mass - only for special ceremonies.
        
    Returns:
        Dictionary with lectionary data and available readings count.
    """
    try:
        result = await get_lectionary_options(occasion)
        return result
    except Exception as e:
        logger.error(f"Error getting lectionary: {e}")
        return {
            "error": str(e),
            "occasion": occasion
        }


# ========== HOMILY AGENT TOOLS ==========

def _with_retrieval_evidence(result: dict, readings: dict, recovered_all: bool) -> dict:
    """Attach local recovery evidence only; never trust an upstream field of that name."""
    result = {key: value for key, value in result.items() if key != "_retrieved_readings"}
    if recovered_all and result.get("status") == "success":
        result["_retrieved_readings"] = readings
    return result


async def request_homily_generation(
    liturgical_data: Dict[str, Any],
    occasion: str,
    preferences: Optional[Dict[str, Any]] = None,
    *,
    references: ReferenceSelection | None = None,
) -> Dict[str, Any]:
    """
    Request homily generation from the Homily Agent.
    
    This tool communicates with the Homily Generation Agent via A2A protocol
    to generate a homily based on liturgical readings.
    
    Args:
        liturgical_data: Dictionary with readings data (from liturgy agent)
        occasion: Type of liturgical occasion (mass, marriage, baptism, funeral)
        preferences: Optional user preferences for homily generation
        
    Returns:
        Dictionary with generated homily content
        
    Raises:
        RuntimeError: If A2A communication fails
    """
    raw_occasions = _explicit_occasions_from_payload(liturgical_data or {})
    try:
        occasion = resolve_request_occasion(occasion, *raw_occasions)
    except ValueError as e:
        logger.error("Invalid liturgical occasion for homily generation: %s", e)
        return {"error": str(e), "occasion": occasion}

    try:
        mapped = _map_liturgical_data(liturgical_data or {})
    except ValueError as e:
        logger.error("Invalid liturgical reading for homily generation: %s", e)
        return {"error": str(e), "occasion": occasion}
    logger.info(f"Requesting homily generation: occasion={occasion}")

    mapped["occasion"] = occasion
    if isinstance(mapped.get("metadata"), dict):
        mapped["metadata"] = dict(mapped["metadata"])
        mapped["metadata"]["occasion"] = occasion
    recovered_all = occasion == "mass" and not any(key in mapped for key, _ in _READING_KEYS)
    mapped = await _with_full_reading_texts(mapped, occasion)
    if not _required_readings_complete(mapped, occasion):
        missing_readings = [
            key for key in _required_reading_keys(mapped, occasion)
            if not _reading_fields_complete(mapped.get(key))
        ]
        logger.error(
            "Incomplete liturgical data for homily generation: keys=%s missing_readings=%s",
            sorted(mapped.keys()),
            missing_readings,
        )
        return {"error": "Dati liturgici incompleti. Richiedi prima le letture del giorno.", "occasion": occasion}

    mapped.pop("_sunday_or_weekday", None)
    result = await remote_agents.request_homily(
        os.environ.get("A2A_HOMILY_URL", "http://localhost:8002"),
        {"operation": "generate",
            "liturgical_data": mapped,
            "occasion": occasion,
            "preferences": preferences or {},
            **({"references": reference_payload(references)} if references is not None else {}),
        },
        timeout=float(os.getenv("HOMILY_REQUEST_TIMEOUT_SECONDS", "110")),
    )
    return _with_retrieval_evidence(result, mapped, recovered_all)



async def request_homily_refinement(
    liturgical_data: Dict[str, Any],
    occasion: str,
    preferences: Optional[Dict[str, Any]] = None,
    existing_draft: Optional[str] = None,
    *,
    references: ReferenceSelection | None = None,
) -> Dict[str, Any]:
    """
    Request refinement of an existing homily.
    
    Args:
        liturgical_data: Dictionary with readings data
        occasion: Type of liturgical occasion
        preferences: User preferences for refinement
        existing_draft: The existing homily to refine
        
    Returns:
        Dictionary with refined homily
    """
    if not liturgical_data:
        logger.error("Missing liturgical data for homily refinement")
        return {"error": "Dati liturgici incompleti. Richiedi prima le letture del giorno.", "occasion": occasion}

    raw_occasions = _explicit_occasions_from_payload(liturgical_data)
    try:
        occasion = resolve_request_occasion(occasion, *raw_occasions)
    except ValueError as e:
        logger.error("Invalid liturgical occasion for homily refinement: %s", e)
        return {"error": str(e), "occasion": occasion}

    try:
        mapped = _map_liturgical_data(liturgical_data)
    except ValueError as e:
        logger.error("Invalid liturgical reading for homily refinement: %s", e)
        return {"error": str(e), "occasion": occasion}
    logger.info(f"Requesting homily refinement: occasion={occasion}")

    mapped["occasion"] = occasion
    if isinstance(mapped.get("metadata"), dict):
        mapped["metadata"] = dict(mapped["metadata"])
        mapped["metadata"]["occasion"] = occasion
    recovered_all = occasion == "mass" and not any(key in mapped for key, _ in _READING_KEYS)
    mapped = await _with_full_reading_texts(mapped, occasion)
    if not _required_readings_complete(mapped, occasion):
        logger.error("Incomplete liturgical data for homily refinement")
        return {"error": "Dati liturgici incompleti. Richiedi prima le letture del giorno.", "occasion": occasion}

    mapped.pop("_sunday_or_weekday", None)
    result = await remote_agents.request_homily(
        os.environ.get("A2A_HOMILY_URL", "http://localhost:8002"),
        {"operation": "refine",
            "liturgical_data": mapped,
            "occasion": occasion,
            "preferences": preferences or {},
            "existing_draft": existing_draft,
            **({"references": reference_payload(references)} if references is not None else {}),
        },
        timeout=float(os.getenv("HOMILY_REQUEST_TIMEOUT_SECONDS", "110")),
    )
    return _with_retrieval_evidence(result, mapped, recovered_all)



@tool
async def generate_homily(
    liturgical_data: str,
    occasion: str,
    preferences: str | None = None,
    references: ReferenceSelection | None = None,
) -> dict[str, Any]:
    """Generate a homily based on liturgical readings.
    
    Args:
        liturgical_data: JSON string with liturgical readings data
        occasion: Type of liturgical occasion (mass, marriage, baptism, funeral)
        preferences: Optional JSON string with user preferences:
            - target_audience: "adults", "youth", "children", "mixed"
            - tone: "formal", "conversational", "poetic", "consolatory", "celebratory"
            - length: "short", "medium", "long"
            - target_word_count: integer 50..3000, approximate word target (overrides length)
            - max_word_count: integer 50..3000, hard maximum for the four section bodies
            - instructions: full user request including celebration, examples and revision constraints
            - themes: list of additional pastoral themes
            - metaphors: list of metaphors to use
            - analogies: list of analogies to use
            - parables: list of biblical or custom parables to develop
        references: Complete selection of explicitly requested indexed sources, separate
            from prose preferences. Normalize names and locators with the model.
            For Bible passages use source "Bible", locator {"book":"Lc","chapter":15,
            "verse_start":11,"verse_end":32}; repeat the verse number for a single verse.
            Use the corpus book codes (Gen for Genesis, Gn for Jonah).
            For numbered Catechism paragraphs use source "CCC", locator {"paragraph":2629}.
            Do not guess missing or ambiguous coordinates. Omit if none are requested.
            
    Returns:
        Dictionary with generated homily
    """
    try:
        lit_data = _parse_llm_json(liturgical_data, field_name="generate_homily.liturgical_data")
        prefs = (
            _parse_llm_json(preferences, field_name="generate_homily.preferences")
            if preferences
            else {}
        )

        result = await request_homily_generation(
            lit_data, occasion, prefs,
            **({"references": references} if references is not None else {}),
        )
        return result
    except Exception as e:
        logger.error(f"Error generating homily: {e}")
        return {
            "error": str(e),
            "occasion": occasion
        }


@tool
async def refine_homily(
    liturgical_data: str,
    occasion: str,
    preferences: str | None = None,
    existing_draft: str | None = None,
    preference_changes: str | None = None,
    references: ReferenceSelection | None = None,
) -> dict[str, Any]:
    """Refine an existing homily.
    
    Args:
        liturgical_data: JSON string with liturgical readings data
        occasion: Type of liturgical occasion
        preferences: Optional JSON string; include the full revision request in instructions.
        references: Omit or null to retain the current draft's selection. To change it,
            provide the complete new selection, using [] to clear it. If no selection
            was supplied in the draft context, resupply still-relevant known locators.
            Use the same source/locator format as generate_homily: Bible book, chapter,
            verse_start, verse_end; or CCC paragraph. Do not invent coordinates.
        preference_changes: Optional JSON object containing only stable preferences explicitly
            changed by the CURRENT user request: target_audience, tone, length,
            target_word_count or max_word_count. Omit unchanged preferences; a new
            length constraint replaces the previous numeric constraints.
        existing_draft: The existing homily text to refine
        
    Returns:
        Dictionary with refined homily
    """
    try:
        lit_data = (
            _parse_llm_json(liturgical_data, field_name="refine_homily.liturgical_data")
            if liturgical_data
            else {}
        )
        prefs = (
            _parse_llm_json(preferences, field_name="refine_homily.preferences")
            if preferences
            else {}
        )

        if preference_changes:
            from .context import STABLE_OPTIONS, WORD_COUNT_FIELDS, json_object, merge_preferences, stable_preferences

            changes = json_object(preference_changes)
            if changes is None:
                raise ValueError("Preference changes must be a JSON object")
            known = {key: value for key, value in changes.items() if key in STABLE_OPTIONS or key in WORD_COUNT_FIELDS}
            validated = stable_preferences(known)
            if set(validated) != set(known):
                raise ValueError("Invalid explicit preference change")
            prefs = merge_preferences(prefs, validated)

        result = await request_homily_refinement(
            lit_data, occasion, prefs, existing_draft,
            **({"references": references} if references is not None else {}),
        )
        return result
    except Exception as e:
        logger.error(f"Error refining homily: {e}")
        return {
            "error": str(e),
            "occasion": occasion
        }
