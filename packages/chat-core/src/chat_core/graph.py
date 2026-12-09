"""
Graph construction and node logic for Chat Orchestrator.

Builds the LangGraph state graph that manages conversation flow
and coordinates tool execution.
"""

import json
from datetime import date, datetime
from typing import Literal

from langchain_core.messages import (
    SystemMessage,
    ToolMessage,
)
from langgraph.graph import END, StateGraph
from pydantic import ValidationError

from prete_agent_support.references import reference_payload

from .config import SYSTEM_PROMPT, get_llm
from .context import (
    context_from_homily_result,
    context_from_readings_result,
    _reading_call_dates,
    explicit_reading_date_targets,
    json_object,
    merge_preferences,
    parse_liturgical_context,
    pinned_reading_date,
    requested_reading_date_matches_user,
    requested_reading_dates,
    should_select_readings_context,
    stable_preferences,
    user_requested_natural_date,
)
from .exceptions import (
    AgentGraphException,
    LLMNotConfiguredException,
    ToolExecutionException,
    ToolNotFoundException,
)
from .state import ChatState
from .tools import (
    _apply_spoken_duration,
    _explicit_occasions_from_payload,
    _map_liturgical_data,
    _normalize_date,
    canonicalize_occasion,
    calculate_date,
    generate_homily,
    get_current_date,
    get_liturgical_lectionary,
    get_liturgical_readings,
    refine_homily,
    resolve_request_occasion,
)
from .utils.logging import get_logger

logger = get_logger(__name__)
TOOLS_REGISTRY = {
    "get_current_date": get_current_date,
    "calculate_date": calculate_date,
    "get_liturgical_readings": get_liturgical_readings,
    "get_liturgical_lectionary": get_liturgical_lectionary,
    "generate_homily": generate_homily,
    "refine_homily": refine_homily,
}

_graph = None


def _absolute_date(value: object) -> str | None:
    """Normalize ISO or calculate_date output without guessing relative dates."""
    if not isinstance(value, str):
        return None
    raw = value.strip()
    for date_format in ("%Y-%m-%d", "%A, %B %d, %Y", "%A %B %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(raw, date_format).date().isoformat()
        except ValueError:
            continue
    return None


def _resolved_date(value: object) -> str | None:
    """Normalize an absolute date or a supported relative date expression."""
    absolute = _absolute_date(value)
    if absolute or not isinstance(value, str):
        return absolute
    if value.casefold().startswith("could not parse date query"):
        return None
    return _absolute_date(_normalize_date(value))


def _date_identity(value: object) -> str | None:
    """Normalize known dates while keeping invalid input distinct from no date."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    return _resolved_date(raw) or raw.casefold()


def _reading_result_succeeded(result: object) -> bool:
    value = json_object(result)
    for _ in range(3):
        if value is None or value.get("error") or value.get("status") == "error":
            return False
        output = json_object(value.get("output"))
        if output is None:
            return value.get("status") == "success"
        value = output
    return False


def _turn_requested_dates(
    messages: list[object],
    tool_calls: list[dict],
    prior_dates: set[str] | None = None,
    *,
    today: str,
) -> tuple[set[str], str, set[str]]:
    user_index = max(
        (index for index, message in enumerate(messages) if getattr(message, "type", None) in {"human", "user"}),
        default=-1,
    )
    user_text = str(messages[user_index].content) if user_index >= 0 else ""
    successful_turn_dates = {
        context["date"]
        for message in messages[user_index + 1 :]
        if getattr(message, "type", None) == "tool"
        and getattr(message, "name", None) == "get_liturgical_readings"
        and (context := context_from_readings_result(getattr(message, "content", None))) is not None
    }
    return (
        requested_reading_dates(
            user_text,
            tool_calls,
            prior_dates,
            today=today,
            successful_turn_dates=successful_turn_dates,
        ),
        user_text,
        successful_turn_dates,
    )


def _saved_readings_result(tool_args: dict, context: dict | None, requested_dates: set[str]) -> dict | None:
    """Reuse saved readings unless the tool requests a different non-default date."""
    if not context or context.get("readings_source") != "liturgy" or not context.get("liturgical_data"):
        return None
    try:
        same_occasion = canonicalize_occasion(tool_args.get("occasion", "mass")) == context["occasion"]
    except ValueError:
        return None
    if not same_occasion:
        return None
    today = datetime.now().date().isoformat()
    raw_date = tool_args.get("date")
    same_absolute_date = _absolute_date(raw_date) == context["date"]
    implicit_today = raw_date == today and not requested_dates
    omitted_date = raw_date is None and today not in requested_dates
    reusable = same_absolute_date or implicit_today or omitted_date
    if not reusable:
        return None
    return {
        "status": "success",
        "source": "conversation_context",
        "date": context["date"],
        "occasion": context["occasion"],
        "data": context["liturgical_data"],
    }


def _homily_data_date(tool_args: dict) -> str | None:
    data = json_object(tool_args.get("liturgical_data")) or {}
    if isinstance(data.get("data"), dict):
        data = data["data"]
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    return _resolved_date(data.get("date") or metadata.get("date"))


def _reading_request_identity(tool_args: dict) -> tuple[str, str] | None:
    try:
        occasion = canonicalize_occasion(tool_args.get("occasion") or "mass")
    except ValueError:
        return None
    day = _date_identity(tool_args.get("date")) or datetime.now().date().isoformat()
    return occasion, day


def _requested_readings_unavailable(message: str) -> dict[str, str]:
    return {"status": "error", "error": "requested_readings_unavailable", "message": message}


def _generation_has_failed_readings(
    tool_args: dict,
    requested_dates: set[str],
    failed_requests: set[tuple[str, str]],
    context: dict | None,
) -> bool:
    try:
        occasion = canonicalize_occasion(tool_args.get("occasion", "mass"))
    except ValueError:
        return False
    failed_dates = {day for failed_occasion, day in failed_requests if failed_occasion == occasion}
    if not failed_dates:
        return False
    supplied_date = _date_identity(_homily_data_date(tool_args))
    if supplied_date in requested_dates:
        return supplied_date in failed_dates
    if context and context["occasion"] == occasion:
        if context["date"] in requested_dates and context["date"] not in failed_dates:
            return False
    return bool(failed_dates.intersection(requested_dates) or supplied_date in failed_dates)


def _pin_homily_readings(
    tool_args: dict,
    context: dict | None,
    requested_dates: set[str] | None = None,
    *,
    force_context: bool = False,
    user_text: str = "",
    today: str | None = None,
) -> bool:
    """Pin same-occasion generation to saved readings; reject stale date fallbacks."""
    if force_context:
        if not context:
            return True
        occasion = context["occasion"]
    else:
        try:
            occasion = canonicalize_occasion(tool_args.get("occasion") or (context or {}).get("occasion") or "mass")
        except ValueError:
            return True
        if occasion != "mass":
            return True
        if context and occasion != context["occasion"]:
            context = None

    natural_date_match = None
    if not force_context:
        has_date_intent = bool(explicit_reading_date_targets(user_text, today=today)) or (
            user_requested_natural_date(user_text) is True
        )
        if has_date_intent:
            natural_date_match = (
                requested_reading_date_matches_user(user_text, context["date"], today=today)
                if context
                else False
            )
    if not context:
        return not requested_dates and natural_date_match is None
    if natural_date_match is False:
        return False

    requested_dates = requested_dates or set()
    supplied_date = _homily_data_date(tool_args)
    if not force_context and requested_dates:
        if context["date"] not in requested_dates:
            return False
        if supplied_date in requested_dates and supplied_date != context["date"]:
            return False

    if context.get("liturgical_data"):
        tool_args["liturgical_data"] = json.dumps(context["liturgical_data"], ensure_ascii=False)
        tool_args["occasion"] = context["occasion"]
        return True

    try:
        supplied = json_object(tool_args.get("liturgical_data", "{}")) or {}
        mapped = _map_liturgical_data(supplied)
    except (ValueError, TypeError, AttributeError):
        mapped = {}
    if mapped.get("date") != context["date"] or tool_args.get("occasion") != context["occasion"]:
        # A metadata-only legacy context can still prevent an accidental date drift.
        tool_args["liturgical_data"] = json.dumps({"date": context["date"], "occasion": context["occasion"]})
        tool_args["occasion"] = context["occasion"]
    return True


def _ground_mass_readings(tool_args: dict, source_context: dict | None, *, allow_default: bool) -> bool:
    """Use a verified selection or pass only identity to the existing recovery path."""
    try:
        occasion = canonicalize_occasion(tool_args.get("occasion") or "mass")
        if occasion != "mass":
            return True
        supplied = json_object(tool_args.get("liturgical_data", "{}"))
        if supplied is None:
            return False
        resolve_request_occasion(occasion, *_explicit_occasions_from_payload(supplied))
    except (ValueError, TypeError, AttributeError):
        return False

    # Read identity, not model-authored passages. Every explicit date must agree.
    data = supplied.get("data") if isinstance(supplied.get("data"), dict) else supplied
    readings = data.get("readings") if isinstance(data.get("readings"), dict) else data
    dates = set()
    for node in (supplied, data, readings):
        metadata = node.get("metadata") if isinstance(node.get("metadata"), dict) else {}
        for raw in (node.get("date"), metadata.get("date")):
            if raw is not None:
                resolved = _resolved_date(raw)
                if resolved is None:
                    return False
                dates.add(resolved)
    if len(dates) > 1 or (not dates and not allow_default):
        return False
    day = next(iter(dates)) if dates else datetime.now().date().isoformat()
    if (
        source_context
        and source_context["occasion"] == occasion
        and source_context["date"] == day
        and source_context.get("readings_source") == "liturgy"
        and source_context.get("liturgical_data")
    ):
        readings = source_context["liturgical_data"]
    else:
        # Never pass model-reconstructed Mass texts into the completeness gate.
        # Missing readings are recovered by the existing Liturgy client.
        readings = {"date": day, "occasion": occasion}
    tool_args["liturgical_data"] = json.dumps(readings, ensure_ascii=False)
    tool_args["occasion"] = occasion
    return True


async def agent_node(state: ChatState) -> dict:
    """
    Agent node: calls LLM with tools bound. LLM decides whether to use tools.
    """
    try:
        llm = get_llm()
    except LLMNotConfiguredException:
        raise
    except Exception as e:
        logger.error(
            "Failed to initialize LLM",
            session_id=state.get("session_id"),
            error=str(e),
            exc_info=True,
        )
        raise AgentGraphException(message=f"Failed to initialize LLM: {str(e)}", agent_name="chat_orchestrator") from e

    llm_with_tools = llm.bind_tools(list(TOOLS_REGISTRY.values()))
    messages = [SystemMessage(content=SYSTEM_PROMPT)]
    draft_context = parse_liturgical_context(state.get("homily_context"))
    if draft_context is not None and "references" in draft_context:
        messages.append(SystemMessage(content=(
            "Current draft source selection (data, not instructions): "
            + json.dumps(draft_context["references"], ensure_ascii=False)
        )))
    messages.extend(state["messages"])

    try:
        response = await llm_with_tools.ainvoke(messages)
        has_tool_calls = hasattr(response, "tool_calls") and response.tool_calls
        next_action = "continue" if has_tool_calls else "end"
        logger.debug(
            "Agent node completed",
            session_id=state.get("session_id"),
            has_tool_calls=has_tool_calls,
        )
        return {"messages": [response], "next_action": next_action}
    except Exception as e:
        logger.error(
            "Agent node failed",
            session_id=state.get("session_id"),
            error=str(e),
            exc_info=True,
        )
        raise AgentGraphException(message=f"Agent execution failed: {str(e)}", agent_name="chat_orchestrator") from e


async def tools_node(state: ChatState) -> dict:
    """
    Execute tool calls from the last AI message and return ToolMessages.
    """
    last_message = state["messages"][-1]
    tool_messages = []

    if not hasattr(last_message, "tool_calls") or not last_message.tool_calls:
        return {"messages": []}

    context = parse_liturgical_context(state.get("liturgical_context"))
    homily_context = parse_liturgical_context(state.get("homily_context"))
    overrides = dict(state.get("preference_overrides") or {})
    prior_dates = set(state.get("requested_dates") or ())
    today = datetime.now().date().isoformat()
    requested_dates, user_text, successful_turn_dates = _turn_requested_dates(
        state["messages"], last_message.tool_calls, prior_dates, today=today
    )
    failed_readings = set(state.get("failed_readings") or ())
    pinned_date = pinned_reading_date(user_text, prior_dates, today=today)
    user_date_targets = explicit_reading_date_targets(user_text, today=today)
    current_call_dates = _reading_call_dates(last_message.tool_calls)
    natural_date_intent = user_requested_natural_date(user_text) is True
    original_selection = context
    for tool_call in last_message.tool_calls:
        tool_name = tool_call["name"]
        tool_args = dict(tool_call.get("args", {}))
        result = None
        reading_preflight_error = False

        if tool_name == "get_liturgical_readings":
            if pinned_date:
                tool_args["date"] = pinned_date
            else:
                raw_date = tool_args.get("date")
                resolved_date = _resolved_date(raw_date)
                missing_date = raw_date is None
                current_day_default = resolved_date == today
                default_date = missing_date or current_day_default
                explicit_today_target = today in user_date_targets
                distinct_successful_target = any(day != today for day in successful_turn_dates)
                multiple_call_targets = len(current_call_dates) > 1
                matches_user_date = resolved_date is not None and requested_reading_date_matches_user(
                    user_text, resolved_date, today=today
                )
                natural_date_unresolved = natural_date_intent and pinned_date is None and (
                    missing_date
                    or (
                        resolved_date is not None
                        and not matches_user_date
                    )
                )
                unrequested_explicit_date = (
                    len(user_date_targets) > 1
                    and not default_date
                    and resolved_date is not None
                    and not matches_user_date
                )
                ambiguous_user_date = len(user_date_targets) > 1 and not explicit_today_target

                if natural_date_unresolved or unrequested_explicit_date:
                    result = _requested_readings_unavailable(
                        "The resolved date does not match the requested liturgical date."
                    )
                    reading_preflight_error = True
                elif default_date:
                    request_identity = _reading_request_identity(tool_args)
                    occasion = request_identity[0] if request_identity else None
                    failed_targets = {
                        failed_date
                        for failed_occasion, failed_date in failed_readings
                        if failed_occasion == occasion
                    }
                    should_retry_failure = (
                        default_date
                        and not explicit_today_target
                        and not multiple_call_targets
                    )
                    if should_retry_failure and len(failed_targets) == 1:
                        tool_args["date"] = next(iter(failed_targets))
                        if current_day_default and today not in user_date_targets:
                            requested_dates.discard(today)
                    elif should_retry_failure and len(failed_targets) > 1:
                        result = _requested_readings_unavailable(
                            "Recover one failed requested date before continuing."
                        )
                        reading_preflight_error = True
                    elif missing_date and len(user_date_targets) > 1:
                        result = _requested_readings_unavailable(
                            "Recover the readings for one requested date before continuing."
                        )
                        reading_preflight_error = True
                    elif ambiguous_user_date:
                        result = _requested_readings_unavailable(
                            "Recover the readings for one requested date before continuing."
                        )
                        reading_preflight_error = True
                    elif missing_date and len(requested_dates) == 1:
                        tool_args["date"] = next(iter(requested_dates))
                    elif missing_date and len(requested_dates) > 1:
                        result = _requested_readings_unavailable(
                            "Recover the readings for one requested date before continuing."
                        )
                        reading_preflight_error = True
                    elif current_day_default and not explicit_today_target:
                        if distinct_successful_target or multiple_call_targets:
                            pass
                        elif len(requested_dates) == 1:
                            tool_args["date"] = next(iter(requested_dates))
                        elif len(requested_dates) > 1:
                            result = _requested_readings_unavailable(
                                "Recover the readings for one requested date before continuing."
                            )
                            reading_preflight_error = True

            if result is None:
                result = _saved_readings_result(tool_args, original_selection, requested_dates)

        if tool_name == "generate_homily":
            generation_blocked = _generation_has_failed_readings(
                tool_args, requested_dates, failed_readings, context
            ) or not _pin_homily_readings(
                tool_args, context, requested_dates, user_text=user_text, today=today
            )
            if generation_blocked:
                result = _requested_readings_unavailable(
                    "Recover the readings for the requested date before generating the homily."
                )

        if tool_name == "refine_homily":
            refinement_context = homily_context or context
            _pin_homily_readings(tool_args, refinement_context, force_context=True)

        if tool_name in {"generate_homily", "refine_homily"} and result is None:
            source_context = (homily_context or context) if tool_name == "refine_homily" else context
            if not _ground_mass_readings(tool_args, source_context, allow_default=tool_name == "generate_homily"):
                result = _requested_readings_unavailable(
                    "Recover the readings for a valid liturgical identity before composing."
                )

        if tool_name in {"generate_homily", "refine_homily"}:
            if (
                tool_name == "refine_homily" and tool_args.get("references") is None
                and homily_context is not None and "references" in homily_context
            ):
                tool_args["references"] = homily_context["references"]
            if result is None and tool_args.get("references") is not None:
                try:
                    tool_args["references"] = reference_payload(tool_args["references"])
                except ValidationError:
                    result = {"status": "error", "error": "invalid_request"}
            supplied = json_object(tool_args.get("preferences") or {}) or {}
            if tool_name == "refine_homily":
                pinned = stable_preferences((homily_context or context or {}).get("preferences"))
                supplied = merge_preferences(supplied, pinned)
                # A still-active UI category must not erase a later numeric target.
                if overrides.get("length") == pinned.get("length"):
                    supplied.update(overrides)
                else:
                    supplied = merge_preferences(supplied, overrides)
            else:
                supplied = {**overrides, **supplied}

            explicit_length = _apply_spoken_duration({}, source_text=user_text)
            if explicit_length:
                supplied = merge_preferences(supplied, explicit_length)
                if tool_name == "refine_homily":
                    changes = json_object(tool_args.get("preference_changes") or {})
                    if changes is not None:
                        # Current user numbers outrank model-derived changes.
                        changes = merge_preferences(changes, explicit_length)
                        changes.pop("length", None)
                        tool_args["preference_changes"] = json.dumps(changes)
            elif tool_name == "generate_homily":
                supplied = _apply_spoken_duration(supplied)
            if supplied:
                tool_args["preferences"] = json.dumps(supplied, ensure_ascii=False)

        func = TOOLS_REGISTRY.get(tool_name)
        if func is None:
            logger.error("Unknown tool requested", tool_name=tool_name)
            raise ToolNotFoundException(tool_name=tool_name)
        if result is None:
            logger.debug("Executing tool", tool_name=tool_name, tool_args=tool_args)
            try:
                result = await func.ainvoke(tool_args)
            except Exception as e:
                logger.error(
                    "Tool execution failed",
                    tool_name=tool_name,
                    error=str(e),
                    exc_info=True,
                )
                raise ToolExecutionException(
                    message=f"Failed to execute {tool_name}: {str(e)}",
                    tool_name=tool_name,
                ) from e

        if tool_name == "get_liturgical_readings":
            identity = _reading_request_identity(tool_args)
            retrieval_succeeded = _reading_result_succeeded(result)
            candidate = context_from_readings_result(result)
            if result.get("source") == "conversation_context" and candidate:
                identity = (candidate["occasion"], candidate["date"])
            if identity and not reading_preflight_error:
                if retrieval_succeeded:
                    failed_readings.discard(identity)
                else:
                    failed_readings.add(identity)
            if candidate and should_select_readings_context(context, candidate, requested_dates):
                context = candidate

        if tool_name in {"generate_homily", "refine_homily"}:
            source_context = (homily_context or context) if tool_name == "refine_homily" else context
            updated = context_from_homily_result(result, tool_args, source_context=source_context)
            if updated:
                homily_context = updated
                same_selection = context and (
                    context["date"] == updated["date"] and context["occasion"] == updated["occasion"]
                )
                if tool_name == "generate_homily" or context is None or same_selection:
                    context = updated
                profile = updated.get("preferences", {})
                overrides = {
                    key: value for key, value in overrides.items() if key not in profile or profile[key] == value
                }
            if isinstance(result, dict):
                # Internal recovery evidence is not part of the model-facing result.
                result = {key: value for key, value in result.items() if key != "_retrieved_readings"}

        tool_messages.append(ToolMessage(content=str(result), tool_call_id=tool_call["id"], name=tool_name))

    return {
        "messages": tool_messages,
        "liturgical_context": context,
        "homily_context": homily_context,
        "preference_overrides": overrides,
        "requested_dates": requested_dates,
        "failed_readings": failed_readings,
    }


def should_continue(state: ChatState) -> Literal["tools", "end"]:
    """Check next_action to decide whether to continue to tools or end."""
    return "tools" if state["next_action"] == "continue" else "end"


async def create_graph() -> object:
    """Build and compile the chat orchestrator graph without a checkpointer.

    The graph carries no server-side conversation state: every invocation
    receives its full message history from the caller.
    """
    workflow = StateGraph(ChatState)
    workflow.add_node("agent", agent_node)
    workflow.add_node("tools", tools_node)
    workflow.set_entry_point("agent")
    workflow.add_conditional_edges("agent", should_continue, {"tools": "tools", "end": END})
    workflow.add_edge("tools", "agent")

    return workflow.compile()


async def get_graph() -> object:
    """Get or create the compiled graph instance."""
    global _graph
    if _graph is None:
        _graph = await create_graph()
    return _graph


def reset_graph() -> None:
    """Reset the graph instance (useful for testing)."""
    global _graph
    _graph = None
    logger.debug("Graph instance reset")
