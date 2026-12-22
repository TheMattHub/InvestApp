FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md LICENSE THIRD_PARTY_NOTICES.md ./
COPY src/ ./src/
# Read at run time: the curated asset lists and the catalog build/verify jobs.
COPY scripts/ ./scripts/
COPY data/universes/ ./data/universes/

RUN pip install --no-cache-dir -e ".[ai]"

ENV INVESTAPP_WEB_HOST=0.0.0.0
ENV INVESTAPP_WEB_PORT=8080
ENV INVESTAPP_DATABASE_PATH=/data/investapp.db
# Refuses to start without INVESTAPP_AUTH_USERNAME and INVESTAPP_AUTH_PASSWORD.
ENV INVESTAPP_ENV=production
# Nightly full copies in /data/backups, without API keys or passwords.
ENV INVESTAPP_DB_BACKUP_KEEP=7

VOLUME /data

EXPOSE 8080

HEALTHCHECK --interval=60s --timeout=5s --start-period=60s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4)"]

CMD ["python", "-m", "investapp.app"]
