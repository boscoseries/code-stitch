import logging
import smtplib
from typing import Optional
from email.mime.text import MIMEText

import httpx
import redis

from app.config import settings

logger = logging.getLogger(__name__)

SMTP_TIMEOUT_SECONDS = 20

_redis_client = None


def _get_client():
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.from_url(settings.redis_url)
    return _redis_client


def _pr_key(fingerprint: str) -> str:
    return f"stitch:notified:{fingerprint}"


def _failure_key(fingerprint: str, run_id: Optional[str] = None) -> str:
    # Keyed per run when the run is known: a later run for the same fingerprint may fail for a
    # different reason, and that reason must still reach the admins. Without a run id it is once
    # per fingerprint per dedupe window.
    return f"stitch:notified-failure:{fingerprint}" + (f":{run_id}" if run_id else "")


def _duplicate_key(fingerprint: str) -> str:
    return f"stitch:notified-duplicate:{fingerprint}"


def _claim(key: str, client=None) -> bool:
    """Atomically claim `key` for the dedupe window; False means someone already did."""
    client = client or _get_client()
    return bool(client.set(key, "1", nx=True, ex=settings.notify_dedupe_ttl_seconds))


def _release(key: str, client=None) -> None:
    """
    Give the claim back. A notice is claimed before it is sent, so when nothing could be delivered
    (SMTP down or not configured yet) the claim must not stay: it would otherwise silence every
    later attempt for the whole dedupe window, with nothing in the logs.
    """
    try:
        (client or _get_client()).delete(key)
    except Exception as e:
        logger.warning(f"[stitch] could not release notification claim {key}: {e}")


def _already_notified(fingerprint: str, client=None) -> bool:
    return not _claim(_pr_key(fingerprint), client)


def _already_notified_failure(fingerprint: str, client=None, run_id: Optional[str] = None) -> bool:
    return not _claim(_failure_key(fingerprint, run_id), client)


def _already_notified_duplicate(fingerprint: str, client=None) -> bool:
    return not _claim(_duplicate_key(fingerprint), client)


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

    delivered = _dispatch(
        f"[Stitch] {service_name} error still occurring ({state} PR)",
        f"{service_name} is still reporting an error Stitch already has a PR for.\n"
        f"PR ({state}): {pr_url}\n{_DUPLICATE_STATE_NOTE.get(state, '')}\n"
        f"Fingerprint: {fingerprint}",
    )
    if delivered is False:
        _release(_duplicate_key(fingerprint), client)


def _dispatch(subject: str, message: str) -> bool:
    """Send via every configured channel. True if at least one delivered it."""
    delivered = False

    if settings.slack_webhook_url:
        try:
            httpx.post(settings.slack_webhook_url, json={"text": message}, timeout=10)
            delivered = True
        except Exception as e:
            logger.warning(f"[stitch] failed to post Slack notification: {e}")

    if settings.smtp_host and settings.admin_emails:
        if _send_email(subject, message) is not False:
            delivered = True
    else:
        # Say so for every kind of notification: otherwise a PR can open and nobody is told, with
        # nothing in the logs to explain why.
        logger.warning(f"[stitch] SMTP_HOST/ADMIN_EMAILS not set, so this was NOT emailed: {subject}")

    return delivered


def notify_pr_opened(
    fingerprint: str, service_name: str, pr_url: str, summary: str, client=None, draft: bool = False
) -> None:
    """Idempotent per fingerprint — safe to call again on task retries."""
    if _already_notified(fingerprint, client=client):
        return

    if draft:
        delivered = _dispatch(
            f"[Stitch] Draft fix PR opened for {service_name}",
            f"Stitch opened a DRAFT fix PR for {service_name} because the test suite is still failing with "
            f"this change. The PR description says which tests fail and whether any existing ones do. "
            f"Do not merge until that is understood.\n{summary}\n{pr_url}",
        )
    else:
        delivered = _dispatch(
            f"[Stitch] Fix PR opened for {service_name}",
            f"Stitch opened a fix PR for {service_name}\n{summary}\n{pr_url}",
        )

    if delivered is False:
        _release(_pr_key(fingerprint), client)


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

    delivered = _dispatch(
        f"[Stitch] No fix PR for {service_name}",
        f"Stitch could not produce a fix PR for {service_name}\n"
        f"Fingerprint: {fingerprint}\nReason: {reason}",
    )
    if delivered is False:
        _release(_failure_key(fingerprint, run_id), client)


def _send_email(subject: str, body: str) -> bool:
    """True if the mail server accepted the message."""
    recipients = [e.strip() for e in settings.admin_emails.split(",") if e.strip()]
    if not recipients:
        return False

    msg = MIMEText(body)
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from
    msg["To"] = ", ".join(recipients)

    try:
        # A timeout matters: hosts that block outbound mail ports otherwise leave the worker
        # hanging on the connect, after the PR has already been opened.
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=SMTP_TIMEOUT_SECONDS) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(settings.smtp_user, settings.smtp_password)
            server.sendmail(settings.smtp_from, recipients, msg.as_string())
        logger.info(f"[stitch] emailed {len(recipients)} recipient(s): {subject}")
        return True
    except Exception as e:
        logger.warning(
            f"[stitch] failed to send notification email via {settings.smtp_host}:{settings.smtp_port} "
            f"({type(e).__name__}: {e}): {subject}"
        )
        return False
