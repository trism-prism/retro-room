# Production image (PRD §4.3): one origin serves the SPA, /api and /ws, like the Vite proxy does in development.
# Dev keeps using docker-compose.yml (server/Dockerfile + the Vite dev server).

FROM node:24-alpine AS client
WORKDIR /client
COPY client/package.json client/package-lock.json ./
RUN npm ci
COPY client/ ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /srv
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    STATIC_DIR=/srv/static COOKIE_SECURE=1 WEB_CONCURRENCY=2 PORT=8080
COPY server/pyproject.toml ./
COPY server/app ./app
RUN pip install --no-cache-dir . && useradd --system --no-create-home app
COPY --from=client /client/dist ./static
USER app
EXPOSE 8080
# Workers from WEB_CONCURRENCY; fan-out goes through the op log, so any count is safe. --proxy-headers so the
# per-IP auth rate limit sees the client, not the edge proxy.
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT} --ws-max-size 65536 --proxy-headers --forwarded-allow-ips '*'"]
