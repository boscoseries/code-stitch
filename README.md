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
   - Optional `STITCH_MODEL` — the model the fix agent runs on. Defaults to `claude-opus-5-5`; set it to another model id to override, or to empty to use the Agent SDK's own default.
   - `GITHUB_APP_ID` and the App's private key. Put the `.pem` next to `docker-compose.yml`; compose mounts it read-only at `/app/github-app.pem`, which is what `GITHUB_APP_PRIVATE_KEY_PATH` points to. Update the filename in `docker-compose.yml` if yours differs.
   - `<SERVICE>_GITHUB_INSTALLATION_ID` for each registered project (e.g. `AXON_API_GITHUB_INSTALLATION_ID`).
   - Optional notifications: `SLACK_WEBHOOK_URL`, or `SMTP_*` plus `ADMIN_EMAILS`. If your network blocks port 587, try `SMTP_PORT=2525` with a provider that supports it.
2. **GitHub App permissions.** Contents: read & write, Pull requests: read & write, Metadata: read. Install it on each producer repo (an empty permission set or no repositories gives a `403` on push).
3. **Start.** `docker compose up -d --build`. `REDIS_URL` is overridden to the compose `redis` service for both app containers. After editing `.env`, use `docker compose up -d` (not `restart`) so containers pick up the change.
4. **Check.** `curl localhost:8090/health`, then send a signed test report: `python scripts/send_test_report.py --sha <commit> --url http://localhost:8090/ingest`.

### CI/CD (GitHub Actions)

| Workflow | Trigger | Deploys to |
|---|---|---|
| [tests.yml](.github/workflows/tests.yml) | every pull request, and before each deploy | (runs pytest only) |
| [deploy_development.yml](.github/workflows/deploy_development.yml) | push to `develop` | the `development` environment |
| [deploy_production.yml](.github/workflows/deploy_production.yml) | push to `master` | the `production` environment |

Each deploy runs the tests first, then SSHes to the server, resets the checkout to the branch tip, runs `docker compose up -d --build`, and waits for `/health` to answer. Both can also be started by hand (Actions, Run workflow).

**One-time setup per environment** (repo Settings, Environments, create `development` and `production`). Add these secrets to each:

| Secret | Value |
|---|---|
| `HOST` | the server's address |
| `USERNAME` | the SSH user |
| `PORT` | SSH port (usually `22`) |
| `SSH_KEY` | a private key whose public half is in that user's `authorized_keys` (use a dedicated deploy key) |
| `APP_PATH` | absolute path of the Stitch checkout on the server |

For `production`, also turn on **Required reviewers** so a push to `master` waits for an approval before it deploys.

**Production** uses its own file, [docker-compose.prod.yml](docker-compose.prod.yml), instead of the dev one (`docker compose -f docker-compose.prod.yml ...`, including for `exec`, `logs` and `ps` on the server). Compared with dev it adds: Redis persistence on a volume, health checks for Redis, ingest and the worker, a 10-minute grace period so a restart lets in-flight fixes finish, capped log files, and a mandatory `FLOWER_BASIC_AUTH`. It is a full copy of the services, so keep it in step with `docker-compose.yml` when you change them.

**One-time setup on each server:**
1. Install Docker (with the compose plugin) and git, and `git clone` this repo to `APP_PATH`. The clone needs read access (a deploy key on GitHub).
2. Create `.env` there from `.env.example` (production must also set `FLOWER_BASIC_AUTH=user:password`). It is never in git, so the deploy cannot create it. Use a different `INGEST_SECRET` per environment.
3. Put the GitHub App private key next to `docker-compose.yml`, under the filename `docker-compose.yml` mounts. Never commit it.
4. Run the first deploy, then pre-warm each project (see below).

The deploy fails early with a clear message if `.env` or the key is missing, and prints the container logs if `/health` doesn't come up.

### Pre-warm project environments

The worker runs each project's setup and tests in a persistent virtualenv stored on the `stitch-cache` volume. The first run for a project downloads all its dependencies, which can take many minutes on a slow link. Build the environment ahead of time:

```
docker compose exec celery-worker python -m scripts.prewarm            # every registered project (on a production server add: -f docker-compose.prod.yml)
docker compose exec celery-worker python -m scripts.prewarm axon-api   # just one
```

Run it after first deploy and whenever a project's dependencies change. Later runs only fetch what changed. Removing the volume (`docker compose down -v`) discards the environments.

### Behaviour worth knowing

- **PR target.** The PR is opened against a branch that contains the reported commit, preferring the project's default branch, never another `fix/*` branch. Fix branches are named `fix/<fingerprint[:12]>`.
- **Never auto-merges.** The fix must pass the project's test command first; otherwise nothing is pushed and admins are notified.
- **Repair loop.** The agent can't run tests. When the run fails, it is shown the output and may correct its own work (almost always its new regression test) up to `MAX_REPAIR_ATTEMPTS` times (default 2; `0` turns the loop off). Each attempt is one more agent run plus one more test run. The same guardrails apply to the whole diff: no disallowed paths, no edits to existing tests.
- **Draft PRs.** If tests still fail after the repairs (the agent's own new tests, existing tests, or the ported tree), Stitch opens a **draft** PR with the failing output in the description instead of dropping the fix. If only tests the agent added fail, the warning says the existing suite passes; if existing tests fail too, it says **do not merge** until that is understood. No PR is opened only when there is no usable diff, the diff is rejected by the guardrails, or it does not apply onto the base branch.
- **Failure emails.** Whenever a run ends without a PR, the reason is emailed to `ADMIN_EMAILS` (and posted to Slack if configured), at whatever stage it happened: unregistered service, no usable fix or repair, failing tests, a fix that won't port, a malformed report, or a pipeline error. A pipeline error that can still be retried sends nothing; the email goes out once the retries are used up, or immediately if no retry is possible (a malformed report, a missing GitHub installation id). It is sent once per run, so a later run for the same fingerprint reports its own reason. If `SMTP_HOST`/`ADMIN_EMAILS` are unset the worker logs "NOT emailed" instead of staying silent. Not emailed, because no failure occurred: a repeat report that is skipped as already handled, and a fingerprint that already has a PR (that one has its own notice).
- **Failed fixes are kept.** When no PR is opened, the generated diff and the test output tail go into the failure notification and are saved to `FAILED_FIX_DIR` (default `/var/cache/stitch/failed-fixes`, on the `stitch-cache` volume) as `<service>-<fingerprint[:12]>.diff`. The checkout itself is deleted when the task ends.
- **Project test hints.** `ProjectConfig.agent_hints` is extra guidance given to the agent about how that project's tests work (for example "test DRF views with `APIClient`, not `as_view` directly"). Add one when a project's tests keep tripping the agent.
- **Re-processing a fingerprint.** A run claims `stitch:processing:<fingerprint>` in Redis for `CLAIM_TTL_SECONDS` (30 min), including when it ends with failing tests, so repeat reports in that window are skipped. To retry sooner: `docker compose exec redis redis-cli -n 1 del stitch:processing:<fingerprint>`.
- **Stale branches.** Stitch does not delete `fix/*` branches after a PR is closed; clean them up in the target repo.
- **Adding a project.** Add a `ProjectConfig` to `app/projects.py` (repo URL, default branch, setup and test commands, installation-id env var), set that env var, install the App on the repo, then pre-warm.

## Tests

```
poetry install
poetry run pytest
```
