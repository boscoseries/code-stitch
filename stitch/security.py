import hashlib
import hmac

from stitch.config import settings


def verify_signature(body: bytes, header_value: str) -> bool:
    """
    header_value is the `X-Signature` header, formatted `sha256=<hexdigest>`
    (mirrors GitHub webhook signing, and api/autofix/client.py's producer-side signer).
    """
    if not header_value or not header_value.startswith("sha256="):
        return False

    provided = header_value.removeprefix("sha256=")
    expected = hmac.new(settings.ingest_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(provided, expected)
