import logging
import smtplib
from email.mime.text import MIMEText

import httpx
import redis

from stitch.config import settings

logger = logging.getLogger(__name__)

_redis_client = None


def _get_client():
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.from_url(settings.redis_url)
    return _redis_client


def _already_notified(fingerprint: str, client=None) -> bool:
    client = client or _get_client()
    key = f"stitch:notified:{fingerprint}"
    claimed = client.set(key, "1", nx=True, ex=settings.notify_dedupe_ttl_seconds)
    return not claimed


def notify_pr_opened(fingerprint: str, service_name: str, pr_url: str, summary: str, client=None) -> None:
    """Idempotent per fingerprint — safe to call again on task retries."""
    if _already_notified(fingerprint, client=client):
        return

    message = f"Stitch opened a fix PR for {service_name}\n{summary}\n{pr_url}"

    if settings.slack_webhook_url:
        try:
            httpx.post(settings.slack_webhook_url, json={"text": message}, timeout=10)
        except Exception as e:
            logger.warning(f"[stitch] failed to post Slack notification: {e}")

    if settings.smtp_host and settings.admin_emails:
        _send_email(service_name, pr_url, summary)


def _send_email(service_name: str, pr_url: str, summary: str) -> None:
    msg = MIMEText(f"{summary}\n\n{pr_url}")
    msg["Subject"] = f"[Stitch] Fix PR opened for {service_name}"
    msg["From"] = settings.smtp_from
    msg["To"] = settings.admin_emails.split(",")[0]

    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(settings.smtp_user, settings.smtp_password)
            server.sendmail(settings.smtp_from, msg["To"], msg.as_string())
    except Exception as e:
        logger.warning(f"[stitch] failed to send notification email: {e}")
