from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field


class RequestContext(BaseModel):
    method: str
    path: str
    status_code: Optional[int] = None
    client_ip: Optional[str] = None


class ErrorReport(BaseModel):
    """
    Ingest contract. Deliberately mirrors api/autofix/schema.py in the
    producer repo rather than importing it, so the two services don't share
    a build-time dependency — same shape, decoupled deploys.
    """
    fingerprint: str
    service_name: str
    git_commit_sha: str
    exception_type: str
    exception_message: str
    traceback_text: str
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    request_context: Optional[RequestContext] = None
    extra: dict = Field(default_factory=dict)
