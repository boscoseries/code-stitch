"""Send a signed test ErrorReport to a running Stitch /ingest endpoint.

Usage:
    python scripts/send_test_report.py --sha <axon-api commit sha>
    python scripts/send_test_report.py --sha <sha> --url http://localhost:8090 --file app/foo.py --line 42

INGEST_SECRET is read from the environment or from .env (never printed).
Signature format matches app/security.py: `X-Signature: sha256=<hmac-sha256 hex of raw body>`.
"""
import argparse
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.request
from pathlib import Path


def load_secret() -> str:
    secret = os.environ.get("INGEST_SECRET", "")
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if not secret and env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.startswith("INGEST_SECRET="):
                secret = line.split("=", 1)[1].strip().strip("'\"")
    if not secret:
        sys.exit("INGEST_SECRET not set (env or .env)")
    return secret


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sha", required=True, help="real commit sha in the target repo")
    ap.add_argument("--url", default="http://localhost:8090")
    ap.add_argument("--service", default="axon-api")
    ap.add_argument("--file", default="app/main.py", help="file named in the fake traceback")
    ap.add_argument("--line", type=int, default=1)
    ap.add_argument("--func", default="handler", help="function name in the fake traceback")
    ap.add_argument("--code", default="return total / count", help="source line shown in the fake traceback")
    ap.add_argument("--exc", default="ZeroDivisionError")
    ap.add_argument("--msg", default="division by zero")
    args = ap.parse_args()

    fingerprint = hashlib.sha256(f"test-{time.time()}".encode()).hexdigest()[:32]
    report = {
        "fingerprint": fingerprint,
        "service_name": args.service,
        "git_commit_sha": args.sha,
        "exception_type": args.exc,
        "exception_message": args.msg,
        "traceback_text": (
            "Traceback (most recent call last):\n"
            f'  File "{args.file}", line {args.line}, in {args.func}\n'
            f"    {args.code}\n"
            f"{args.exc}: {args.msg}\n"
        ),
    }
    body = json.dumps(report).encode()
    sig = "sha256=" + hmac.new(load_secret().encode(), body, hashlib.sha256).hexdigest()

    req = urllib.request.Request(
        f"{args.url}/ingest", data=body, method="POST",
        headers={"Content-Type": "application/json", "X-Signature": sig},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(resp.status, resp.read().decode())
    except urllib.error.HTTPError as e:
        print(e.code, e.read().decode())
        sys.exit(1)
    print(f"fingerprint: {fingerprint}\nwatch: docker compose logs -f celery-worker")


if __name__ == "__main__":
    main()
