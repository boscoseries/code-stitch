# syntax=docker/dockerfile:1.7
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    POETRY_VIRTUALENVS_CREATE=false \
    POETRY_NO_INTERACTION=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        git build-essential python3-dev pkg-config \
        libpq-dev libcairo2-dev libpango1.0-dev libffi-dev libmagic1 \
    && rm -rf /var/lib/apt/lists/*

# pip install is much faster than the poetry installer script (no download + venv bootstrap),
# and the pip cache is reused across builds.
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install poetry==1.8.3

# claude-agent-sdk's wheel is ~165 MB (it bundles the Claude Code binary), which is painful on a slow
# link and restarts from zero whenever a build is interrupted. If scripts/fetch_wheels.sh has put the
# wheel in wheels/, install it from there (bind mount: nothing is copied into the image). With no
# local wheel this is a no-op and poetry fetches it from PyPI as before. Poetry then sees the exact
# locked version already installed and skips it. The direct_url.json that pip writes for a local-file
# install is deleted: Poetry reads it as "installed from a different source" and would re-download
# the wheel from PyPI anyway.
RUN --mount=type=bind,source=wheels,target=/wheels \
    if ls /wheels/claude_agent_sdk-*.whl >/dev/null 2>&1; then \
        pip install --no-deps --no-index /wheels/claude_agent_sdk-*.whl \
        && rm -f /usr/local/lib/python3.12/site-packages/claude_agent_sdk-*.dist-info/direct_url.json \
        || echo "local wheel not usable on this platform; poetry will fetch it from PyPI"; \
    fi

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
