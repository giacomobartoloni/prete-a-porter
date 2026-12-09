"""Validated per-invocation liturgical identity, owned by the calling adapter."""

import ast
import json
import re
from datetime import date, timedelta
from typing import Any

from pydantic import ValidationError
from prete_agent_support.references import reference_payload

ITALIAN_MONTHS = (
    "gennaio",
    "febbraio",
    "marzo",
    "aprile",
    "maggio",
    "giugno",
    "luglio",
    "agosto",
    "settembre",
    "ottobre",
    "novembre",
    "dicembre",
)


def parse_liturgical_context(value: object) -> dict[str, Any] | None:
    """Return validated liturgical identity, readings, and stable preferences."""
    if not isinstance(value, dict):
        return None
    occasion = value.get("occasion")
    if not isinstance(occasion, str) or occasion not in {"mass", "marriage", "baptism", "funeral"}:
        return None
    day = value.get("date")
    if not isinstance(day, str):
        return None
    try:
        if date.fromisoformat(day).isoformat() == day:
            context: dict[str, Any] = {"date": day, "occasion": occasion}
            readings = _validated_readings(value.get("liturgical_data"), day, occasion)
            if readings and (occasion != "mass" or value.get("readings_source") == "liturgy"):
                context["liturgical_data"] = readings
                if occasion == "mass":
                    context["readings_source"] = "liturgy"
            preferences = stable_preferences(value.get("preferences"))
            if preferences:
                context["preferences"] = preferences
            if value.get("references") is not None:
                try:
                    context["references"] = reference_payload(value["references"])
                except ValidationError:
                    pass  # Discard malformed caller-owned selection, not the valid identity.
            return context
    except ValueError:
        pass
    return None


def _validated_readings(value: object, day: str, occasion: str) -> dict[str, Any] | None:
    """Keep a complete reading payload only when its identity matches the context."""
    data = json_object(value)
    if data is None:
        return None
    if isinstance(data.get("data"), dict) and not any(key in data for key in ("first_reading", "gospel", "readings")):
        data = data["data"]

    nested = json_object(data.get("readings"))
    readings = nested or data
    metadata = json_object(data.get("metadata")) or {}
    aliases = {"sunday": "mass", "weekday": "mass", "daily": "mass"}
    for data_date in (data.get("date"), metadata.get("date")):
        if data_date is not None and data_date != day:
            return None
    for data_occasion in (data.get("occasion"), metadata.get("occasion")):
        if data_occasion is not None:
            if not isinstance(data_occasion, str):
                return None
            canonical = aliases.get(data_occasion.lower(), data_occasion.lower())
            if canonical != occasion:
                return None

    required = ["first_reading", "psalm", "gospel"]
    if occasion == "mass" and (
        date.fromisoformat(day).weekday() == 6 or metadata.get("sunday_or_weekday") == "Sunday"
    ):
        required.append("second_reading")
    for key in required:
        reading = json_object(readings.get(key))
        if reading is None or not all(
            isinstance(reading.get(field), str) and reading[field].strip()
            for field in ("reference", "text")
        ):
            return None

    normalized = dict(data)
    normalized["date"] = day
    normalized["occasion"] = occasion
    if metadata:
        normalized_metadata = dict(metadata)
        normalized_metadata["date"] = day
        normalized_metadata["occasion"] = occasion
        normalized["metadata"] = normalized_metadata
    return normalized


STABLE_OPTIONS = {
    "target_audience": {"adults", "youth", "children", "mixed"},
    "tone": {"formal", "conversational", "poetic", "consolatory", "celebratory"},
    "length": {"short", "medium", "long"},
}
WORD_COUNT_FIELDS = ("target_word_count", "max_word_count")


def json_object(value: object, *, max_length: int = 50000) -> dict | None:
    """Decode bounded tool strings; malformed/non-object values stay invalid."""
    if isinstance(value, str) and len(value) <= max_length:
        try:
            value = json.loads(value)
        except ValueError:
            try:
                value = ast.literal_eval(value)
            except (ValueError, SyntaxError, RecursionError, MemoryError):
                return None
    return value if isinstance(value, dict) else None


def context_from_readings_result(result: object, *, preferences: object = None) -> dict[str, Any] | None:
    """Build context only from a successful result containing complete readings."""
    value = json_object(result)
    for _ in range(3):
        if value is None or value.get("error") or value.get("status") == "error":
            return None
        wrapped = json_object(value.get("output"))
        if wrapped is None:
            break
        value = wrapped
    if value is None or value.get("status") != "success":
        return None

    data = json_object(value.get("data")) or json_object(value.get("readings"))
    if data is None:
        return None
    metadata = json_object(data.get("metadata")) or {}
    day = value.get("date") or data.get("date") or metadata.get("date")
    raw_occasion = value.get("occasion") or data.get("occasion") or metadata.get("occasion") or "mass"
    if not isinstance(raw_occasion, str):
        return None
    occasion = {"sunday": "mass", "weekday": "mass", "daily": "mass"}.get(raw_occasion.lower(), raw_occasion.lower())
    context = parse_liturgical_context(
        {
            "date": day,
            "occasion": occasion,
            "liturgical_data": data,
            "readings_source": "liturgy",
            "preferences": preferences,
        }
    )
    return context if context and context.get("liturgical_data") else None


def should_select_readings_context(
    current: dict[str, Any] | None,
    candidate: dict[str, Any],
    requested_dates: set[str],
) -> bool:
    """Select a new reading result only for the current selection or request."""
    return current is None or candidate["date"] == current["date"] or candidate["date"] in requested_dates


def requested_reading_dates(
    user_text: str,
    tool_calls: list[dict],
    prior_dates: set[str] | None = None,
    *,
    today: str | None = None,
    successful_turn_dates: set[str] | None = None,
) -> set[str]:
    """Resolve reading dates from user pins and concrete graph tool history."""
    today = today or date.today().isoformat()
    prior_dates = prior_dates or set()
    successful_turn_dates = successful_turn_dates or set()
    user_text = _reading_date_request_text(user_text)
    dates = explicit_reading_date_targets(user_text, today=today)
    explicit_dates = set(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", user_text))
    multiple_targets = _has_multiple_reading_targets(user_text, explicit_dates)
    natural_date_intent = user_requested_natural_date(user_text) is True

    reading_calls = [call for call in tool_calls if call.get("name") == "get_liturgical_readings"]
    call_dates = _reading_call_dates(reading_calls)
    multiple_call_dates = len(call_dates) > 1
    pinned_date = pinned_reading_date(user_text, prior_dates, today=today)
    user_date_targets = set(dates)
    multiple_explicit_targets = multiple_targets and len(user_date_targets) > 1
    date_matches_user = {
        requested_date: requested_date in user_date_targets
        or user_requested_natural_date(user_text, requested_date) is True
        for requested_date in call_dates
    }
    if pinned_date:
        return {pinned_date}
    if reading_calls:
        dates.update(
            requested_date
            for call in reading_calls
            if (requested_date := _requested_date_identity(call.get("args", {}).get("date"))) is not None
            and (
                not multiple_explicit_targets
                or date_matches_user.get(requested_date, False)
            )
            and (
                not natural_date_intent
                or date_matches_user.get(requested_date, False)
            )
            and (
                requested_date != today
                or requested_date in user_date_targets
                or date_matches_user.get(requested_date, False)
                or (
                    not multiple_explicit_targets
                    and (
                        multiple_call_dates
                        or any(previous_date != requested_date for previous_date in successful_turn_dates)
                    )
                )
            )
        )
    return dates | prior_dates


def requested_reading_date_matches_user(user_text: str, iso_date: str, *, today: str | None = None) -> bool:
    """Match one concrete lookup against the user's explicitly stated date targets."""
    return iso_date in explicit_reading_date_targets(user_text, today=today) or (
        user_requested_natural_date(user_text, iso_date) is True
    )


def explicit_reading_date_targets(user_text: str, *, today: str | None = None) -> set[str]:
    """Return ISO dates stated directly or via the existing today/tomorrow forms."""
    today = today or date.today().isoformat()
    user_text = _reading_date_request_text(user_text)
    dates = set(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", user_text))
    if is_today_readings_request(user_text):
        dates.add(today)
    if is_tomorrow_readings_request(user_text):
        dates.add((date.fromisoformat(today) + timedelta(days=1)).isoformat())
    return dates


def pinned_reading_date(
    user_text: str,
    prior_dates: set[str] | None = None,
    *,
    today: str | None = None,
) -> str | None:
    """Pin only an explicit user date, never an earlier inferred lookup."""
    prior_dates = prior_dates or set()
    today = today or date.today().isoformat()
    user_text = _reading_date_request_text(user_text)
    explicit_dates = set(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", user_text))
    if _has_multiple_reading_targets(user_text, explicit_dates):
        return None
    if len(explicit_dates) == 1:
        return next(iter(explicit_dates))
    if is_today_readings_request(user_text):
        return today
    if is_tomorrow_readings_request(user_text):
        return (date.fromisoformat(today) + timedelta(days=1)).isoformat()
    if user_requested_natural_date(user_text) is True:
        matching_prior_dates = {
            prior_date for prior_date in prior_dates if user_requested_natural_date(user_text, prior_date)
        }
        return next(iter(matching_prior_dates)) if len(matching_prior_dates) == 1 else None
    return None


def _has_multiple_reading_targets(user_text: str, explicit_dates: set[str]) -> bool:
    relative_targets = re.findall(
        r"\b(?:oggi|today|domani|tomorrow|ieri|yesterday|domenica\s+(?:prossima|successiva|precedente|scorsa))\b",
        user_text,
        re.IGNORECASE,
    )
    has_natural_target = user_requested_natural_date(user_text) is True
    if len(explicit_dates) > 1 or ((explicit_dates or has_natural_target) and relative_targets):
        return True
    if len(relative_targets) > 1:
        return True
    comparison = re.search(r"\b(?:confronta|confrontare|confronto|compare)\b", user_text, re.IGNORECASE)
    if not comparison:
        return False
    remainder = user_text[comparison.end() :]
    months = "|".join(ITALIAN_MONTHS)
    date_targets = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", remainder)
    date_targets += re.findall(r"\b(?:oggi|today|domani|tomorrow)\b", remainder, re.IGNORECASE)
    date_targets += re.findall(
        rf"\b(?:domenica\s+(?:prossima|successiva|precedente|scorsa)|(?:il|la|del)\s+\d{{1,2}}\s+(?:{months}))\b",
        remainder,
        re.IGNORECASE,
    )
    return len(date_targets) > 1


def _reading_call_dates(tool_calls: list[dict]) -> set[str]:
    return {
        requested_date
        for call in tool_calls
        if (requested_date := _requested_date_identity(call.get("args", {}).get("date"))) is not None
    }


def user_requested_natural_date(user_text: str, iso_date: str | None = None) -> bool | None:
    """Match a liturgical date phrase; return None if the user did not request one."""
    user_text = _reading_date_request_text(user_text)
    months = "|".join(ITALIAN_MONTHS)
    date_pattern = re.compile(
        rf"\b(?:domenica\s+|(?:messa|omelia|letture|lettura|celebrazione)\s+(?:di|del|per)\s+(?:(?:il|la)\s+)?)"
        rf"(?P<day>\d{{1,2}})\s+(?P<month>{months})(?:\s+(?P<year>\d{{4}}))?\b",
        re.IGNORECASE,
    )
    matches = list(date_pattern.finditer(user_text))
    if matches and re.search(r"\b(?:confronta|confrontare|confronto|compare)\b", user_text, re.IGNORECASE):
        comparison_continuations = re.compile(
            rf"\s+(?:con|e)\s+quell[oaie]\s+(?:di|del|per)\s+"
            rf"(?P<day>\d{{1,2}})\s+(?P<month>{months})(?:\s+(?P<year>\d{{4}}))?\b",
            re.IGNORECASE,
        )
        matches.extend(
            continuation
            for match in matches
            if (continuation := comparison_continuations.match(user_text, match.end())) is not None
        )
    if not matches:
        return None
    if iso_date is None:
        return True
    try:
        target = date.fromisoformat(iso_date)
    except ValueError:
        return False
    return any(
        target.day == int(match.group("day"))
        and target.month == ITALIAN_MONTHS.index(match.group("month").casefold()) + 1
        and (match.group("year") is None or target.year == int(match.group("year")))
        for match in matches
    )


def _reading_date_request_text(user_text: str) -> str:
    """Ignore dated ancillary citations while preserving requested liturgical dates."""
    user_text = user_text.replace("’", "'")
    months = "|".join(ITALIAN_MONTHS)
    citation_date = re.compile(
        rf"""
        (?P<prefix>
            \b(?:cita|citare|menziona|menzionare|cite|quote|mention)\s+
            (?:(?:il|lo|la|l'|un(?:[oa]|')?|the|a|an)\s*)?
            (?:discorso|omelia|brano|testo|passo|sermone|speech|homily|text|passage)\b
            (?:\s+(?:di|da|by|of)\s+(?-i:[A-Z][\w’'-]*(?:\s+[A-Z][\w’'-]*){{0,2}}))?
            \s+(?:del|della|dell'|di|of|on|from)\s+
        )
        (?P<date>
            \b\d{{4}}-\d{{2}}-\d{{2}}\b
            |
            \b\d{{1,2}}\s+(?:{months})(?:\s+\d{{4}})?\b
        )
        """,
        re.IGNORECASE | re.VERBOSE,
    )
    user_text = citation_date.sub(lambda match: match.group("prefix"), user_text)
    discourse_comparison_date = re.compile(
        rf"""
        (?P<prefix>
            \b(?:confronta|confrontare|confronto|compare)\s+
            (?:(?:il|lo|la|the)\s*)?
            (?:discorso|omelia|brano|testo|passo|sermone|speech|homily|text|passage)\b
            [^.!?;]*?
            \b(?:con|with)\s+
            (?:quell[oaie]|that(?:\s+one)?|the\s+one)\s+
            (?:del|della|di|of|from)\s+
        )
        (?P<date>
            \b\d{{4}}-\d{{2}}-\d{{2}}\b
            |
            \b\d{{1,2}}\s+(?:{months})(?:\s+\d{{4}})?\b
        )
        """,
        re.IGNORECASE | re.VERBOSE,
    )
    return discourse_comparison_date.sub(lambda match: match.group("prefix"), user_text)


def is_today_readings_request(user_text: str) -> bool:
    """Recognize requests that explicitly ask for today's liturgical material."""
    user_text = _reading_date_request_text(user_text)
    return bool(
        re.search(
            r"\b(?:letture|readings?|vangelo|gospel)\s+(?:di|per|for|of)\s+(?:oggi|today)\b",
            user_text,
            re.IGNORECASE,
        )
        or re.search(
            r"\b(?:oggi|today)\s+(?:(?:le|il)\s+)?(?:letture|readings?|vangelo|gospel)\b",
            user_text,
            re.IGNORECASE,
        )
        or re.search(r"\btoday's\s+(?:readings?|gospel|mass)\b", user_text, re.IGNORECASE)
        or re.search(r"\b(?:messa|mass)\s+(?:di|for)\s+(?:oggi|today)\b", user_text, re.IGNORECASE)
        or re.search(r"\b(?:omelia|homily)\s+(?:di|per|for)\s+(?:oggi|today)\b", user_text, re.IGNORECASE)
        or re.search(
            r"\b(?:confronta|confrontare|confronto)\s+(?:le\s+)?(?:letture\s+)?(?:di\s+)?oggi\b",
            user_text,
            re.IGNORECASE,
        )
        or re.search(
            r"\b(?:confronta|confrontare|confronto|compare)\b.*\b(?:letture|readings?)\b.*\b(?:oggi|today)\b",
            user_text,
            re.IGNORECASE,
        )
        or re.search(r"\b(?:celebrazione|messa)\s+(?:(?:di|per)\s+oggi|odiern[ao])\b", user_text, re.IGNORECASE)
    )


def is_tomorrow_readings_request(user_text: str) -> bool:
    """Recognize requests that explicitly ask for tomorrow's liturgical material."""
    user_text = _reading_date_request_text(user_text)
    return bool(
        re.search(
            r"\b(?:letture|readings?|vangelo|gospel)\s+(?:di|per|for|of)\s+(?:domani|tomorrow)\b",
            user_text,
            re.IGNORECASE,
        )
        or re.search(
            r"\b(?:domani|tomorrow)\s+(?:(?:le|il)\s+)?(?:letture|readings?|vangelo|gospel)\b",
            user_text,
            re.IGNORECASE,
        )
        or re.search(r"\b(?:messa|mass|omelia|homily)\s+(?:di|per|for)\s+(?:domani|tomorrow)\b", user_text, re.IGNORECASE)
        or re.search(r"\btomorrow's\s+(?:readings?|gospel|mass)\b", user_text, re.IGNORECASE)
    )


def _requested_date_identity(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.casefold().startswith("could not parse date query"):
        return None
    from .tools import _normalize_date

    normalized = _normalize_date(raw)
    if normalized is None:
        return None
    return normalized.casefold() if normalized == raw else normalized


def stable_preferences(value: object) -> dict[str, str | int]:
    value = json_object(value) or {}
    stable: dict[str, str | int] = {
        key: item
        for key, options in STABLE_OPTIONS.items()
        if isinstance(item := value.get(key), str) and item in options
    }
    for key in WORD_COUNT_FIELDS:
        item = value.get(key)
        if type(item) is float and item.is_integer():
            item = int(item)
        if type(item) is int and 50 <= item <= 3000:
            stable[key] = item
    return stable


def merge_preferences(base: dict, changes: dict) -> dict:
    """Replace the old numeric length group when a new length is selected."""
    merged = dict(base)
    if "length" in changes or any(key in changes for key in WORD_COUNT_FIELDS):
        for key in WORD_COUNT_FIELDS:
            merged.pop(key, None)
    merged.update(changes)
    return merged


def effective_preferences(inputs: object) -> dict[str, str | int]:
    """Stable profile actually requested, including explicit per-turn changes."""
    inputs = json_object(inputs) or {}
    return merge_preferences(
        stable_preferences(inputs.get("preferences")), stable_preferences(inputs.get("preference_changes"))
    )


def context_from_homily_result(
    result: object, inputs: object = None, *, source_context: object = None
) -> dict[str, Any] | None:
    """Keep the draft identity and preferences; trust only actual Mass retrievals."""
    value = json_object(result, max_length=100000)
    for _ in range(3):
        if value is None or value.get("error") or value.get("status") == "error":
            return None
        if "output" not in value:
            break
        value = json_object(value["output"], max_length=100000)
    if value is None or value.get("status") != "success":
        return None
    data = value.get("data")
    homily = data.get("homily") if isinstance(data, dict) else None
    if not isinstance(homily, dict):
        return None
    candidate = parse_liturgical_context({
        "date": homily.get("liturgical_date"),
        "occasion": homily.get("occasion"),
        "preferences": effective_preferences(inputs),
        "references": (json_object(inputs) or {}).get("references"),
    })
    if candidate is None:
        return None

    # Only the local tool attaches this field after date-only recovery.
    recovered = value.get("_retrieved_readings")
    if recovered is not None and candidate["occasion"] == "mass":
        candidate["liturgical_data"] = recovered
        candidate["readings_source"] = "liturgy"
    elif candidate["occasion"] != "mass":
        # Preserve ritual selections, without claiming upstream verification.
        args = json_object(inputs) or {}
        candidate["liturgical_data"] = json_object(args.get("liturgical_data"))
    else:
        source = parse_liturgical_context(source_context)
        if (
            source and source.get("readings_source") == "liturgy"
            and all(source[key] == candidate[key] for key in ("date", "occasion"))
        ):
            candidate["liturgical_data"] = source["liturgical_data"]
            candidate["readings_source"] = "liturgy"
    return parse_liturgical_context(candidate)
