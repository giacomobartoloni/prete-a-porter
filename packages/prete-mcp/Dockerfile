# Prete-mcp Dockerfile — standalone MCP adapter
# Chainlit native conversational UI on port 8000 (published as 127.0.0.1:3000)

FROM python:3.12-slim AS base

# Install UV for fast dependency management
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Set environment variables
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_SYSTEM_PYTHON=1

# Set working directory
WORKDIR /app

# Stage 1: Copy dependency files FIRST (for layer caching)
COPY packages/prete-agent-support/pyproject.toml /app/packages/prete-agent-support/
COPY packages/chat-core/pyproject.toml /app/packages/chat-core/
COPY packages/prete-mcp/pyproject.toml /app/packages/prete-mcp/
COPY packages/prete-mcp/uv.lock /app/packages/prete-mcp/

# Stage 2: Copy local dependency sources (both are editable path deps)
COPY packages/prete-agent-support /app/packages/prete-agent-support
COPY packages/chat-core /app/packages/chat-core

# Stage 3: Set working directory to prete-chat
# Package-local frozen dependency resolution.
WORKDIR /app/packages/prete-mcp

# Stage 4: Install dependencies (cached if pyproject.toml/uv.lock unchanged)
RUN uv sync --frozen --no-install-project

# Stage 5: Copy source code (invalidates only this layer when code changes)
COPY packages/prete-mcp /app/packages/prete-mcp

# Stage 6: Install project
RUN uv sync --frozen

# Local development MCP port
EXPOSE 8004

# SDK app serves GET /health
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD uv run python -c "import httpx; exit(0 if httpx.get('http://localhost:8004/health', timeout=5.0).status_code == 200 else 1)"

ENTRYPOINT ["uv", "run", "--frozen", "uvicorn", "prete_mcp.main:app_factory", "--factory", "--host", "0.0.0.0", "--port", "8004"]
