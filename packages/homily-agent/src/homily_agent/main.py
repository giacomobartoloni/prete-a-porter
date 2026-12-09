"""
Homily Agent main entry point.

Provides A2A protocol server for homily generation.
"""

import asyncio
import sys
import argparse
import logging
import os
from typing import Any, Dict, Literal, Optional

import uvicorn

from prete_agent_support.tls import server_tls_options

from .blocking import run_blocking
from .sdk import create_homily_app

# Lazy imports to avoid heavy dependencies at startup
# from .state import HomilyAgentState, LiturgicalReading, UserPreferences
# from .graph import create_homily_graph, GraphState
# from .generator import HomilyGenerator
# from .rag import RetrievalService, load_theological_corpus

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


class HomilyAgentHandler:
    """
    Handler for A2A protocol requests to the Homily Agent.

    Implements the AgentHandler interface for A2A server.
    """

    def __init__(self):
        """Initialize the handler."""
        self.retrieval_service: Optional["RetrievalService"] = None
        self.graph = None
        self._initialization_lock = asyncio.Lock()

    def _ensure_initialized(self) -> None:
        """Lazy initialization of services."""
        if self.graph is None:
            # Lazy imports to avoid heavy dependencies at startup
            from .state import HomilyAgentState, LiturgicalReading, UserPreferences
            from .graph import create_homily_graph, GraphState
            from .generator import HomilyGenerator
            from .rag import RetrievalService, load_theological_corpus

            try:
                self.retrieval_service = None if os.getenv("TEST_MODE") == "true" else load_theological_corpus()
            except Exception as e:
                logger.warning(f"Could not load theological corpus: {e}")
                self.retrieval_service = RetrievalService()

            generator = HomilyGenerator(self.retrieval_service)
            self.graph = create_homily_graph(self.retrieval_service, generator)
            logger.info("Homily Agent initialized")

    async def __call__(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle A2A method calls.

        Supported methods:
        - generate: Generate a new homily
        - refine: Refine an existing homily
        - adjust_tone: Adjust tone of a homily


        Args:
            method: Agent method name
            params: Method parameters

        Returns:
            Result dictionary

        Raises:
            ValueError: If method unknown or params invalid
        """
        async with self._initialization_lock:
            if self.graph is None:
                await run_blocking(self._ensure_initialized)

        if method == "generate":
            return await self._generate_homily(params)
        elif method == "refine":
            return await self._refine_homily(params)
        elif method == "adjust_tone":
            return await self._adjust_tone(params)
        else:
            raise ValueError(f"Unknown method: {method}")

    async def _invoke_graph(
        self,
        params: Dict[str, Any],
        intent: Literal["generate", "refine", "adjust"],
    ) -> Dict[str, Any]:
        """Execute graph with given parameters and intent."""
        from .state import HomilyAgentState, LiturgicalReading, UserPreferences
        from .graph import GraphState

        liturgical_data = params.get("liturgical_data")
        occasion = params.get("occasion", "mass")
        preferences = params.get("preferences", {})
        existing_draft = params.get("existing_draft")

        if occasion not in ("mass", "marriage", "baptism", "funeral"):
            raise ValueError(f"Invalid liturgical occasion: {occasion}")
        if liturgical_data:
            liturgical_data = dict(liturgical_data)
            liturgical_data.setdefault("occasion", occasion)
            if isinstance(liturgical_data.get("metadata"), dict):
                liturgical_data["metadata"] = dict(liturgical_data["metadata"])
                liturgical_data["metadata"].setdefault("occasion", occasion)
            lit_reading = LiturgicalReading(**liturgical_data)
            if "metadata" not in liturgical_data:
                lit_reading.metadata.occasion = occasion
                lit_reading.metadata.date = lit_reading.date
            if lit_reading.occasion != occasion or lit_reading.metadata.occasion != occasion:
                raise ValueError(
                    f"Liturgical occasion conflict: request={occasion}, "
                    f"data={lit_reading.occasion}, metadata={lit_reading.metadata.occasion}"
                )
        else:
            lit_reading = None
        user_prefs = UserPreferences(**preferences) if preferences else UserPreferences()

        initial_state = HomilyAgentState(
            intent=intent,
            liturgical_data=lit_reading,
            occasion=occasion,
            user_preferences=user_prefs,
            existing_draft=existing_draft,
            references=params.get("references") or [],
        )

        graph_state: GraphState = {"homily_state": initial_state}
        final_state = await self.graph.ainvoke(graph_state)
        homily_state = final_state["homily_state"]

        if homily_state.error:
            raise RuntimeError(homily_state.error)
        if not homily_state.generated_homily:
            raise RuntimeError("No homily generated")
        validation = homily_state.validation or {}
        if validation.get("valid") is False:
            raise RuntimeError(
                "; ".join(validation.get("issues") or ["Homily failed structural validation"])
            )

        from .composition import length_warning

        result = {
            "homily": homily_state.generated_homily.model_dump(),
            "sources": homily_state.theological_sources or [],
        }
        warning = length_warning(homily_state.generated_homily, user_prefs)
        if warning is not None:
            result["length_warning"] = warning
        return result

    async def _generate_homily(self, params: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return {"status": "success", "data": await self._invoke_graph(params, "generate")}
        except Exception as e:
            logger.error(f"Error generating homily: {e}")
            raise

    async def _refine_homily(self, params: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return {"status": "success", "data": await self._invoke_graph(params, "refine")}
        except Exception as e:
            logger.error(f"Error refining homily: {e}")
            raise

    async def _adjust_tone(self, params: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return {"status": "success", "data": await self._invoke_graph(params, "adjust")}
        except Exception as e:
            logger.error(f"Error adjusting tone: {e}")
            raise


async def serve_http(host: str = "0.0.0.0", port: int = 8002):
    """Serve the specialist over the official A2A SDK."""
    agent_url = os.getenv("AGENT_URL") or f"http://localhost:{port}"
    tls = server_tls_options(agent_url)
    app = create_homily_app(
        HomilyAgentHandler(),
        agent_url=agent_url,
    )
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, **tls))
    await server.serve()


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(description="Homily Generation Agent")
    parser.add_argument("--host", default="0.0.0.0", help="Host to bind HTTP server")
    parser.add_argument("--port", type=int, default=8002, help="HTTP port")

    args = parser.parse_args()

    logger.info(f"Starting Homily Agent HTTP server on {args.host}:{args.port}")

    try:
        asyncio.run(serve_http(host=args.host, port=args.port))
    except KeyboardInterrupt:
        logger.info("Server stopped by user")
    except Exception as e:
        logger.error(f"Server error: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
