FROM node:22-slim AS web
RUN npm install -g pnpm@9
WORKDIR /src/web
COPY web/package.json web/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY web/ ./
RUN pnpm build

FROM python:3.13-slim AS wheel
COPY --from=ghcr.io/astral-sh/uv:0.9.18 /uv /usr/local/bin/uv
WORKDIR /src
COPY pyproject.toml uv.lock ./
COPY drop/ drop/
RUN uv build --wheel --out-dir /dist \
    && uv export --frozen --no-dev --no-emit-project --output-file /dist/requirements.txt

FROM python:3.13-slim AS app
COPY --from=ghcr.io/astral-sh/uv:0.9.18 /uv /usr/local/bin/uv
RUN --mount=type=bind,from=wheel,source=/dist,target=/dist \
    uv pip install --system --no-cache --require-hashes -r /dist/requirements.txt \
    && uv pip install --system --no-cache --no-deps /dist/*.whl \
    && rm /usr/local/bin/uv
COPY --from=web /src/web/dist /app/web
# The client wheel that listener T offers for `uv tool install` (GET /client/).
COPY --from=wheel /dist/*.whl /app/client/
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin drop \
    && mkdir /data && chown 10001:10001 /data
WORKDIR /app
USER 10001:10001
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DROP_CLIENT_DIR=/app/client
# 8760: listener W (the web app, through the tunnel). 8761: listener T (the CLI, over the tailnet).
# 8762: listener M (the Claude connector, through the tunnel on its own hostname).
EXPOSE 8760 8761 8762
CMD ["python", "-m", "drop.server.main"]
