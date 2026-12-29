FROM mcr.microsoft.com/playwright:v1.63.0-noble@sha256:eff16c30e6f3f4af0a03fa4b706120d5e9b0891c344a27d64559aff5900a4a27
ENV DEBIAN_FRONTEND=noninteractive PIP_DISABLE_PIP_VERSION_CHECK=1 UV_PYTHON=python3.12 UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
COPY docker/verifier/certs/ /usr/local/share/ca-certificates/extra/
RUN update-ca-certificates \
 && apt-get update \
 && apt-get install -y --no-install-recommends postgresql-16 zip \
 && rm -rf /var/lib/apt/lists/*
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    NODE_EXTRA_CA_CERTS=/etc/ssl/certs/ca-certificates.crt UV_NATIVE_TLS=1
COPY --from=ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 /uv /usr/local/bin/uv
WORKDIR /tracer
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project
COPY ui/package.json ui/package-lock.json ./ui/
RUN cd ui && npm ci --no-audit --no-fund
COPY . .
RUN uv sync --frozen && rm -rf docker/verifier/certs
RUN cd ui && npm run build
ENV PATH="/opt/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 TRACER_UI_DIR=/tracer/ui/dist
ENTRYPOINT ["/bin/bash", "/tracer/docker/verifier/entrypoint.sh"]
