"""Conversation history for the native UI.

Only user and assistant text is model-visible context (plan §15): tool steps,
status notices, the welcome message and system prompts never become messages.
In-session accumulation and resume reconstruction share these helpers.
"""

import json

from chat_orchestrator.application import ChatMessage
from chat_orchestrator.context import (
    context_from_homily_result,
    context_from_readings_result,
    json_object,
    merge_preferences,
    parse_liturgical_context,
    stable_preferences,
)

MODEL_VISIBLE_STEP_TYPES = ("user_message", "assistant_message")
WELCOME_METADATA_KEY = "welcome"
MODEL_CONTENT_METADATA_KEY = "model_content"


def append(turns: list[dict[str, str]], role: str, content: str) -> None:
    """Append one model-visible turn, ignoring content that is only whitespace."""
    text = content.strip()
    if text:
        turns.append({"role": role, "content": text})


def _source_title(context: dict) -> str | None:
    """Read the title from verified readings, not from assistant prose."""
    if context.get("readings_source") != "liturgy":
        return None
    metadata = (context.get("liturgical_data") or {}).get("metadata")
    title = metadata.get("liturgical_title") if isinstance(metadata, dict) else None
    return title if isinstance(title, str) and title.strip() else None


def build_messages(
    turns: list[dict[str, str]],
    user_text: str,
    *,
    context: dict | None = None,
    homily_context: dict | None = None,
) -> list[ChatMessage]:
    """Build the message list for the next invocation: history + the new turn."""
    messages = [ChatMessage(role=turn["role"], content=turn["content"]) for turn in turns]
    selected = parse_liturgical_context(context)
    draft = parse_liturgical_context(homily_context)
    context_parts = []
    if selected:
        label = (
            "Letture selezionate e verificate" if selected.get("readings_source") == "liturgy"
            else "Identità liturgica selezionata"
        )
        context_parts.append(f"{label}: data={selected['date']}, occasione={selected['occasion']}.")
        if title := _source_title(selected):
            context_parts.append(f"Titolo della fonte per le letture selezionate: {json.dumps(title, ensure_ascii=False)}.")
        if selected.get("liturgical_data"):
            readings = selected["liturgical_data"]
            references = {
                name: value["reference"]
                for name, value in readings.items()
                if isinstance(value, dict) and isinstance(value.get("reference"), str)
            }
            if references:
                context_parts.append(f"Riferimenti: {json.dumps(references, ensure_ascii=False)}")
        context_parts.append(
            "Per una nuova omelia riutilizza la selezione salvo che l'utente chieda un'altra data o "
            "celebrazione. Usa get_liturgical_readings quando ti servono i testi e non ricostruirli "
            "a memoria. Per date relative usa calculate_date; per una data ISO usa esattamente quella."
        )
    if draft:
        context_parts.append(
            f"Contesto della bozza da rifinire: data={draft['date']}, occasione={draft['occasion']}. "
            f"Profilo: {json.dumps(draft.get('preferences', {}), ensure_ascii=False)}."
        )
        if title := _source_title(draft):
            context_parts.append(f"Titolo della fonte per la bozza: {json.dumps(title, ensure_ascii=False)}.")
        context_parts.append(
            "Una riscrittura con refine_homily conserva data, occasione, destinatari, tono e lunghezza della bozza. "
            "Solo una modifica esplicita nel messaggio corrente delle preferenze va in preference_changes. "
            "Se l'utente richiede una diversa celebrazione o data, usa generate_homily per la nuova omelia."
        )
    if context_parts:
        messages.insert(
            0,
            ChatMessage(
                role="system",
                content="\n".join(context_parts),
            ),
        )
    messages.append(ChatMessage(role="user", content=user_text))
    return messages


def from_thread(thread: dict) -> list[dict[str, str]]:
    """Rebuild the model-visible history from a Chainlit ``ThreadDict``.

    Chainlit replays the thread in the UI by itself; this function only
    reconstructs what the model may see again on the next turn. Steps are
    ordered by ``createdAt`` (the data layer stores ISO strings), and only
    ``user_message``/``assistant_message`` steps qualify — tool/run/llm steps
    are execution detail that can be re-derived, never assistant turns.
    """
    steps = thread.get("steps") or []
    ordered = sorted(steps, key=lambda step: step.get("createdAt") or "")
    turns: list[dict[str, str]] = []
    for step in ordered:
        step_type = step.get("type")
        if step_type not in MODEL_VISIBLE_STEP_TYPES:
            continue
        metadata = step.get("metadata") or {}
        if metadata.get(WELCOME_METADATA_KEY):
            # Threads created while the app still sent a programmatic welcome
            # keep it as an assistant step; it is not a model turn (plan §15).
            continue
        output = metadata.get(MODEL_CONTENT_METADATA_KEY, step.get("output"))
        if isinstance(output, str):
            append(turns, "user" if step_type == "user_message" else "assistant", output)
    return turns


def valid_context(value: object) -> bool:
    return parse_liturgical_context(value) is not None


def context_from_result(result: object, *, preferences: object = None) -> dict | None:
    """Compatibility helper for successful homily identity and preferences."""
    return context_from_homily_result(result, {"preferences": preferences})


def contexts_from_thread(thread: dict) -> dict[str, dict | None]:
    """Recover selected readings and the last homily draft from saved steps."""
    selected = None
    draft = None
    steps = sorted(thread.get("steps") or [], key=lambda step: step.get("createdAt") or "")
    turn_snapshot = None
    for step in steps:
        if step.get("type") == "user_message" and turn_snapshot is not None:
            saved_selection, saved_draft = turn_snapshot
            selected = _merge_context(saved_selection, selected) if saved_selection else None
            draft = _merge_context(saved_draft, draft) if saved_draft else None
            turn_snapshot = None
        if step.get("type") == "assistant_message":
            metadata = step.get("metadata") or {}
            metadata_selection = parse_liturgical_context(metadata.get("liturgical_context"))
            metadata_draft = parse_liturgical_context(metadata.get("homily_context"))
            if "homily_context" in metadata:
                turn_snapshot = (metadata_selection, metadata_draft)
            if "homily_context" in metadata:
                if metadata_selection:
                    selected = _merge_context(metadata_selection, selected)
            elif metadata_selection:
                # Legacy metadata recorded the last draft under liturgical_context.
                # Keep it as a fallback, but do not replace readings recovered from
                # a successful tool step elsewhere in the thread.
                if selected is None:
                    selected = metadata_selection
                draft = _merge_context(metadata_selection, draft)
            if metadata_draft:
                draft = _merge_context(metadata_draft, draft)
        elif step.get("type") == "tool" and not step.get("isError"):
            name = step.get("name")
            inputs = json_object(step.get("input")) or {}
            if name in {"get_liturgical_readings", "Recupero le letture liturgiche"}:
                candidate = context_from_readings_result(step.get("output"))
                if candidate:
                    selected = candidate
                continue

            is_refinement = name in {"refine_homily", "Rivedo l'omelia"}
            candidate = context_from_homily_result(
                step.get("output"), inputs, source_context=(draft or selected) if is_refinement else selected
            )
            if candidate:
                if (
                    is_refinement
                    and draft
                    and draft["date"] == candidate["date"]
                    and draft["occasion"] == candidate["occasion"]
                ):
                    candidate["preferences"] = merge_preferences(
                        merge_preferences(candidate.get("preferences", {}), draft.get("preferences", {})),
                        stable_preferences(inputs.get("preference_changes")),
                    )
                draft = candidate
                if not is_refinement or selected is None or (
                    selected["date"] == candidate["date"] and selected["occasion"] == candidate["occasion"]
                ):
                    selected = _merge_context(candidate, selected)
    if turn_snapshot is not None:
        saved_selection, saved_draft = turn_snapshot
        selected = _merge_context(saved_selection, selected) if saved_selection else None
        draft = _merge_context(saved_draft, draft) if saved_draft else None
    return {"liturgical": parse_liturgical_context(selected), "homily": parse_liturgical_context(draft)}


def context_from_thread(thread: dict) -> dict | None:
    """Compatibility helper returning the last draft context when available."""
    contexts = contexts_from_thread(thread)
    return contexts["homily"] or contexts["liturgical"]


def _merge_context(candidate: dict, previous: dict | None) -> dict:
    """Retain richer readings and stable preferences for the same identity."""
    merged = dict(candidate)
    if previous and candidate["date"] == previous["date"] and candidate["occasion"] == previous["occasion"]:
        if not merged.get("liturgical_data") and previous.get("liturgical_data"):
            merged["liturgical_data"] = previous["liturgical_data"]
            if previous.get("readings_source") == "liturgy":
                merged["readings_source"] = "liturgy"
        merged["preferences"] = merge_preferences(
            stable_preferences(previous.get("preferences")), stable_preferences(candidate.get("preferences"))
        )
    return merged
