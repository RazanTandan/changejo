# syntax=docker/dockerfile:1
#
# ChangeJo backend image (FastAPI + SQLite). Built and started by ../compose.yaml.
#
# Two stages: "build" installs the dependencies with uv; "runtime" copies only
# the result into a clean image, so uv and build leftovers never ship.

# Same versions as the native setup; change them deliberately, not by accident.
ARG PYTHON_IMAGE=python:3.14.4-slim-trixie
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.12.3

FROM ${UV_IMAGE} AS uv

# --- build: create /app/.venv from the lock file ------------------------------
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
# Dependencies first: this layer is reused until pyproject.toml or uv.lock change.
COPY pyproject.toml uv.lock ./
# --locked: fail if uv.lock is out of date (exact versions, as tested).
RUN uv sync --locked --no-dev
COPY alembic.ini ./
COPY app ./app

# --- runtime: what actually runs ----------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
# An ordinary user: the app never runs as root. /data is where the database
# volume is mounted; it is created here so the volume starts owned by this user.
RUN groupadd --system --gid 10001 changejo \
    && useradd --system --uid 10001 --gid changejo --no-create-home \
       --shell /usr/sbin/nologin changejo \
    && mkdir /data \
    && chown changejo:changejo /data
WORKDIR /app
COPY --from=build /app /app
# APP_BIND_HOST=0.0.0.0: listen on the container's private network so the
# frontend container can reach it. Its port is NOT published to your computer
# (see compose.yaml), so nothing outside Docker can reach the backend.
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    APP_ENV=production \
    APP_DATABASE_PATH=/data/monitor.db \
    APP_BIND_HOST=0.0.0.0 \
    APP_ALLOW_NETWORK_BIND=true
USER changejo
EXPOSE 8000
# "Are you OK?": the health endpoint also checks the database.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"]
CMD ["python", "-m", "app"]
