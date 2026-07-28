import logging

from fastapi import FastAPI, HTTPException, Request

from stitch.schema import ErrorReport
from stitch.security import verify_signature
from stitch.tasks import process_error_report

logger = logging.getLogger(__name__)

app = FastAPI(title="Stitch", description="Shared autofix ingest service")


@app.post("/ingest", status_code=202)
async def ingest(request: Request):
    body = await request.body()
    signature = request.headers.get("X-Signature", "")

    if not verify_signature(body, signature):
        raise HTTPException(status_code=401, detail="invalid signature")

    try:
        report = ErrorReport.model_validate_json(body)
    except Exception:
        raise HTTPException(status_code=422, detail="invalid error report payload")

    process_error_report.delay(report.model_dump(mode="json"))
    return {"status": "accepted", "fingerprint": report.fingerprint}


@app.get("/health", include_in_schema=False)
async def health():
    return {"status": "ok"}
