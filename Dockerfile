# ---- stage 1: build the web UI ----
FROM node:22-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

# ---- stage 2: backend (serves the API and the built UI on one port) ----
FROM python:3.12-slim-bookworm

ARG IMAGE_NAME=naukri-agent:latest
ENV NAUKRI_IMAGE_NAME=$IMAGE_NAME \
    WEB_HOST=0.0.0.0 \
    WEB_PORT=8000 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=cloud \
    CONTAINER=1 \
    NA_BROWSER__HEADLESS=false \
    NA_BROWSER__REMOTE_URL=http://host.docker.internal:9222 \
    NA_LLM__PROVIDER=ollama \
    NA_LLM__OLLAMA__BASE_URL=http://host.docker.internal:11434 \
    NA_STORAGE__DATA_DIR=/data

WORKDIR /app
COPY requirements.txt .
# No browser and no virtual screen in the image: the agent drives the Chromium installed on the USER'S computer (NA_BROWSER__REMOTE_URL, DevTools port 9222).
RUN pip install -r requirements.txt

COPY app ./app
COPY --from=ui /ui/dist ./frontend/dist
COPY CONTEXT.md ./CONTEXT.md
# No config files are baked in: the app starts empty; users and settings are created in the web UI (volumes /app/config and /data).
COPY launcher ./launcher
COPY scripts/entrypoint.sh /entrypoint.sh
COPY scripts/run_all.py ./scripts/run_all.py

# Run as non-root. Persistent state (DB, cookies, logs) lives in /data -> mount a volume there.
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh && useradd -m agent && mkdir -p /data /app/config/resumes && chown -R agent /data /app
USER agent
VOLUME ["/data", "/app/config"]
EXPOSE 8000

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4)" || exit 1

# Default: web UI + API on :8000 (token in API_TOKEN). One-shot (cron-style):  docker run ... python -m app --once all
ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "app.web"]
