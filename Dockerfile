# ============================================================================
# ВелесстройМонтаж — прод-образ: собранный SPA раздаётся FastAPI-бэкендом.
# Сборка:  docker compose up -d --build
# ============================================================================

# --- этап 1: сборка фронтенда -----------------------------------------------
FROM node:20-alpine AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci || npm install
COPY frontend/ ./
RUN npm run build

# --- этап 2: бэкенд + dist ---------------------------------------------------
FROM python:3.11-slim AS runtime
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1
WORKDIR /srv

RUN apt-get update \
 && apt-get install -y --no-install-recommends libpq5 curl openssh-client tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus \
 && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ ./backend/
COPY --from=frontend /build/frontend/dist ./frontend/dist

# каталоги данных (SQLite/файловое хранилище переживают перезапуск через volume)
RUN mkdir -p /srv/backend/data/storage
VOLUME ["/srv/backend/data"]

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1

# SPA лежит в /srv/frontend/dist — FRONTEND_DIST указывает туда же
ENV FRONTEND_DIST=/srv/frontend/dist
CMD ["uvicorn", "app.main:app", "--app-dir", "backend", "--host", "0.0.0.0", "--port", "8000"]
