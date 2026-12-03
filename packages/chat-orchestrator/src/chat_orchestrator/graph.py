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

from .config import SYSTEM_PROMPT, get_llm
from .context import (
    context_from_readings_result,
    effective_preferences,
    json_object,
    parse_liturgical_context,
    pinned_reading_date,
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
    _has_explicit_homily_length,
    _normalize_date,
    canonicalize_occasion,
    calculate_date,
    generate_homily,
    get_current_date,
    get_liturgical_lectionary,
    get_liturgical_readings,
    refine_homily,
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
    prior_reading_lookups: bool = False,
) -> tuple[set[str], str]:
    user_index = max(
        (index for index, message in enumerate(messages) if getattr(message, "type", None) in {"human", "user"}),
        default=-1,
    )
    user_text = str(messages[user_index].content) if user_index >= 0 else ""
    return (
        requested_reading_dates(
            user_text,
            tool_calls,
            prior_dates,
            prior_reading_lookups,
            today=datetime.now().date().isoformat(),
        ),
        user_text,
    )


def _saved_readings_result(tool_args: dict, context: dict | None, requested_dates: set[str]) -> dict | None:
    """Reuse saved readings unless the tool requests a different non-default date."""
    if not context or not context.get("liturgical_data"):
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
    implicit_today = raw_date == today and today not in requested_dates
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
        if occasion != "mass" or (context and occasion != context["occasion"]):
            return True

    natural_date_match = None
    if not force_context:
        natural_date_match = user_requested_natural_date(user_text, context["date"] if context else None)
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
        raw_data = tool_args.get("liturgical_data", "{}")
        supplied = json_object(raw_data) or {}
        from .tools import _map_liturgical_data

        mapped = _map_liturgical_data(supplied)
    except (ValueError, TypeError, AttributeError):
        mapped = {}
    if mapped.get("date") != context["date"] or tool_args.get("occasion") != context["occasion"]:
        # A metadata-only legacy context can still prevent an accidental date drift.
        tool_args["liturgical_data"] = json.dumps(context, ensure_ascii=False)
        tool_args["occasion"] = context["occasion"]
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
    messages = [SystemMessage(content=SYSTEM_PROMPT)] + state["messages"]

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
    prior_reading_lookups = bool(state.get("reading_lookups_started"))
    requested_dates, user_text = _turn_requested_dates(
        state["messages"], last_message.tool_calls, prior_dates, prior_reading_lookups
    )
    failed_readings = set(state.get("failed_readings") or ())
    reading_calls = [call for call in last_message.tool_calls if call.get("name") == "get_liturgical_readings"]
    original_selection = context
    for tool_call in last_message.tool_calls:
        tool_name = tool_call["name"]
        tool_args = dict(tool_call.get("args", {}))
        result = None

        if tool_name == "get_liturgical_readings":
            pinned_date = pinned_reading_date(
                user_text,
                prior_dates,
                prior_reading_lookups,
                today=datetime.now().date().isoformat(),
            )
            if pinned_date:
                tool_args["date"] = pinned_date
            elif tool_args.get("date") is None and len(requested_dates) == 1:
                tool_args["date"] = next(iter(requested_dates))
            result = _saved_readings_result(tool_args, original_selection, requested_dates)

        if tool_name == "generate_homily":
            generation_blocked = _generation_has_failed_readings(
                tool_args, requested_dates, failed_readings, context
            ) or not _pin_homily_readings(tool_args, context, requested_dates, user_text=user_text)
            if generation_blocked:
                result = {
                    "status": "error",
                    "error": "requested_readings_unavailable",
                    "message": "Recover the readings for the requested date before generating the homily.",
                }

        if tool_name == "refine_homily":
            refinement_context = homily_context or context
            _pin_homily_readings(tool_args, refinement_context, force_context=True)

        if tool_name == "refine_homily":
            supplied_preferences = json_object(tool_args.get("preferences") or {}) or {}
            pinned = stable_preferences((homily_context or context or {}).get("preferences"))
            # Always pin, including malformed/defaultable model snapshots.
            # Current textual changes are applied last by the tool wrapper.
            supplied_preferences = {**supplied_preferences, **pinned, **overrides}
            if supplied_preferences:
                tool_args["preferences"] = json.dumps(supplied_preferences)

        if tool_name in {"generate_homily", "refine_homily"}:
            supplied_preferences = json_object(tool_args.get("preferences") or {}) or {}
            if tool_name == "refine_homily":
                updated_preferences = (
                    _apply_spoken_duration(supplied_preferences, source_text=user_text)
                    if _has_explicit_homily_length(user_text)
                    else supplied_preferences
                )
            else:
                length_source = user_text if _has_explicit_homily_length(user_text) else None
                updated_preferences = _apply_spoken_duration(supplied_preferences, source_text=length_source)
            if updated_preferences.get("target_word_count") != supplied_preferences.get("target_word_count"):
                tool_args["preferences"] = json.dumps(updated_preferences, ensure_ascii=False)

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
            if identity:
                if retrieval_succeeded:
                    failed_readings.discard(identity)
                else:
                    failed_readings.add(identity)
            if candidate and should_select_readings_context(context, candidate, requested_dates):
                context = candidate

        if (
            tool_name in {"generate_homily", "refine_homily"}
            and isinstance(result, dict)
            and result.get("status") == "success"
            and not result.get("error")
        ):
            data = result.get("data")
            homily = data.get("homily") if isinstance(data, dict) else None
            if isinstance(homily, dict):
                updated = parse_liturgical_context(
                    {
                        "date": homily.get("liturgical_date") or (context or {}).get("date"),
                        "occasion": homily.get("occasion") or tool_args.get("occasion"),
                        "liturgical_data": json_object(tool_args.get("liturgical_data")),
                        "preferences": effective_preferences(tool_args),
                    }
                )
                if updated:
                    homily_context = updated
                    same_selection = context and (
                        context["date"] == updated["date"] and context["occasion"] == updated["occasion"]
                    )
                    if tool_name == "generate_homily" or context is None:
                        context = updated
                    elif same_selection:
                        selected_readings = context.get("liturgical_data") or updated.get("liturgical_data")
                        context = {**updated, **({"liturgical_data": selected_readings} if selected_readings else {})}
                    profile = updated.get("preferences", {})
                    overrides = {
                        key: value for key, value in overrides.items() if key not in profile or profile[key] == value
                    }

        tool_messages.append(ToolMessage(content=str(result), tool_call_id=tool_call["id"], name=tool_name))

    return {
        "messages": tool_messages,
        "liturgical_context": context,
        "homily_context": homily_context,
        "preference_overrides": overrides,
        "requested_dates": requested_dates,
        "failed_readings": failed_readings,
        "reading_lookups_started": prior_reading_lookups or bool(reading_calls),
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
