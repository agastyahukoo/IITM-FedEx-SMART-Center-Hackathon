FROM node:22-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS ui
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY ui/ ./
RUN npm run build

FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS app
COPY --from=ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock LICENSE NOTICE ./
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

FROM app AS operations
USER root
RUN apt-get update && apt-get install -y --no-install-recommends postgresql-client-17 && rm -rf /var/lib/apt/lists/*
COPY tools/backup.py ./tools/backup.py
USER tracer

FROM app AS service
