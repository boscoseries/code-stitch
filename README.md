# Stitch

Shared autofix service. Receives signed error reports from producer apps (e.g. Axon's `api/autofix/`), clones the reporting repo at the exact commit that was running, generates a fix with the Claude Agent SDK, gates it on the project's real test suite passing, and opens a PR — never auto-merges.

Extracted from the `axon-api` repo into its own repo since Stitch is meant to serve multiple producer repos, not just Axon — each producer just needs the ingest URL + a shared HMAC secret, registered as an entry in `app/projects.py`. On the producer side (e.g. `axon-api`'s `api/autofix/client.py`), that's `AUTOFIX_INGEST_URL` (pointing at this service's `/ingest` endpoint) and `AUTOFIX_INGEST_SECRET`, which must match `INGEST_SECRET` below.

## Local dev

```
poetry install
poetry run uvicorn app.main:app --reload --port 8090   # ingest API
poetry run celery -A app.celery_app worker --loglevel=info  # worker
```

Copy `.env.example` to `.env` and fill in real values before running the worker for real — `ANTHROPIC_API_KEY`, `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY_PATH`, and `AXON_API_GITHUB_INSTALLATION_ID` are all required for the pipeline to actually produce a PR. Without them, the ingest endpoint and dedupe/claim logic still work, but `process_error_report` will fail once it reaches the credential-gated steps.
