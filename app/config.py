from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    redis_url: str = "redis://localhost:6379/1"
    ingest_secret: str = ""

    anthropic_api_key: str = ""
    # Model the fix agent runs on. Set STITCH_MODEL to override; empty falls back to the Agent SDK's default.
    stitch_model: str = "claude-opus-5-5"

    github_app_id: str = ""
    github_app_private_key_path: str = ""

    def github_app_private_key(self) -> str:
        return Path(self.github_app_private_key_path).read_text()

    workdir_root: str = "/tmp/stitch-work"
    # Persistent (volume-backed in Docker): per-project venvs and poetry's download cache.
    venv_root: str = "/var/cache/stitch/venvs"
    poetry_cache_dir: str = "/var/cache/stitch/poetry"
    claim_ttl_seconds: int = 1800
    # When the agent's fix fails the test run, it is shown the output and may repair its own work
    # (usually a broken new regression test) this many times before Stitch gives up on the run.
    max_repair_attempts: int = 2
    # Diffs of fixes that did not pass are kept here (on the cache volume): the checkout is
    # deleted when the task ends, so without this the generated fix is lost.
    failed_fix_dir: str = "/var/cache/stitch/failed-fixes"
    failure_diff_chars: int = 3000  # how much of that diff goes into the failure notification
    notify_dedupe_ttl_seconds: int = 86400

    slack_webhook_url: str = ""

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    admin_emails: str = ""

    git_author_name: str = "Stitch Autofix Bot"
    git_author_email: str = "stitch-bot@users.noreply.github.com"

    # .env also holds keys that aren't Settings fields (e.g. per-project installation ids
    # read straight from os.environ), so extras must be ignored rather than rejected.
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
