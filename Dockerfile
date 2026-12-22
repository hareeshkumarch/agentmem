FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY server ./server
COPY sdk ./sdk
COPY mcp ./mcp
RUN uv sync --frozen --no-dev --package agentmem-store-server --extra fastembed --extra tiktoken --extra anthropic --extra otel
EXPOSE 8000
CMD ["sh", "-c", "uv run --no-dev agentmem-server migrate && uv run --no-dev agentmem-server serve --host 0.0.0.0 --port 8000"]
