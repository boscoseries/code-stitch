import hashlib
import hmac

from stitch.config import settings
from stitch.security import verify_signature


def _sign(body: bytes) -> str:
    return "sha256=" + hmac.new(settings.ingest_secret.encode(), body, hashlib.sha256).hexdigest()


def test_valid_signature_accepted():
    body = b'{"fingerprint": "abc"}'
    assert verify_signature(body, _sign(body)) is True


def test_tampered_body_rejected():
    body = b'{"fingerprint": "abc"}'
    sig = _sign(body)
    assert verify_signature(b'{"fingerprint": "xyz"}', sig) is False


def test_tampered_signature_rejected():
    body = b'{"fingerprint": "abc"}'
    assert verify_signature(body, "sha256=deadbeef") is False


def test_missing_signature_rejected():
    body = b'{"fingerprint": "abc"}'
    assert verify_signature(body, "") is False


def test_malformed_signature_header_rejected():
    body = b'{"fingerprint": "abc"}'
    assert verify_signature(body, "not-a-real-signature") is False
