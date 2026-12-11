"""Opt-in local FastAPI host; default Chainlit CLI remains unchanged."""

import os
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from chainlit.config import HeaderLink, config as chainlit_config
from chainlit.server import app as chainlit_app
from chainlit.utils import mount_chainlit
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine

from . import config
from .api_key_routes import PAGE, create_router
from .api_keys import KeyStore


def app_factory() -> FastAPI:
    config.validate()
    database_url = config.database_url()
    if database_url is None:
        raise config.ConfigurationError("MCP credentials require PostgreSQL and login")
    secret = os.getenv("MCP_INTERNAL_KEY", "")
    if len(secret) < 32 or not secret.isascii() or any(ch.isspace() for ch in secret):
        raise config.ConfigurationError("MCP_INTERNAL_KEY must be an ASCII token of at least 32 characters")
    if secret in {os.getenv("CHAINLIT_AUTH_SECRET"), os.getenv("ORCHESTRATOR_API_KEY")}:
        raise config.ConfigurationError("MCP_INTERNAL_KEY must be separate from existing credentials")
    origin = os.getenv("CHAINLIT_URL", "http://localhost:3000").rstrip("/")
    parsed = urlsplit(origin)
    if (parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
            or origin != f"http://{parsed.netloc}"):
        raise config.ConfigurationError("MCP account management is local-only")
    engine = create_async_engine(database_url, hide_parameters=True, pool_size=2, max_overflow=0,
                                 pool_timeout=3, connect_args={"timeout": 3, "server_settings": {"statement_timeout": "3000"}})
    store = KeyStore(engine)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Starlette does not run mounted lifespans. Preserve Chainlit startup
        # and shutdown, including its stock process-exit behavior on shutdown.
        try:
            await store.check_schema()
        except BaseException:
            await engine.dispose()
            raise
        async with chainlit_app.router.lifespan_context(chainlit_app):
            try:
                yield
            finally:
                await engine.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(create_router(store, origin=origin, service_key=secret))
    chainlit_config.run.headless = True
    chainlit_config.run.host = "0.0.0.0"
    chainlit_config.run.port = 8000
    mount_chainlit(app=app, target=str(Path(__file__).with_name("app.py")), path="")
    chainlit_config.ui.header_links = [
        *(chainlit_config.ui.header_links or []),
        HeaderLink(name="api_keys", display_name="Chiavi API", icon_url="/public/key.svg", url=PAGE, target="_self"),
    ]
    return app
