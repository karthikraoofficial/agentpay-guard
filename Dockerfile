# One image for the API, the consent worker, the Demo runner and the one-shot migration (infra/docker-compose.prod.yml).
FROM python:3.12.11-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.8.15 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1

WORKDIR /app
# Dependencies first, so a code change doesn't reinstall them.
COPY pyproject.toml uv.lock ./
# The MCP server is a workspace member (#378): its pyproject is needed to resolve.
COPY packages/agentpay-guard-mcp/pyproject.toml packages/agentpay-guard-mcp/
RUN uv sync --locked --no-dev --no-install-workspace
COPY . .
RUN uv sync --locked --no-dev

RUN useradd --system --no-create-home app
USER app
ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000
CMD ["uvicorn", "api.main:asgi_app", "--factory", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*"]
