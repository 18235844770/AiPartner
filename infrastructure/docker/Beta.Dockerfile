ARG UV_CACHE_IMAGE=empty-uv-cache
FROM python:3.13-slim-bookworm AS empty-uv-cache
RUN mkdir -p /root/.cache/uv

FROM ${UV_CACHE_IMAGE} AS uv-cache

FROM node:22-bookworm-slim AS frontend
WORKDIR /project/apps/mobile
RUN npm install --global pnpm@10.10.0
COPY apps/mobile/package.json apps/mobile/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY apps/mobile/ ./
COPY static/slices/ /project/static/slices/
COPY static/Midnight-static-assets/ /project/static/Midnight-static-assets/
RUN pnpm build

WORKDIR /project/apps/desktop
COPY apps/desktop/package.json apps/desktop/pnpm-lock.yaml apps/desktop/pnpm-workspace.yaml ./
RUN ELECTRON_SKIP_BINARY_DOWNLOAD=1 pnpm install --frozen-lockfile
COPY apps/desktop/index.html apps/desktop/vite.config.ts ./
COPY apps/desktop/src/ ./src/
RUN pnpm exec vite build

FROM python:3.13-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.8.22 /uv /usr/local/bin/uv
WORKDIR /project/apps/server
COPY apps/server/pyproject.toml apps/server/uv.lock ./
COPY --from=uv-cache /root/.cache/uv/ /root/.cache/uv/
RUN uv sync --locked --no-dev && useradd --system --uid 10001 --create-home app \
    && mkdir -p /data/audio /data/embedding && chown -R app:app /data
COPY apps/server/app/ ./app/
COPY apps/server/alembic/ ./alembic/
COPY apps/server/alembic.ini ./
COPY apps/server/scripts/init_model_configs.py ./scripts/
COPY apps/audio_worker/audio_worker/ /project/apps/audio_worker/audio_worker/
COPY --from=frontend /project/apps/mobile/dist /project/apps/mobile/dist
COPY --from=frontend /project/apps/desktop/dist /project/apps/desktop/dist
ENV PATH="/project/apps/server/.venv/bin:$PATH" PYTHONUNBUFFERED=1
USER app
