import fakeredis

import app.notify as notify


def _capture(monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "_dispatch", lambda subject, message: sent.append((subject, message)))
    return sent


def test_notify_failure_is_deduped_per_fingerprint(monkeypatch):
    sent = _capture(monkeypatch)
    client = fakeredis.FakeRedis()

    notify.notify_failure("fp1", "axon-api", "boom", client=client)
    notify.notify_failure("fp1", "axon-api", "boom", client=client)
    notify.notify_failure("fp2", "axon-api", "boom", client=client)

    assert len(sent) == 2
    assert "boom" in sent[0][1]


def test_failure_and_success_notifications_are_independent(monkeypatch):
    sent = _capture(monkeypatch)
    client = fakeredis.FakeRedis()

    notify.notify_failure("fp1", "axon-api", "boom", client=client)
    notify.notify_pr_opened("fp1", "axon-api", "http://pr", "summary", client=client)

    assert len(sent) == 2


def test_duplicate_notification_once_per_fingerprint_for_every_pr_state(monkeypatch):
    sent = _capture(monkeypatch)
    client = fakeredis.FakeRedis()

    for fp, state in (("fp1", "open"), ("fp2", "merged"), ("fp3", "closed")):
        notify.notify_duplicate(fp, "axon-api", "http://pr", state, client=client)
        notify.notify_duplicate(fp, "axon-api", "http://pr", state, client=client)  # repeat: silent

    assert len(sent) == 3
    assert "awaiting review" in sent[0][1]
    assert "deployed" in sent[1][1]
    assert "closed without merging" in sent[2][1]


def test_email_goes_to_all_admins(monkeypatch):
    monkeypatch.setattr(notify.settings, "admin_emails", "a@x.com, b@x.com")
    monkeypatch.setattr(notify.settings, "smtp_host", "smtp.test")
    recipients = {}

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def ehlo(self): pass
        def starttls(self): pass
        def login(self, *a): pass
        def sendmail(self, sender, to, body): recipients["to"] = to

    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    notify._send_email("subj", "body")

    assert recipients["to"] == ["a@x.com", "b@x.com"]


def test_draft_pr_notification_says_so(monkeypatch):
    sent = _capture(monkeypatch)

    notify.notify_pr_opened("fp9", "axon-api", "http://pr/9", "the summary", client=fakeredis.FakeRedis(), draft=True)

    subject, message = sent[0]
    assert "Draft" in subject and "DRAFT" in message and "http://pr/9" in message


def test_normal_pr_notification_is_unchanged(monkeypatch):
    sent = _capture(monkeypatch)

    notify.notify_pr_opened("fp8", "axon-api", "http://pr/8", "the summary", client=fakeredis.FakeRedis())

    assert sent[0][0] == "[Stitch] Fix PR opened for axon-api"


def test_a_later_run_for_the_same_fingerprint_still_reports_its_own_failure(monkeypatch):
    sent = _capture(monkeypatch)
    client = fakeredis.FakeRedis()

    notify.notify_failure("fp1", "axon-api", "tests failed", client=client, run_id="run-1")
    notify.notify_failure("fp1", "axon-api", "tests failed", client=client, run_id="run-1")  # same run: once
    notify.notify_failure("fp1", "axon-api", "no usable fix", client=client, run_id="run-2")  # new run: reported

    assert [m for _, m in sent if "tests failed" in m] != [] and len(sent) == 2
    assert "no usable fix" in sent[1][1]


def test_failure_emails_the_admins_with_the_reason(monkeypatch):
    emailed = []
    monkeypatch.setattr(notify, "_send_email", lambda subject, body: emailed.append((subject, body)))
    monkeypatch.setattr(notify.settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(notify.settings, "admin_emails", "ops@example.com")
    monkeypatch.setattr(notify.settings, "slack_webhook_url", "")

    notify.notify_failure("fp7", "axon-api", "the regression test failed", client=fakeredis.FakeRedis(), run_id="r")

    assert len(emailed) == 1
    assert "No fix PR for axon-api" in emailed[0][0] and "the regression test failed" in emailed[0][1]


def test_missing_email_configuration_is_logged_not_silent(monkeypatch, caplog):
    monkeypatch.setattr(notify.settings, "smtp_host", "")
    monkeypatch.setattr(notify.settings, "admin_emails", "")
    monkeypatch.setattr(notify.settings, "slack_webhook_url", "")

    with caplog.at_level("WARNING"):
        notify.notify_failure("fp8", "axon-api", "boom", client=fakeredis.FakeRedis(), run_id="r")

    assert "NOT emailed" in caplog.text


def _smtp_settings(monkeypatch):
    monkeypatch.setattr(notify.settings, "admin_emails", "a@x.com")
    monkeypatch.setattr(notify.settings, "smtp_host", "smtp.test")
    monkeypatch.setattr(notify.settings, "smtp_port", 587)
    monkeypatch.setattr(notify.settings, "slack_webhook_url", "")


def test_pr_opened_without_email_config_is_logged_not_silent(monkeypatch, caplog):
    monkeypatch.setattr(notify.settings, "smtp_host", "")
    monkeypatch.setattr(notify.settings, "admin_emails", "")
    monkeypatch.setattr(notify.settings, "slack_webhook_url", "")

    with caplog.at_level("WARNING"):
        notify.notify_pr_opened("fpA", "axon-api", "http://pr/1", "s", client=fakeredis.FakeRedis())

    assert "NOT emailed" in caplog.text and "Fix PR opened" in caplog.text


def test_a_sent_email_is_logged(monkeypatch, caplog):
    _smtp_settings(monkeypatch)

    class FakeSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def ehlo(self): pass
        def starttls(self): pass
        def login(self, *a): pass
        def sendmail(self, *a): pass

    monkeypatch.setattr(notify.smtplib, "SMTP", FakeSMTP)
    with caplog.at_level("INFO"):
        notify._send_email("subj", "body")

    assert "emailed 1 recipient(s): subj" in caplog.text


def test_a_failed_send_says_where_and_why(monkeypatch, caplog):
    _smtp_settings(monkeypatch)

    def refuse(*a, **k):
        raise TimeoutError("timed out")

    monkeypatch.setattr(notify.smtplib, "SMTP", refuse)
    with caplog.at_level("WARNING"):
        notify._send_email("subj", "body")  # must not raise: the PR is already open

    assert "smtp.test:587" in caplog.text and "TimeoutError" in caplog.text


def test_smtp_connection_has_a_timeout(monkeypatch):
    _smtp_settings(monkeypatch)
    seen = {}

    def capture(host, port, timeout=None):
        seen["timeout"] = timeout
        raise OSError("blocked")

    monkeypatch.setattr(notify.smtplib, "SMTP", capture)
    notify._send_email("subj", "body")

    assert seen["timeout"] == notify.SMTP_TIMEOUT_SECONDS


# --- an undelivered notice must not stay claimed ------------------------------------------------


def _undeliverable(monkeypatch):
    monkeypatch.setattr(notify, "_dispatch", lambda subject, message: False)


def test_pr_notice_can_be_retried_when_nothing_could_be_delivered(monkeypatch):
    client = fakeredis.FakeRedis()
    _undeliverable(monkeypatch)

    notify.notify_pr_opened("fpR", "axon-api", "http://pr/1", "s", client=client)
    assert client.get("stitch:notified:fpR") is None  # claim given back

    sent = _capture(monkeypatch)  # now delivery works again
    notify.notify_pr_opened("fpR", "axon-api", "http://pr/1", "s", client=client)
    assert len(sent) == 1
    assert client.get("stitch:notified:fpR") is not None  # and this one stays claimed


def test_failure_and_duplicate_notices_are_released_too(monkeypatch):
    client = fakeredis.FakeRedis()
    _undeliverable(monkeypatch)

    notify.notify_failure("fpF", "axon-api", "boom", client=client, run_id="r1")
    notify.notify_duplicate("fpF", "axon-api", "http://pr/1", "open", client=client)

    assert client.get("stitch:notified-failure:fpF:r1") is None
    assert client.get("stitch:notified-duplicate:fpF") is None


def test_a_delivered_notice_stays_claimed(monkeypatch):
    client = fakeredis.FakeRedis()
    sent = _capture(monkeypatch)  # returns None, i.e. not an explicit failure

    notify.notify_pr_opened("fpD", "axon-api", "http://pr/1", "s", client=client)
    notify.notify_pr_opened("fpD", "axon-api", "http://pr/1", "s", client=client)

    assert len(sent) == 1


def test_dispatch_reports_whether_anything_was_delivered(monkeypatch):
    monkeypatch.setattr(notify.settings, "slack_webhook_url", "")
    monkeypatch.setattr(notify.settings, "smtp_host", "smtp.test")
    monkeypatch.setattr(notify.settings, "admin_emails", "a@x.com")

    monkeypatch.setattr(notify, "_send_email", lambda s, b: False)
    assert notify._dispatch("s", "b") is False

    monkeypatch.setattr(notify, "_send_email", lambda s, b: True)
    assert notify._dispatch("s", "b") is True

    monkeypatch.setattr(notify.settings, "smtp_host", "")  # email not configured, no Slack either
    assert notify._dispatch("s", "b") is False


def test_send_email_returns_false_on_failure_and_true_on_success(monkeypatch):
    monkeypatch.setattr(notify.settings, "admin_emails", "a@x.com")
    monkeypatch.setattr(notify.settings, "smtp_host", "smtp.test")

    class OkSMTP:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def ehlo(self): pass
        def starttls(self): pass
        def login(self, *a): pass
        def sendmail(self, *a): pass

    monkeypatch.setattr(notify.smtplib, "SMTP", OkSMTP)
    assert notify._send_email("s", "b") is True

    def refuse(*a, **k):
        raise OSError("blocked")

    monkeypatch.setattr(notify.smtplib, "SMTP", refuse)
    assert notify._send_email("s", "b") is False
