FROM python:3.12-slim

WORKDIR /app

# git is required for git_ops.py (GitPython shells out to the system git binary)
RUN apt-get update && apt-get install -y \
    git \
    curl \
    && rm -rf /var/lib/apt/lists/*

ENV POETRY_HOME="/opt/poetry"
ENV PATH="${POETRY_HOME}/bin:${PATH}"

RUN curl -sSL https://install.python-poetry.org | python3 -

COPY pyproject.toml poetry.lock* ./

RUN poetry config virtualenvs.create false \
    && poetry install --no-root --only main --no-interaction --no-ansi

COPY stitch/ ./stitch/

# Two entry points share this image — the ingest API and the Celery worker.
# Which one runs is decided by the compose/deploy command, not baked in here.
CMD ["uvicorn", "stitch.main:app", "--host", "0.0.0.0", "--port", "8090"]
