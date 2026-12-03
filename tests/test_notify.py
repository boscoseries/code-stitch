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
