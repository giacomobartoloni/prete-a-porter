"""Faithful Markdown presentation of a single validated Mass result.

The model selects the presentation mode; it never authors the reading text.
Keep the source's celebration title and references, including on cache hits.
"""

import html
import re
from typing import Literal

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from .context import context_from_readings_result, json_object

Presentation = Literal["full_it", "full_en"]
RENDER_NODE = "render_readings"

_LABELS = {
    "full_it": (
        "Letture disponibili per il", "Prima lettura", "Salmo responsoriale",
        "Seconda lettura", "Canto al Vangelo", "Vangelo", "Fonte",
        "Titolo della celebrazione non disponibile nei dati recuperati.",
        "Non è stato possibile recuperare letture complete per la richiesta.",
    ),
    "full_en": (
        "Available readings for", "First reading", "Responsorial psalm",
        "Second reading", "Gospel acclamation", "Gospel", "Source",
        "The celebration title is unavailable in the retrieved data.",
        "Complete readings could not be retrieved for this request.",
    ),
}
_READING_KEYS = ("first_reading", "psalm", "second_reading", "alleluia_verse", "gospel")
_DATE_TOOLS = {"calculate_date", "get_current_date"}


def direct_presentation(messages: list, requested_dates: set[str]) -> Presentation | None:
    """Allow a terminal answer only for one explicit, standalone Mass lookup.

    Never short-circuit a mixed batch or a turn that already retrieved readings
    or performed another substantive operation. Date-calculation steps are fine.
    """
    if len(messages) < 2 or len(requested_dates) > 1:
        return None
    call_message, result = messages[-2:]
    if not isinstance(call_message, AIMessage) or not isinstance(result, ToolMessage):
        return None
    calls = call_message.tool_calls
    if len(calls) != 1 or calls[0]["name"] != "get_liturgical_readings":
        return None
    call = calls[0]
    if result.name != call["name"] or result.tool_call_id != call["id"]:
        return None
    args = call.get("args", {})
    mode = args.get("presentation")
    if mode not in ("full_it", "full_en"):
        return None
    occasion = args.get("occasion")
    if not isinstance(occasion, str) or occasion.lower() not in {"mass", "daily", "sunday", "weekday"}:
        return None
    for message in reversed(messages[:-2]):
        if isinstance(message, HumanMessage):
            break
        if isinstance(message, ToolMessage) and message.name not in _DATE_TOOLS:
            return None
    return mode


def _literal(value: str) -> str:
    """Escape markup while preserving the visible source text."""
    # Do not let upstream markup create links, headings, lists or HTML.
    escaped = html.escape(value, quote=False)
    return re.sub(r"([\\`*_{}\[\]()#+.!|~\-])", r"\\\1", escaped)


def _nonblank(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def format_readings(result: object, mode: Presentation) -> str:
    """Render the actual tool result, never a draft or an inferred celebration."""
    heading, *labels, source_label, unknown_title, unavailable = _LABELS[mode]
    context = context_from_readings_result(result)
    if not context or context["occasion"] != "mass":
        return unavailable
    data = context["liturgical_data"]
    readings = json_object(data.get("readings")) or data
    metadata = json_object(data.get("metadata")) or {}
    title = metadata.get("liturgical_title")
    parts = [f"## {heading} {context['date']}"]
    parts.append(f"**{_literal(title)}**" if _nonblank(title) else unknown_title)
    for key, label in zip(_READING_KEYS, labels, strict=True):
        reading = readings.get(key)
        if reading is None and key in {"second_reading", "alleluia_verse"}:
            continue
        if not isinstance(reading, dict) or not all(_nonblank(reading.get(field)) for field in ("reference", "text")):
            return unavailable
        parts.extend((f"### {label} — {_literal(reading['reference'])}", _literal(reading["text"])))
    source = data.get("source")
    if _nonblank(source):
        parts.append(f"{source_label}: {_literal(source)}")
    return "\n\n".join(parts)
