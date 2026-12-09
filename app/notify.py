import logging
import smtplib
from typing import Optional
from email.mime.text import MIMEText

import httpx
import redis

from app.config import settings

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


def _already_notified_failure(fingerprint: str, client=None, run_id: Optional[str] = None) -> bool:
    client = client or _get_client()
    # Keyed per run when the run is known: a later run for the same fingerprint may fail for a
    # different reason, and that reason must still reach the admins. Without a run id it is once
    # per fingerprint per dedupe window.
    key = f"stitch:notified-failure:{fingerprint}" + (f":{run_id}" if run_id else "")
    return not client.set(key, "1", nx=True, ex=settings.notify_dedupe_ttl_seconds)


def _already_notified_duplicate(fingerprint: str, client=None) -> bool:
    client = client or _get_client()
    key = f"stitch:notified-duplicate:{fingerprint}"
    return not client.set(key, "1", nx=True, ex=settings.notify_dedupe_ttl_seconds)


_DUPLICATE_STATE_NOTE = {
    "open": "The PR is still awaiting review.",
    "merged": "The PR was merged, so the fix may not be deployed to the reporting environment yet.",
    "closed": "The PR was closed without merging, so Stitch will not try again. This needs a person.",
}


def notify_duplicate(fingerprint: str, service_name: str, pr_url: str, state: str, client=None) -> None:
    """The error is still being reported although Stitch already has a PR for it.

    At most one message per fingerprint per dedupe window, however often the error repeats.
    """
    if _already_notified_duplicate(fingerprint, client=client):
        return

    _dispatch(
        f"[Stitch] {service_name} error still occurring ({state} PR)",
        f"{service_name} is still reporting an error Stitch already has a PR for.\n"
        f"PR ({state}): {pr_url}\n{_DUPLICATE_STATE_NOTE.get(state, '')}\n"
        f"Fingerprint: {fingerprint}",
    )


def _dispatch(subject: str, message: str) -> None:
    if settings.slack_webhook_url:
        try:
            httpx.post(settings.slack_webhook_url, json={"text": message}, timeout=10)
        except Exception as e:
            logger.warning(f"[stitch] failed to post Slack notification: {e}")

    if settings.smtp_host and settings.admin_emails:
        _send_email(subject, message)


def notify_pr_opened(
    fingerprint: str, service_name: str, pr_url: str, summary: str, client=None, draft: bool = False
) -> None:
    """Idempotent per fingerprint — safe to call again on task retries."""
    if _already_notified(fingerprint, client=client):
        return

    if draft:
        _dispatch(
            f"[Stitch] Draft fix PR opened for {service_name}",
            f"Stitch opened a DRAFT fix PR for {service_name}: the existing tests pass, but the regression "
            f"test(s) it added are failing and need a person to fix them before merging.\n{summary}\n{pr_url}",
        )
        return

    _dispatch(
        f"[Stitch] Fix PR opened for {service_name}",
        f"Stitch opened a fix PR for {service_name}\n{summary}\n{pr_url}",
    )


def notify_failure(
    fingerprint: str, service_name: str, reason: str, client=None, run_id: Optional[str] = None
) -> None:
    """
    Email the admins why no PR could be opened.

    Call this only once the outcome is final: never while a retry is still pending. Idempotent per
    run (`run_id`, the Celery task id, which a retry keeps), so the same run is never reported twice.
    """
    if _already_notified_failure(fingerprint, client=client, run_id=run_id):
        return

    subject = f"[Stitch] No fix PR for {service_name}"
    if not (settings.smtp_host and settings.admin_emails):
        # The reason would otherwise be lost without a trace if Slack isn't configured either.
        logger.warning(f"[stitch] SMTP_HOST/ADMIN_EMAILS not set, so this was NOT emailed: {subject}: {reason[:300]}")

    _dispatch(
        subject,
        f"Stitch could not produce a fix PR for {service_name}\n"
        f"Fingerprint: {fingerprint}\nReason: {reason}",
    )


def _send_email(subject: str, body: str) -> None:
    recipients = [e.strip() for e in settings.admin_emails.split(",") if e.strip()]
    if not recipients:
        return

    msg = MIMEText(body)
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from
    msg["To"] = ", ".join(recipients)

    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(settings.smtp_user, settings.smtp_password)
            server.sendmail(settings.smtp_from, recipients, msg.as_string())
    except Exception as e:
        logger.warning(f"[stitch] failed to send notification email: {e}")
