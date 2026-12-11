# syntax=docker/dockerfile:1
#
# YT Music ad-free player — multi-stage build, no npm needed:
#   1. assets   Tailwind CSS via the standalone CLI binary
#   2. runtime  python:slim + uv, non-root, library/secret in /data

# ---------------------------------------------------------------- assets
FROM debian:trixie-slim AS assets
ARG TAILWIND_VERSION=v4.3.3
ARG TARGETARCH
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL -o /usr/local/bin/tailwindcss \
      "https://github.com/tailwindlabs/tailwindcss/releases/download/${TAILWIND_VERSION}/tailwindcss-linux-$([ "${TARGETARCH:-amd64}" = arm64 ] && echo arm64 || echo x64)" \
 && chmod +x /usr/local/bin/tailwindcss
WORKDIR /src
# @source directives: ../templates + ./app.js, relative to input.css
COPY app/templates app/templates
COPY app/static    app/static
RUN tailwindcss -i app/static/input.css -o app/static/tailwind.css --minify

# --------------------------------------------------------------- runtime
FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    YTM_HOST=0.0.0.0 \
    YTM_PORT=8090 \
    YTM_DATA_DIR=/data
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/
WORKDIR /app

# dependencies first: cached until pyproject/uv.lock change
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app/ ./app/
COPY --from=assets /src/app/static/tailwind.css ./app/static/tailwind.css
RUN uv sync --frozen --no-dev \
 && useradd --uid 1000 --create-home appuser \
 && mkdir -p /data \
 && chown -R appuser:appuser /app /data

USER appuser
EXPOSE 8090
VOLUME /data
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python3 -c 'import os,urllib.request; urllib.request.urlopen("http://127.0.0.1:%s/login" % os.environ.get("YTM_PORT","8090"), timeout=4)'

CMD ["/app/.venv/bin/serve"]
