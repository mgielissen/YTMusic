# syntax=docker/dockerfile:1
#
# YT Music ad-free player — runtime image.
# app/static/tailwind.css is pre-built and committed, so the build needs
# nothing but Python (no npm, no Tailwind CLI).
#
#   docker build -t ytmusic .          OR:   docker compose up -d --build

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
