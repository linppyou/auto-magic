FROM node:24-bookworm-slim AS web
WORKDIR /web
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.11.20 AS uv
FROM python:3.12-slim-bookworm
WORKDIR /app
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --extra server --no-install-project \
    && useradd --uid 10001 --create-home automagic \
    && mkdir /data && chown automagic /data
ENV PATH="/app/.venv/bin:${PATH}" AM_DATA_DIR=/data PYTHONDONTWRITEBYTECODE=1
COPY server/ server/
COPY contracts/ contracts/
COPY --from=web /web/dist/ web/dist/
USER automagic
CMD ["sh", "-c", "python -m server.cli migrate && exec uvicorn server.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips='*'"]
