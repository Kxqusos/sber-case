FROM ghcr.io/astral-sh/uv:latest AS uv
FROM python:3.13-slim AS dependencies
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --locked --no-dev --no-install-project

FROM python:3.13-slim
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get -o Acquire::Retries=2 update \
    && apt-get install -y --no-install-recommends djvulibre-bin util-linux \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
RUN useradd --system --uid 10001 --no-create-home service \
    && mkdir /app/storage && chown service /app/storage
COPY --from=dependencies /app/.venv .venv
COPY alembic.ini .
COPY migrations migrations
COPY app app
USER service
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
