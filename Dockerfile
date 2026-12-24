FROM node:22-slim AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ui/ ./
RUN npm run build

FROM python:3.12-slim AS app
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY tracer ./tracer
COPY alembic ./alembic
COPY alembic.ini ./
COPY config ./config
COPY playbooks ./playbooks
COPY prompts ./prompts
COPY schemas ./schemas
COPY --from=ui /ui/dist ./ui/dist
RUN uv sync --frozen --no-dev
ENV PATH="/app/.venv/bin:$PATH" TRACER_UI_DIR=/app/ui/dist
RUN useradd --system --uid 10001 tracer && mkdir -p /app/runs /snapshots && chown tracer /app/runs /snapshots
USER tracer
