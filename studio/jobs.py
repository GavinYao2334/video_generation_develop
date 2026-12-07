"""Background jobs: slow work (transcoding, recognition, export) runs in threads; the front end polls /api/jobs/{id} for progress."""
from __future__ import annotations

import threading
import time
import uuid

from .i18n import DEFAULT, AppError, t

JOBS: dict[str, dict] = {}


def new_job(kind: str, pid: str, lang: str = DEFAULT) -> dict:
    """lang: language for this job's progress and error messages (taken from the request that started it)."""
    jid = uuid.uuid4().hex[:10]
    job = {"id": jid, "kind": kind, "project": pid, "status": "running", "lang": lang,
           "progress": 0.0, "message": t("job.preparing", lang), "error": None, "result": None,
           "started": time.time()}
    JOBS[jid] = job
    return job


def say(job: dict, key: str, **kw) -> None:
    """Set the job's progress message in the job's language."""
    job["message"] = t(key, job["lang"], **kw)


def run_job(job: dict, fn, *args) -> None:
    def wrapper():
        try:
            fn(job, *args)
            job["status"], job["progress"] = "done", 1.0
        except Exception as e:  # noqa: BLE001
            job["status"] = "error"
            job["error"] = e.text(job["lang"]) if isinstance(e, AppError) else str(e)
            say(job, "job.failed")
    threading.Thread(target=wrapper, daemon=True).start()
