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

## Deployment (Docker Compose)

Stitch runs as three containers from one image: `redis`, `ingest` (FastAPI, port 8090) and `celery-worker`.

1. **Configure.** `cp .env.example .env` and fill it in:
   - `INGEST_SECRET` — must equal `AUTOFIX_INGEST_SECRET` on every producer.
   - `ANTHROPIC_API_KEY`
   - `GITHUB_APP_ID` and the App's private key. Put the `.pem` next to `docker-compose.yml`; compose mounts it read-only at `/app/github-app.pem`, which is what `GITHUB_APP_PRIVATE_KEY_PATH` points to. Update the filename in `docker-compose.yml` if yours differs.
   - `<SERVICE>_GITHUB_INSTALLATION_ID` for each registered project (e.g. `AXON_API_GITHUB_INSTALLATION_ID`).
   - Optional notifications: `SLACK_WEBHOOK_URL`, or `SMTP_*` plus `ADMIN_EMAILS`. If your network blocks port 587, try `SMTP_PORT=2525` with a provider that supports it.
2. **GitHub App permissions.** Contents: read & write, Pull requests: read & write, Metadata: read. Install it on each producer repo (an empty permission set or no repositories gives a `403` on push).
3. **Start.** `docker compose up -d --build`. `REDIS_URL` is overridden to the compose `redis` service for both app containers. After editing `.env`, use `docker compose up -d` (not `restart`) so containers pick up the change.
4. **Check.** `curl localhost:8090/health`, then send a signed test report: `python scripts/send_test_report.py --sha <commit> --url http://localhost:8090/ingest`.

### Pre-warm project environments

The worker runs each project's setup and tests in a persistent virtualenv stored on the `stitch-cache` volume. The first run for a project downloads all its dependencies, which can take many minutes on a slow link. Build the environment ahead of time:

```
docker compose exec celery-worker python -m scripts.prewarm            # every registered project
docker compose exec celery-worker python -m scripts.prewarm axon-api   # just one
```

Run it after first deploy and whenever a project's dependencies change. Later runs only fetch what changed. Removing the volume (`docker compose down -v`) discards the environments.

### Behaviour worth knowing

- **PR target.** The PR is opened against a branch that contains the reported commit, preferring the project's default branch, never another `fix/*` branch. Fix branches are named `fix/<fingerprint[:12]>`.
- **Never auto-merges.** The fix must pass the project's test command first; otherwise nothing is pushed and admins are notified.
- **Stale branches.** Stitch does not delete `fix/*` branches after a PR is closed; clean them up in the target repo.
- **Adding a project.** Add a `ProjectConfig` to `app/projects.py` (repo URL, default branch, setup and test commands, installation-id env var), set that env var, install the App on the repo, then pre-warm.

## Tests

```
poetry install
poetry run pytest
```
