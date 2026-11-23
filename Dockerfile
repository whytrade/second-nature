# syntax=docker/dockerfile:1
# second-nature: web build (node) → API image (python + uv + ffmpeg), non-root.
#   docker compose --profile app up -d --build   (a server: SETUP.md)
# Inside the container the API binds 0.0.0.0 (the only way to reach it through
# the published port); compose publishes it on 127.0.0.1 only, and the world
# reaches it through the TLS proxy in front (the `tls` service).

FROM node:22-bookworm-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.13-slim-bookworm AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir uv==0.11.32
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY alembic.ini migration_helpers.py ./
COPY alembic ./alembic
COPY backend ./backend
COPY packs ./packs
# the linked-folder client, served at /api/folder-links/client.py
COPY scripts/link.py ./scripts/link.py
COPY --from=web /web/dist ./web/dist
RUN useradd --system --uid 10001 --no-create-home --home-dir /app app \
    && mkdir -p /data \
    && chown app:app /data
USER app
ENV PATH="/app/.venv/bin:$PATH" \
    APP_ENV=prod \
    BIND_HOST=0.0.0.0 \
    DATA_DIR=/data \
    WEB_DIST=/app/web/dist \
    WORKER_INLINE=1
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=5 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=2).status != 200)"]
# Migrations first (idempotent), then the API serving the built web app.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn backend.main:app --host \"$BIND_HOST\" --port 8000"]
