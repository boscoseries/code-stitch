import logging
import re
from pathlib import Path
from typing import Optional

from app.config import settings

logger = logging.getLogger(__name__)


def save_failed_fix(service_name: str, fingerprint: str, diff: str, test_output: str) -> Optional[Path]:
    """
    Keep the generated fix and the test output of a run that opened no PR.

    The checkout is deleted when the task ends, so without this the agent's work can't be
    inspected afterwards. Best effort: a full disk or a bad path must not fail the pipeline.
    """
    try:
        directory = Path(settings.failed_fix_dir)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{re.sub(r'[^\w.-]', '_', service_name)}-{fingerprint[:12]}.diff"
        output = "\n".join(f"# {line}" for line in test_output[-20_000:].splitlines())
        path.write_text(f"{diff}\n\n# ---- test output (tail) ----\n{output}\n")
        return path
    except Exception as e:
        logger.warning(f"[stitch] could not save the failed fix for {fingerprint}: {e}")
        return None
