import os

# Settings is a module-level singleton evaluated on first import of
# stitch.config — set required env vars before any test file imports it.
os.environ.setdefault("INGEST_SECRET", "test-secret")
