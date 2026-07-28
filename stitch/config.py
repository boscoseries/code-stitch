from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    redis_url: str = "redis://localhost:6379/1"
    ingest_secret: str = ""

    anthropic_api_key: str = ""

    github_app_id: str = ""
    github_app_private_key: str = ""

    workdir_root: str = "/tmp/stitch-work"
    claim_ttl_seconds: int = 1800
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

    class Config:
        env_file = ".env"


settings = Settings()
