# syntax=docker/dockerfile:1.7
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    POETRY_VIRTUALENVS_CREATE=false \
    POETRY_NO_INTERACTION=1

# git is required for git_ops.py (GitPython shells out to the system git binary).
# curl is no longer needed — poetry comes from pip below.
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# pip install is much faster than the poetry installer script (no download + venv bootstrap),
# and the pip cache is reused across builds.
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install poetry==1.8.3

# Dependency layer: only re-runs when pyproject.toml / poetry.lock change.
COPY pyproject.toml poetry.lock* ./
RUN --mount=type=cache,target=/root/.cache/pypoetry \
    poetry install --no-root --only main --no-ansi

# App code last, so code edits don't invalidate the dependency layer.
COPY app/ ./app/
COPY scripts/ ./scripts/

# Two entry points share this image — the ingest API and the Celery worker.
# Which one runs is decided by the compose/deploy command, not baked in here.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8090"]
