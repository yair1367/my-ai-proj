# syntax=docker/dockerfile:1

# ---------- 1) build the React app ----------
FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---------- 2) the API + the built app, in one image ----------
FROM python:3.11-slim AS app

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    FASTEMBED_CACHE_DIR=/opt/fastembed \
    PATH="/app/.venv/bin:$PATH" \
    DATABASE_PATH=/data/app.db \
    COOKIE_SECURE=1

RUN pip install --no-cache-dir uv
WORKDIR /app

# Dependencies first (cached unless pyproject.toml / uv.lock change).
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Bake the embedding model (ONNX, ~90 MB) into the image so start-up never downloads anything.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('sentence-transformers/all-MiniLM-L6-v2', cache_dir='/opt/fastembed')"

COPY config.py resources.py rag_core.py mongodb_rag.py ./
COPY tools ./tools
COPY server ./server
COPY --from=web /web/dist ./frontend/dist

# SQLite lives on /data: attach a persistent volume there (docker run -v ..., or a Railway/Render/Fly volume) or accounts
# and history are lost on redeploy. No VOLUME instruction on purpose: Railway does not support it.
# On Railway, set RAILWAY_RUN_UID=0 so the app can write to the root-owned volume.
RUN useradd --create-home app && mkdir -p /data && chown -R app:app /data /app /opt/fastembed
USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('PORT','8000'))"

# Hosts like Render/Railway/Fly set $PORT. --proxy-headers makes the login throttle see real client IPs
# behind the platform's load balancer (only keep this when the app is NOT directly exposed to the internet).
CMD ["sh", "-c", "exec uvicorn server.asgi:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
