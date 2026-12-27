FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-fund --no-audit
COPY web/ ./
RUN npm run build

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
COPY --from=web /web/dist ./web/dist

RUN useradd --no-create-home --uid 10001 appuser
USER appuser

EXPOSE 8000
# Open tracking streams never finish by themselves, so shutdown must not wait for them.
# Riders ping every 5 seconds. Uvicorn would close an idle connection after exactly 5, and lose the
# ping that crosses with it.
# WEB_CONCURRENCY sets the number of processes. They share their metrics through a new directory.
CMD ["sh", "-c", "export PROMETHEUS_MULTIPROC_DIR=$(mktemp -d) && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log --timeout-graceful-shutdown 5 --timeout-keep-alive 75"]
