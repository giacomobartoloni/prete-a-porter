"""Generate or revise homilies from scripture and bounded theological context."""

import json
import logging
import os
from typing import Any

from prete_agent_support.llm import create_llm

from homily_agent.blocking import run_blocking
from homily_agent.composition import compose, effective_word_target
from homily_agent.rag import RetrievalService
from homily_agent.rag.references import (
    Reference,
    extract_references,
    metadata_reference,
    resolve_reference,
    source_label,
)
from homily_agent.rag.retrieval import LookupLimitExceeded, RetrievedDocument
from homily_agent.state import GeneratedHomily, LiturgicalReading, UserPreferences

logger = logging.getLogger(__name__)


class HomilyGenerator:
    """One content owner for generation and full-draft revision.

    Provider calls use the native asynchronous model interface with a
    configured timeout and zero provider retries. Synchronous local retrieval
    is offloaded and remains owned until its worker exits.
    """

    def __init__(self, retrieval_service: RetrievalService | None = None, llm: Any = None):
        self.retrieval_service = retrieval_service
        self.llm = llm

    def _model(self) -> Any:
        if self.llm is None:
            if os.getenv("TEST_MODE") == "true":
                from homily_agent.testing import FixtureHomilyModel

                self.llm = FixtureHomilyModel()
            else:
                timeout = float(os.getenv("HOMILY_MODEL_TIMEOUT_SECONDS", "45"))
                max_tokens = int(os.getenv("HOMILY_MAX_OUTPUT_TOKENS", "4096"))
                if not 0 < timeout <= 300 or not 512 <= max_tokens <= 32768:
                    raise ValueError("Invalid homily model timeout or output token budget")
                model = create_llm(timeout=timeout, max_retries=0, max_tokens=max_tokens)
                effort = os.getenv("HOMILY_OPENAI_REASONING_EFFORT", "").strip()
                json_mode = os.getenv("HOMILY_OPENAI_JSON_MODE", "false").strip().lower()
                if json_mode not in {"true", "false"}:
                    raise ValueError("HOMILY_OPENAI_JSON_MODE must be true or false")
                options = {}
                if (effort or json_mode == "true") and not type(model).__module__.startswith("langchain_openai"):
                    raise ValueError("Homily JSON/reasoning options require an OpenAI-compatible model")
                if effort:
                    if effort not in {"none", "minimal", "low", "medium", "high", "xhigh", "max"}:
                        raise ValueError("Invalid homily reasoning effort")
                    options["reasoning_effort"] = effort
                if json_mode == "true":
                    options["response_format"] = {"type": "json_object"}
                if options:
                    model = model.bind(**options)
                self.llm = model
        return self.llm

    def _sources(self, query: str, references: tuple[Reference, ...] = ()) -> list[dict[str, str]]:
        if self.retrieval_service is None:
            return []
        documents: list[RetrievedDocument] = []
        for reference in references:
            try:
                result = resolve_reference(self.retrieval_service, reference)
            except LookupLimitExceeded:
                logger.warning("Canonical reference lookup exceeded its result limit")
            except Exception:
                logger.warning("Canonical reference lookup unavailable")
            else:
                documents.extend(result.documents)
        try:
            documents.extend(self.retrieval_service.retrieve(query))
        except Exception:
            logger.warning("Semantic retrieval unavailable; retaining canonical evidence")
        sources: list[dict[str, str]] = []
        seen: set[str] = set()
        remaining = 11998
        for document in documents:
            if document.chunk_id is not None and document.chunk_id in seen:
                continue
            actual = metadata_reference({"source": document.source, **(document.metadata or {})})
            label = source_label(actual) if actual is not None else document.source[:512]
            source = {"id": f"S{len(sources) + 1}", "source": label, "content": ""}
            overhead = len(json.dumps(source, ensure_ascii=False)) + 2
            available = min(2500, remaining - overhead)
            if available <= 0:
                break
            body = document.content.strip()
            if actual is not None:
                # A canonical label must not claim a range that was silently truncated.
                source["content"] = body
                cost = len(json.dumps(source, ensure_ascii=False)) + 2
                if len(body) > 2500 or cost > remaining:
                    continue
            else:
                source["content"] = body[:available]
                # Escaped quotes/newlines count toward the serialized context too.
                while source["content"]:
                    cost = len(json.dumps(source, ensure_ascii=False)) + 2
                    if cost <= remaining:
                        break
                    source["content"] = source["content"][: max(0, len(source["content"]) - (cost - remaining))]
            if not source["content"]:
                continue
            sources.append(source)
            if document.chunk_id is not None:
                seen.add(document.chunk_id)
            remaining -= cost
        return sources

    async def generate(
        self,
        liturgical_data: LiturgicalReading,
        occasion: str,
        preferences: UserPreferences,
        existing_draft: str | None = None,
    ) -> tuple[GeneratedHomily, list[str]]:
        """Compose complete sections; a supplied draft requests a real rewrite."""
        if existing_draft is not None and not existing_draft.strip():
            raise ValueError("The existing draft must not be blank")
        query = " ".join(
            [occasion, liturgical_data.gospel.text[:1200], *(preferences.themes or []), *(preferences.parables or [])]
        )
        references = extract_references(
            [*(preferences.parables or []), *(preferences.themes or [])],
            # Revision instructions may name a source to remove, not to recover.
            instructions=preferences.instructions if existing_draft is None else None,
        )
        request = {
            "operation": "refine" if existing_draft is not None else "generate",
            "readings": liturgical_data.model_dump(),
            "occasion": occasion,
            "preferences": preferences.model_dump(),
            "target_word_count": effective_word_target(preferences),
            "existing_draft": existing_draft,
            "sources": await run_blocking(self._sources, query, references),
        }
        return await compose(self._model(), request)
