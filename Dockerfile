FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    APP_ENV=cloud \
    CONTAINER=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt \
    && playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*

COPY app ./app
COPY CONTEXT.md ./CONTEXT.md
COPY config/config.example.yaml ./config/config.example.yaml
COPY config/profiles ./config/profiles
COPY scripts/entrypoint.sh /entrypoint.sh

# Run as non-root. Persistent state (DB, cookies, logs) lives in /data -> mount a volume there.
RUN chmod +x /entrypoint.sh && useradd -m agent && mkdir -p /data /app/config/resumes && chown -R agent /data /app /ms-playwright
USER agent
VOLUME ["/data"]
EXPOSE 8080

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4)" || exit 1

# Daemon by default. One-shot (cron-style):  docker run ... python -m app --once all
ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "app"]
