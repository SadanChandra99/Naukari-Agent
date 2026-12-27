# ---- stage 1: build the web UI ----
FROM node:22-slim AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend ./
RUN npm run build

# ---- stage 2: backend (serves the API and the built UI on one port) ----
FROM python:3.12-slim-bookworm

ENV WEB_HOST=0.0.0.0 \
    WEB_PORT=8000 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    APP_ENV=cloud \
    CONTAINER=1 \
    VNC=1 \
    DISPLAY=:99 \
    NA_BROWSER__HEADLESS=false \
    NA_LLM__PROVIDER=ollama \
    NA_LLM__OLLAMA__BASE_URL=http://host.docker.internal:11434 \
    NA_STORAGE__DATA_DIR=/data \
    CONFIG_FILE=/app/config/config.yaml

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt \
    && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

# Virtual screen + VNC + noVNC: lets you WATCH the real (headed) Chromium from any browser at http://localhost:6080
RUN apt-get update && apt-get install -y --no-install-recommends xvfb x11vnc novnc websockify fonts-liberation \
    && ln -sf /usr/share/novnc/vnc.html /usr/share/novnc/index.html && rm -rf /var/lib/apt/lists/*

COPY app ./app
COPY --from=ui /ui/dist ./frontend/dist
COPY CONTEXT.md ./CONTEXT.md
# Defaults only (no personal data): copied into the config volume on first start by the entrypoint
COPY config/config.example.yaml ./defaults/config/config.example.yaml
COPY config/profiles/_template ./defaults/config/profiles/_template
COPY scripts/entrypoint.sh /entrypoint.sh
COPY scripts/run_all.py ./scripts/run_all.py

# Run as non-root. Persistent state (DB, cookies, logs) lives in /data -> mount a volume there.
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh && useradd -m agent && mkdir -p /data /app/config/resumes && chown -R agent /data /app /ms-playwright
USER agent
VOLUME ["/data", "/app/config"]
EXPOSE 8000 6080

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4)" || exit 1

# Default: web UI + API on :8000 (token in API_TOKEN). One-shot (cron-style):  docker run ... python -m app --once all
ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "app.web"]
